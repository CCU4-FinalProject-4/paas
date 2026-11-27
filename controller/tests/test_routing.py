import json
import subprocess

import pytest
from controller.brain.routing import HEADER, Router, render_upstream


def make(tmp_path, fail_test=False):
    calls = []

    def run(*args):
        calls.append(args)
        if fail_test and args[-2:] == ("-t", "-q"):
            raise subprocess.CalledProcessError(1, args)

    r = Router(tmp_path / "burst.conf", tmp_path / "burst.json", "paas-web", run=run)
    return r, calls


def test_render_upstream_is_sorted_and_marked():
    text = render_upstream(["9.9.9.9:8000", "1.1.1.1:8000"])
    assert text.startswith(HEADER)
    assert text.index("1.1.1.1") < text.index("9.9.9.9")
    assert "max_fails=1 fail_timeout=5s;" in text


def test_set_pool_validates_then_reloads(tmp_path):
    r, calls = make(tmp_path)
    r.set_pool(["3.3.3.3:8000"])
    assert "server 3.3.3.3:8000" in (tmp_path / "burst.conf").read_text()
    assert calls == [
        ("exec", "paas-web", "nginx", "-t", "-q"),
        ("exec", "paas-web", "nginx", "-s", "reload"),
    ]


def test_bad_config_is_rolled_back_and_not_reloaded(tmp_path):
    r, calls = make(tmp_path)
    r.set_pool(["3.3.3.3:8000"])
    good = (tmp_path / "burst.conf").read_text()
    bad, bad_calls = make(tmp_path, fail_test=True)
    with pytest.raises(subprocess.CalledProcessError):
        bad.set_pool(["4.4.4.4:8000"])
    assert (tmp_path / "burst.conf").read_text() == good
    assert ("exec", "paas-web", "nginx", "-s", "reload") not in bad_calls


def test_targets_file_for_prometheus(tmp_path):
    r, _ = make(tmp_path)
    r.set_targets([{"id": "aws-i-1", "scrape": "3.3.3.3:8000", "pool": "aws"}])
    groups = json.loads((tmp_path / "burst.json").read_text())
    assert groups == [{"targets": ["3.3.3.3:8000"], "labels": {"pool": "aws", "node": "aws-i-1"}}]
    r.set_targets([])
    assert json.loads((tmp_path / "burst.json").read_text()) == []
