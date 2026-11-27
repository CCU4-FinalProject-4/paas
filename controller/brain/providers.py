"""Where burst capacity comes from.

AwsProvider calls the Phase 2 scripts (scripts/aws/node.py). LocalProvider starts extra API
containers on the local Docker network, so the whole control loop can be rehearsed for free.
"""

import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
IMAGE = "ghcr.io/ccu4-finalproject-4/api"
API_PORT = 8000


@dataclass
class Node:
    id: str
    upstream: str  # host:port as Nginx reaches it
    scrape: str  # host:port as Prometheus reaches it
    probe: str  # base URL as the controller reaches it
    pool: str  # "aws" or "local-burst"
    joined_at: float = 0.0  # monotonic time it entered the routing pool
    meta: dict = field(default_factory=dict)


class AwsProvider:
    pool = "aws"

    def __init__(self, tag: str, itype: str, health_timeout: int):
        sys.path.insert(0, str(REPO / "scripts" / "aws"))
        import common  # Phase 2 modules, importable once scripts/aws is on the path
        import node as ec2_node

        self._c, self._node = common, ec2_node
        self.tag, self.itype, self.health_timeout = tag, itype, health_timeout

    def launch(self, count: int) -> tuple[list[Node], list[dict]]:
        """Blocks until every node is healthy or timed out. Returns (healthy nodes, raw results)."""
        raw = self._node.up(count, self.tag, self.itype, True, self.health_timeout)
        bad = [n["instance_id"] for n in raw if not n.get("healthy")]
        if bad:  # never leave an unhealthy instance running and billing
            self._node.down(bad, False)
        nodes = [
            Node(
                id=f"aws-{n['instance_id']}",
                upstream=f"{n['public_ip']}:{API_PORT}",
                scrape=f"{n['public_ip']}:{API_PORT}",
                probe=f"http://{n['public_ip']}:{API_PORT}",
                pool=self.pool,
                meta=n,
            )
            for n in raw
            if n.get("healthy")
        ]
        return nodes, raw

    def terminate(self, nodes: list[Node]) -> list[dict]:
        return self._node.down([n.meta["instance_id"] for n in nodes], False)

    def orphans(self) -> list[str]:
        live = self._node.describe(self._c.client("ec2"), self._node.LIVE_STATES)
        return [n["instance_id"] for n in live]

    def terminate_orphans(self) -> list[dict]:
        return self._node.down([], True)


class LocalProvider:
    """Burst nodes as local containers. boot_delay simulates the ~90 s an EC2 node needs."""

    pool = "local-burst"
    label = "paas.role=burst-node"

    def __init__(self, tag: str, network: str = "paas", boot_delay: float = 0, base_port=18000):
        self.tag, self.network = tag, network
        self.boot_delay, self.base_port = boot_delay, base_port
        self._seq = 0

    def _docker(self, *args: str) -> str:
        return subprocess.run(
            ["docker", *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def launch(self, count: int) -> tuple[list[Node], list[dict]]:
        nodes, raw = [], []
        for _ in range(count):
            self._seq += 1
            name, port = f"paas-burst-{self._seq}", self.base_port + self._seq
            self._docker(
                "run", "-d", "--name", name, "--hostname", f"burst-{self._seq}",
                "--network", self.network, "--label", self.label,
                "-p", f"127.0.0.1:{port}:{API_PORT}", "--stop-timeout", "30",
                "-e", "AWS_ENDPOINT_URL=http://floci:4566", "-e", "AWS_REGION=us-east-1",
                "-e", "AWS_ACCESS_KEY_ID=test", "-e", "AWS_SECRET_ACCESS_KEY=test",
                "-e", f"APP_VERSION={self.tag}", f"{IMAGE}:{self.tag}",
            )  # fmt: skip
            time.sleep(self.boot_delay)
            probe = f"http://127.0.0.1:{port}"
            healthy = _wait_healthy(probe, 60)
            raw.append({"instance_id": name, "healthy": healthy})
            if not healthy:
                self._docker("rm", "-f", name)
                continue
            nodes.append(Node(name, f"{name}:{API_PORT}", f"{name}:{API_PORT}", probe, self.pool))
        return nodes, raw

    def terminate(self, nodes: list[Node]) -> list[dict]:
        for n in nodes:
            self._docker("stop", "-t", "30", n.id)
            self._docker("rm", n.id)
        return [{"instance_id": n.id, "state": "terminated"} for n in nodes]

    def orphans(self) -> list[str]:
        out = self._docker("ps", "-a", "--filter", f"label={self.label}", "--format", "{{.Names}}")
        return [n for n in out.splitlines() if n]

    def terminate_orphans(self) -> list[dict]:
        names = self.orphans()
        if names:
            self._docker("rm", "-f", *names)
        return [{"instance_id": n, "state": "terminated"} for n in names]


def _wait_healthy(probe: str, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{probe}/health", timeout=3) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(2)
    return False
