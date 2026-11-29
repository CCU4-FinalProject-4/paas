"""Reads live metrics from Prometheus (HTTP API) and from a node's own /metrics endpoint."""

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass

CPU_QUERY = 'rate(process_cpu_seconds_total{job="api-pool"}[30s])'
INFLIGHT_QUERY = 'http_requests_in_progress{job="api-pool"}'


@dataclass(frozen=True)
class Reading:
    cpu: float | None  # mean over routed instances that reported data
    queue: float | None
    per_instance_cpu: dict[str, float]
    per_instance_queue: dict[str, float]


def query(prom_url: str, promql: str, timeout: float = 3) -> dict[str, float]:
    """Instant query; returns {instance label: value}."""
    url = f"{prom_url}/api/v1/query?" + urllib.parse.urlencode({"query": promql})
    with urllib.request.urlopen(url, timeout=timeout) as r:
        body = json.load(r)
    if body.get("status") != "success":
        raise RuntimeError(f"prometheus query failed: {body}")
    return {
        res["metric"].get("instance", "?"): float(res["value"][1]) for res in body["data"]["result"]
    }


def read(prom_url: str, routed: set[str]) -> Reading:
    """Mean CPU and in-flight requests across the nodes that are currently in the routing pool.

    Nodes that are booting or draining are excluded so they cannot bias the average.
    """
    cpu = {k: v for k, v in query(prom_url, CPU_QUERY).items() if k in routed}
    # The scrape request itself is in flight while /metrics renders, so subtract it.
    queue = {k: max(v - 1, 0.0) for k, v in query(prom_url, INFLIGHT_QUERY).items() if k in routed}
    return Reading(
        cpu=sum(cpu.values()) / len(cpu) if cpu else None,
        queue=sum(queue.values()) / len(queue) if queue else None,
        per_instance_cpu=cpu,
        per_instance_queue=queue,
    )


def node_inflight(probe_url: str, timeout: float = 2) -> float | None:
    """In-flight requests on one node, read straight from it (used while draining)."""
    try:
        with urllib.request.urlopen(f"{probe_url}/metrics", timeout=timeout) as r:
            text = r.read().decode()
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("http_requests_in_progress "):
            return max(float(line.split()[1]) - 1, 0.0)
    return None
