"""The Brain: a custom control loop that bursts the API pool into AWS and drains it back.

Run from the repo root:  api/.venv/bin/python -m controller.brain
Every setting comes from environment variables (see Config.from_env).
"""

import json
import os
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, generate_latest

from . import policy as pol
from . import telemetry
from .providers import REPO, AwsProvider, LocalProvider, Node
from .routing import Router

LOCAL_REPLICAS = ("api-1:8000", "api-2:8000")

STATE = Gauge("paas_controller_state", "1 for the current controller state", ["state"])
POOL = Gauge("paas_controller_pool_nodes", "Nodes in the routing pool", ["pool"])
PENDING = Gauge("paas_controller_pending_nodes", "Burst nodes launching")
DRAINING = Gauge("paas_controller_draining_nodes", "Burst nodes draining or terminating")
SIGNAL_CPU = Gauge("paas_controller_signal_cpu", "Mean CPU utilization of routed nodes")
SIGNAL_QUEUE = Gauge("paas_controller_signal_queue", "Mean in-flight requests per routed node")
THRESHOLD = Gauge("paas_controller_threshold", "Configured thresholds", ["name"])
EVENTS = Counter("paas_controller_scale_events_total", "Scale actions", ["direction"])
PHASE = Gauge("paas_controller_last_phase_seconds", "Duration of the last phase", ["phase"])
STATES = ("steady", "scaling_out", "burst", "cooldown", "draining")


@dataclass
class Config:
    provider: str = "local"  # "local" or "aws"
    prom_url: str = "http://localhost:9090"
    interval_s: float = 5
    image_tag: str = "latest"
    instance_type: str = "t3.micro"
    health_timeout_s: int = 300
    drain_timeout_s: float = 30
    max_node_lifetime_s: float = 900
    local_boot_delay_s: float = 0
    nginx_container: str = "paas-web"
    upstream_file: str = "web/upstreams/burst.conf"
    targets_file: str = "monitoring/prometheus/targets/burst.json"
    events_dir: str = "controller/logs"
    port: int = 9105

    @classmethod
    def from_env(cls) -> tuple["Config", pol.Policy]:
        """CTRL_<FIELD> overrides any field of Config or Policy, cast to the declared type."""

        def load(kind):
            values = {}
            for f in fields(kind):
                raw = os.getenv(f"CTRL_{f.name.upper()}")
                if raw not in (None, ""):
                    values[f.name] = f.type(raw)
            return kind(**values)

        return load(cls), load(pol.Policy)


