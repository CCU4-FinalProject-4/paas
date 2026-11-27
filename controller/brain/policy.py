"""Scaling policy. Pure functions with no I/O so every rule can be unit tested with fake time."""

import math
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Policy:
    scale_out_cpu: float = 0.70  # T_out: average CPU of routed nodes that counts as "hot"
    scale_in_cpu: float = 0.25  # T_in: average CPU that counts as "cold"
    target_cpu: float = 0.50  # U_target used to size a burst (HPA-style ratio)
    scale_out_queue: float = 4.0  # average in-flight requests per routed node that counts as "hot"
    sustain_out_s: float = 15  # hot for this long before bursting
    cooldown_in_s: float = 90  # cold for this long before the first node is removed
    scale_in_step_s: float = 30  # gap between two removals while still cold
    stabilization_out_s: float = 45  # after a node joins, let its effect show before adding more
    min_node_age_s: float = 120  # never remove a node younger than this
    max_burst: int = 2  # hard cap on burst nodes (Free Tier and budget guard)


@dataclass(frozen=True)
class Sample:
    t: float  # monotonic seconds
    cpu: float | None  # mean CPU utilization (0..1) of routed nodes; None if no data
    queue: float | None  # mean in-flight requests per routed node
    routed: int  # nodes in the routing pool (local + burst)
    burst_ready: int  # burst nodes in the routing pool
    burst_pending: int  # burst nodes being launched
    burst_draining: int  # burst nodes being drained or terminated
    oldest_burst_age: float | None  # seconds since the oldest routed burst node joined
    since_last_join: float | None  # seconds since a burst node last joined the pool
    since_last_leave: float | None  # seconds since a burst node last left the pool


@dataclass(frozen=True)
class Memory:
    hot_since: float | None = None
    cold_since: float | None = None


@dataclass(frozen=True)
class Decision:
    action: str  # "hold" | "scale_out" | "scale_in"
    count: int = 0
    reason: str = ""


def desired_total(routed: int, cpu: float, target: float) -> int:
    """Kubernetes HPA ratio: desired = ceil(current * currentMetric / targetMetric)."""
    return math.ceil(routed * cpu / target)


def predicted_cpu_after_removal(cpu: float, routed: int) -> float:
    """Same total work spread over one node less: U' = U * N / (N - 1)."""
    return cpu * routed / (routed - 1)


def is_stable(p: Policy, routed: int) -> bool:
    """Removing a node must not push the pool back above T_out: T_in < T_out * (N - 1) / N."""
    return routed < 2 or p.scale_in_cpu < p.scale_out_cpu * (routed - 1) / routed


def decide(p: Policy, m: Memory, s: Sample) -> tuple[Decision, Memory]:
    if s.cpu is None:
        # Fail safe: without telemetry the controller never adds or removes capacity.
        return Decision("hold", reason="no telemetry"), Memory()

    queue = s.queue or 0.0
    hot = s.cpu > p.scale_out_cpu or queue > p.scale_out_queue
    cold = s.cpu < p.scale_in_cpu and queue < 1
    m = replace(
        m,
        hot_since=(m.hot_since if m.hot_since is not None else s.t) if hot else None,
        cold_since=(m.cold_since if m.cold_since is not None else s.t) if cold else None,
    )

    if hot:
        held = s.t - m.hot_since
        if held < p.sustain_out_s:
            return Decision("hold", reason=f"hot for {held:.0f}s of {p.sustain_out_s:.0f}s"), m
        if s.burst_pending:
            return Decision("hold", reason="launch already in progress"), m
        if s.since_last_join is not None and s.since_last_join < p.stabilization_out_s:
            return Decision("hold", reason="stabilizing after last join"), m
        room = p.max_burst - s.burst_ready - s.burst_pending
        if room <= 0:
            return Decision("hold", reason=f"at max burst ({p.max_burst})"), m
        want = max(desired_total(s.routed, s.cpu, p.target_cpu), s.routed + 1) - s.routed
        count = min(room, want)
        # The breach has been acted on; a further burst needs a new sustained window.
        return Decision("scale_out", count, f"cpu={s.cpu:.2f} queue={queue:.1f}"), replace(
            m, hot_since=None
        )

    if cold and s.burst_ready:
        held = s.t - m.cold_since
        if s.burst_pending or s.burst_draining:
            return Decision("hold", reason="operation in progress"), m
        if held < p.cooldown_in_s:
            return Decision("hold", reason=f"cooldown {held:.0f}s of {p.cooldown_in_s:.0f}s"), m
        if s.since_last_leave is not None and s.since_last_leave < p.scale_in_step_s:
            return Decision("hold", reason="waiting between removals"), m
        if s.oldest_burst_age is not None and s.oldest_burst_age < p.min_node_age_s:
            return Decision("hold", reason="burst node below minimum age"), m
        if predicted_cpu_after_removal(s.cpu, s.routed) >= p.scale_out_cpu:
            return Decision("hold", reason="removal would re-trigger scale out"), m
        return Decision("scale_in", 1, f"cpu={s.cpu:.2f} for {held:.0f}s"), m

    return Decision("hold", reason="within band"), m
