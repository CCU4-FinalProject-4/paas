"""Builds dashboards/paas-brain.json. Edit panels here, then run: python build_dashboard.py"""

import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "prometheus"}
POOL = 'job="api-pool"'
panels: list[dict] = []


def timeseries(title, targets, x, y, w, h=8, unit=None, max_value=None, step=False):
    defaults = {
        "custom": {
            "lineWidth": 2,
            "fillOpacity": 10,
            "lineInterpolation": "stepAfter" if step else "linear",
        }
    }
    if unit:
        defaults["unit"] = unit
    if max_value is not None:
        defaults.update(min=0, max=max_value)
    panels.append(
        {
            "type": "timeseries",
            "title": title,
            "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "targets": [
                {"refId": chr(65 + i), "expr": e, "legendFormat": legend, "datasource": DS}
                for i, (e, legend) in enumerate(targets)
            ],
            "fieldConfig": {"defaults": defaults, "overrides": []},
            "options": {"legend": {"displayMode": "list", "placement": "bottom"}},
        }
    )


def stat(title, expr, legend, x, w, text_mode="value", instant=False):
    panels.append(
        {
            "type": "stat",
            "title": title,
            "datasource": DS,
            "gridPos": {"x": x, "y": 0, "w": w, "h": 4},
            "targets": [
                {
                    "refId": "A",
                    "expr": expr,
                    "legendFormat": legend,
                    "datasource": DS,
                    "instant": instant,
                }
            ],
            "options": {
                "reduceOptions": {"calcs": ["lastNotNull"]},
                "textMode": text_mode,
                "colorMode": "background",
            },
        }
    )


stat("Controller state", "paas_controller_state == 1", "{{state}}", 0, 6, "name", instant=True)
stat("Burst nodes routed", 'sum(paas_controller_pool_nodes{pool!="local"})', "burst", 6, 6)
stat("Launching", "paas_controller_pending_nodes", "pending", 12, 6)
stat("Draining", "paas_controller_draining_nodes", "draining", 18, 6)

timeseries(
    "Scaling signal vs thresholds (mean CPU of routed nodes)",
    [
        ("paas_controller_signal_cpu", "signal U"),
        ('paas_controller_threshold{name="scale_out_cpu"}', "T_out"),
        ('paas_controller_threshold{name="scale_in_cpu"}', "T_in"),
    ],
    0, 4, 12, unit="percentunit", max_value=1,
)  # fmt: skip
timeseries(
    "Routing pool size",
    [
        ("paas_controller_pool_nodes", "{{pool}}"),
        ("paas_controller_pending_nodes", "launching"),
        ("paas_controller_draining_nodes", "draining"),
    ],
    12, 4, 12, step=True,
)  # fmt: skip
timeseries(
    "CPU per node",
    [(f"rate(process_cpu_seconds_total{{{POOL}}}[30s])", "{{pool}} {{instance}}")],
    0, 12, 12, unit="percentunit", max_value=1,
)  # fmt: skip
timeseries(
    "Requests per second per node",
    [
        (
            f'sum by (pool, instance) (rate(http_requests_total{{{POOL}, path!="/metrics"}}[30s]))',
            "{{pool}} {{instance}}",
        )
    ],
    12, 12, 12, unit="reqps",
)  # fmt: skip
timeseries(
    "p95 latency of /work by pool",
    [
        (
            "histogram_quantile(0.95, sum by (le, pool) "
            f'(rate(http_request_duration_seconds_bucket{{{POOL}, path="/work"}}[1m])))',
            "{{pool}} p95",
        ),
        (
            "sum by (pool) "
            f'(rate(http_request_duration_seconds_sum{{{POOL}, path="/work"}}[1m])) / '
            "sum by (pool) "
            f'(rate(http_request_duration_seconds_count{{{POOL}, path="/work"}}[1m]))',
            "{{pool}} mean",
        ),
    ],
    0, 20, 8, unit="s",
)  # fmt: skip
timeseries(
    "In-flight requests per node",
    [(f"clamp_min(http_requests_in_progress{{{POOL}}} - 1, 0)", "{{pool}} {{instance}}")],
    8, 20, 8,
)  # fmt: skip
timeseries(
    "HTTP 5xx per second",
    [
        (
            f'sum(rate(http_requests_total{{{POOL}, status=~"5.."}}[30s])) or vector(0)',
            "5xx total",
        )
    ],
    16, 20, 8, unit="reqps",
)  # fmt: skip
timeseries(
    "DynamoDB p95 latency by pool (hybrid latency)",
    [
        (
            "histogram_quantile(0.95, sum by (le, pool) "
            f"(rate(dynamodb_request_seconds_bucket{{{POOL}}}[1m])))",
            "{{pool}}",
        )
    ],
    0, 28, 24, unit="s",
)  # fmt: skip

for i, panel in enumerate(panels, 1):
    panel["id"] = i

dashboard = {
    "uid": "paas-brain",
    "title": "PaaS - The Brain",
    "tags": ["paas", "phase3"],
    "timezone": "browser",
    "refresh": "5s",
    "schemaVersion": 39,
    "version": 1,
    "time": {"from": "now-15m", "to": "now"},
    "panels": panels,
    "annotations": {
        "list": [
            {
                "name": "Scale events",
                "datasource": DS,
                "enable": True,
                "iconColor": "orange",
                "expr": (
                    "(changes(paas_controller_scale_events_total[10s]) > 0)"
                    " or ((paas_controller_scale_events_total > 0)"
                    " unless (paas_controller_scale_events_total offset 10s))"
                ),
                "titleFormat": "scale {{direction}}",
                "step": "5s",
            }
        ]
    },
}

out = Path(__file__).parent / "dashboards" / "paas-brain.json"
out.parent.mkdir(exist_ok=True)
out.write_text(json.dumps(dashboard, indent=2) + "\n")
print(f"wrote {out} ({len(panels)} panels)")
