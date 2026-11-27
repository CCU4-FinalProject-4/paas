"""Keeps the Nginx upstream pool and the Prometheus scrape targets in sync with the burst nodes.

Nginx open source has no API to change an upstream at runtime, so the controller rewrites an
included file and sends a reload: the master starts new workers with the new pool while the old
workers finish their in-flight requests, so no connection is dropped.
"""

import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path

HEADER = "# Managed by the paas controller. Do not edit: rewritten on every scale event.\n"


def _atomic_write(path: Path, text: str) -> None:
    # Write then rename in the same directory. Mount the directory, not the file: a file bind
    # mount keeps the old inode and would never see the new content.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def render_upstream(addrs: list[str]) -> str:
    lines = [f"server {a} max_fails=1 fail_timeout=5s;\n" for a in sorted(addrs)]
    return HEADER + "".join(lines)


def render_targets(nodes: list[dict]) -> str:
    groups = [
        {"targets": [n["scrape"]], "labels": {"pool": n["pool"], "node": n["id"]}} for n in nodes
    ]
    return json.dumps(groups, indent=2) + "\n"


class Router:
    def __init__(self, upstream_file: Path, targets_file: Path, nginx_container: str, run=None):
        self.upstream_file = upstream_file
        self.targets_file = targets_file
        self.nginx_container = nginx_container
        self._run = run or self._docker
        self._lock = threading.Lock()

    def _docker(self, *args: str) -> None:
        subprocess.run(["docker", *args], check=True, capture_output=True, text=True)

    def set_pool(self, addrs: list[str]) -> str:
        """Rewrite the burst part of the upstream and reload Nginx. Returns the new file content."""
        with self._lock:
            new = render_upstream(addrs)
            old = self.upstream_file.read_text() if self.upstream_file.exists() else HEADER
            _atomic_write(self.upstream_file, new)
            try:
                self._run("exec", self.nginx_container, "nginx", "-t", "-q")
            except subprocess.CalledProcessError:
                _atomic_write(self.upstream_file, old)  # keep serving with the last good pool
                raise
            self._run("exec", self.nginx_container, "nginx", "-s", "reload")
            return new

    def set_targets(self, nodes: list[dict]) -> None:
        with self._lock:
            _atomic_write(self.targets_file, render_targets(nodes))