class Brain:
    def __init__(self, cfg: Config, p: pol.Policy):
        self.cfg, self.p = cfg, p
        if cfg.provider == "aws":
            self.provider = AwsProvider(cfg.image_tag, cfg.instance_type, cfg.health_timeout_s)
        else:
            self.provider = LocalProvider(cfg.image_tag, boot_delay=cfg.local_boot_delay_s)
        self.router = Router(REPO / cfg.upstream_file, REPO / cfg.targets_file, cfg.nginx_container)
        self.ops = ThreadPoolExecutor(max_workers=2, thread_name_prefix="op")
        self.lock = threading.Lock()
        self._log_lock = threading.Lock()
        self.routed: list[Node] = []  # burst nodes receiving traffic
        self.draining: list[Node] = []
        self.pending = 0
        self.last_join: float | None = None
        self.last_leave: float | None = None
        self.decision_at: float | None = None
        self.backoff_until = 0.0  # after a failed launch, wait before trying again
        self.override: dict | None = None  # {"cpu": float, "until": monotonic}
        self.mem = pol.Memory()
        self.last = {}
        self.stop = threading.Event()
        events_dir = REPO / cfg.events_dir
        events_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        self.events_path = events_dir / f"events-{stamp}.jsonl"

    # -- bookkeeping -------------------------------------------------------------------------

    def event(self, name: str, **data) -> None:
        line = {"ts": datetime.now(UTC).isoformat(timespec="milliseconds"), "event": name, **data}
        with self._log_lock, self.events_path.open("a") as f:
            f.write(json.dumps(line, default=str) + "\n")
        print(f"[{line['ts'][11:23]}] {name} {json.dumps(data, default=str)}", flush=True)

    def _publish_targets(self) -> None:
        with self.lock:
            nodes = self.routed + self.draining
        self.router.set_targets([{"id": n.id, "scrape": n.scrape, "pool": n.pool} for n in nodes])

    def _apply_pool(self) -> None:
        with self.lock:
            addrs = [n.upstream for n in self.routed]
        self.router.set_pool(addrs)
        self.event("routing_table", servers=list(LOCAL_REPLICAS) + addrs)

    # -- operations (run in worker threads) --------------------------------------------------

    def _launch(self, count: int) -> None:
        t0 = time.monotonic()
        try:
            nodes, raw = self.provider.launch(count)
        except BaseException as e:  # node.py raises SystemExit on setup errors
            self.event("launch_failed", error=repr(e))
            nodes, raw = [], []
        if not nodes:
            self.backoff_until = time.monotonic() + 60
        for r in raw:
            self.event("node_launched", **{k: r.get(k) for k in r if k != "private_ip"})
        with self.lock:
            self.pending -= count
            now = time.monotonic()
            for n in nodes:
                n.joined_at = now
            self.routed += nodes
        if nodes:
            self._apply_pool()
            self._publish_targets()
            self.last_join = time.monotonic()
            took = self.last_join - (self.decision_at or t0)
            PHASE.labels("decision_to_routed").set(took)
            for n in nodes:
                self.event("node_routed", node=n.id, upstream=n.upstream, s_from_decision=took)

    def begin_drain(self, node: Node, reason: str) -> None:
        """Move the node out of the pool synchronously so no tick can pick it twice."""
        with self.lock:
            if node not in self.routed:
                return
            self.routed.remove(node)
            self.draining.append(node)
        self.ops.submit(self._drain, node, reason)

    def _drain(self, node: Node, reason: str) -> None:
        t0 = time.monotonic()
        self._apply_pool()  # new Nginx workers stop sending it requests
        self.event("node_unrouted", node=node.id, reason=reason)
        deadline, quiet = t0 + self.cfg.drain_timeout_s, 0
        inflight = None
        while time.monotonic() < deadline and quiet < 2:
            inflight = telemetry.node_inflight(node.probe)
            quiet = quiet + 1 if not inflight else 0
            time.sleep(1)
        drained = time.monotonic() - t0
        PHASE.labels("drain").set(drained)
        self.event("node_drained", node=node.id, s=round(drained, 1), last_inflight=inflight)
        for attempt in range(1, 4):  # a node that fails to terminate keeps billing: retry
            try:
                res = self.provider.terminate([node])
                self.event("node_terminated", node=node.id, result=res)
                break
            except BaseException as e:
                self.event("terminate_failed", node=node.id, attempt=attempt, error=repr(e))
                time.sleep(5)
        PHASE.labels("unroute_to_terminated").set(time.monotonic() - t0)
        with self.lock:
            self.draining.remove(node)
            self.last_leave = time.monotonic()
        self._publish_targets()

    # -- control loop ------------------------------------------------------------------------

    def sample(self, now: float) -> pol.Sample:
        routed_addrs = set(LOCAL_REPLICAS) | {n.scrape for n in self.routed}
        try:
            r = telemetry.read(self.cfg.prom_url, routed_addrs)
            cpu, queue = r.cpu, r.queue
        except OSError as e:
            self.event("telemetry_error", error=repr(e))
            cpu = queue = None
        if self.override and now < self.override["until"]:
            cpu = self.override["cpu"]
        elif self.override:
            self.override = None
            self.event("override_expired")
        with self.lock:
            oldest = min((n.joined_at for n in self.routed), default=None)
            return pol.Sample(
                t=now,
                cpu=cpu,
                queue=queue,
                routed=len(LOCAL_REPLICAS) + len(self.routed),
                burst_ready=len(self.routed),
                burst_pending=self.pending,
                burst_draining=len(self.draining),
                oldest_burst_age=None if oldest is None else now - oldest,
                since_last_join=None if self.last_join is None else now - self.last_join,
                since_last_leave=None if self.last_leave is None else now - self.last_leave,
            )

    def state_name(self, s: pol.Sample) -> str:
        if s.burst_draining:
            return "draining"
        if s.burst_pending:
            return "scaling_out"
        if s.burst_ready and self.mem.cold_since is not None:
            return "cooldown"
        return "burst" if s.burst_ready else "steady"

    def tick(self) -> None:
        now = time.monotonic()
        s = self.sample(now)
        d, self.mem = pol.decide(self.p, self.mem, s)

        if d.action == "scale_out" and now < self.backoff_until:
            d = pol.Decision("hold", reason="backing off after a failed launch")
        if d.action == "scale_out":
            with self.lock:
                self.pending += d.count
            self.decision_at = now
            EVENTS.labels("out").inc(d.count)
            self.event("decision_scale_out", count=d.count, reason=d.reason, cpu=s.cpu)
            self.ops.submit(self._launch, d.count)
        elif d.action == "scale_in":
            victim = min(self.routed, key=lambda n: n.joined_at)
            EVENTS.labels("in").inc()
            self.event("decision_scale_in", node=victim.id, reason=d.reason, cpu=s.cpu)
            self.begin_drain(victim, "cooldown elapsed")

        # Cost guard: no burst node outlives the demo, whatever the signal says.
        for n in list(self.routed):
            if now - n.joined_at > self.cfg.max_node_lifetime_s:
                self.event("lifetime_exceeded", node=n.id)
                self.begin_drain(n, "max lifetime")

        state = self.state_name(s)
        for name in STATES:
            STATE.labels(name).set(1 if name == state else 0)
        POOL.labels("local").set(len(LOCAL_REPLICAS))
        POOL.labels(self.provider.pool).set(s.burst_ready)
        PENDING.set(s.burst_pending)
        DRAINING.set(s.burst_draining)
        SIGNAL_CPU.set(s.cpu if s.cpu is not None else float("nan"))
        SIGNAL_QUEUE.set(s.queue if s.queue is not None else float("nan"))
        self.last = {"state": state, "decision": d.action, "reason": d.reason, **asdict(s)}
        cpu = "n/a" if s.cpu is None else f"{s.cpu:.2f}"
        print(
            f"{datetime.now().strftime('%H:%M:%S')} state={state:<11} cpu={cpu} "
            f"routed={s.routed} pending={s.burst_pending} draining={s.burst_draining} "
            f"-> {d.action} ({d.reason})",
            flush=True,
        )

    def run(self) -> None:
        for p in (self.p.scale_out_cpu, self.p.scale_in_cpu):
            assert 0 < p < 1, "CPU thresholds are fractions of one core"
        for n in range(len(LOCAL_REPLICAS) + 1, len(LOCAL_REPLICAS) + self.p.max_burst + 1):
            assert pol.is_stable(self.p, n), f"T_in too high: pool of {n} would oscillate"
        for name in ("scale_out_cpu", "scale_in_cpu", "target_cpu", "scale_out_queue"):
            THRESHOLD.labels(name).set(getattr(self.p, name))

        # Start from a known, zero-cost state: empty pool first, then kill leftovers of a crash.
        self._apply_pool()
        self._publish_targets()
        orphans = self.provider.terminate_orphans()
        if orphans:
            self.event("orphans_terminated", nodes=orphans)
        self.event("controller_started", provider=self.cfg.provider, policy=asdict(self.p))

        while not self.stop.is_set():
            started = time.monotonic()
            try:
                self.tick()
            except Exception as e:  # keep the loop alive; a crash would strand AWS nodes
                self.event("tick_error", error=repr(e))
            self.stop.wait(max(0, self.cfg.interval_s - (time.monotonic() - started)))
        self.shutdown()

    def shutdown(self) -> None:
        self.event("controller_stopping", routed=[n.id for n in self.routed])
        for n in list(self.routed):
            self.begin_drain(n, "controller shutdown")
        # Waits for launches in flight too, so nodes they create are drained below.
        self.ops.shutdown(wait=True)
        for n in list(self.routed):
            with self.lock:
                self.routed.remove(n)
                self.draining.append(n)
            self._drain(n, "controller shutdown")
        leftovers = self.provider.terminate_orphans()
        self.event("controller_stopped", leftovers=leftovers)


def serve(brain: Brain, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            if self.path == "/metrics":
                return self._send(200, generate_latest(), CONTENT_TYPE_LATEST)
            if self.path == "/status":
                routed = [asdict(n) | {"meta": None} for n in brain.routed]
                return self._send(200, {**brain.last, "routed_nodes": routed})
            self._send(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            # Manual trigger for Milestone 3: pretend the pool is at this CPU for N seconds.
            if self.path != "/override":
                return self._send(404, {"error": "not found"})
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or "{}")
            cpu, secs = float(body["cpu"]), float(body.get("seconds", 120))
            brain.override = {"cpu": cpu, "until": time.monotonic() + secs}
            brain.event("override_set", cpu=cpu, seconds=secs)
            self._send(200, {"ok": True})

        def do_DELETE(self):  # noqa: N802
            brain.override = None
            brain.event("override_cleared")
            self._send(200, {"ok": True})

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> None:
    cfg, p = Config.from_env()
    brain = Brain(cfg, p)
    serve(brain, cfg.port)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: brain.stop.set())
    brain.run()


if __name__ == "__main__":
    main()
