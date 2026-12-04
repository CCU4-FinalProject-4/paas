#!/usr/bin/env python3
"""Plot Locust request rate against the AWS burst-pool lifecycle."""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import matplotlib.dates as mdates
import matplotlib.pyplot as plt

LOCAL_REPLICAS = {"api-1:8000", "api-2:8000"}
MARKERS = {
    "decision_scale_out": ("tab:red", "--"),
    "node_routed": ("tab:green", ":"),
    "decision_scale_in": ("tab:orange", "--"),
    "node_terminated": ("tab:purple", ":"),
}
TIMELINE_EVENTS = {
    "decision_scale_out",
    "node_launched",
    "node_routed",
    "decision_scale_in",
    "node_unrouted",
    "node_drained",
    "node_terminated",
    "controller_stopped",
}


@dataclass(frozen=True)
class Event:
    timestamp: datetime
    name: str
    data: dict[str, Any]


def parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def read_locust_history(path: Path) -> list[tuple[datetime, float]]:
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        required = {"Timestamp", "Name", "Requests/s"}
        missing = required.difference(reader.fieldnames or [])
        if missing:
            found = ", ".join(reader.fieldnames or [])
            raise ValueError(
                f"{path} is missing columns {sorted(missing)}; found columns: {found}"
            )
        rows = [row for row in reader if row.get("Name", "").strip() == "Aggregated"]

    if not rows:
        raise ValueError(f"{path} contains no Locust 'Aggregated' history rows")

    points = []
    for row in rows:
        points.append(
            (
                datetime.fromtimestamp(float(row["Timestamp"]), tz=UTC),
                float(row["Requests/s"]),
            )
        )
    return sorted(points, key=lambda point: point[0])


def read_events(path: Path) -> list[Event]:
    events = []
    with path.open(encoding="utf-8") as file:
        for line_number, line in enumerate(file, start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                events.append(
                    Event(
                        timestamp=parse_timestamp(row["ts"]),
                        name=row["event"],
                        data=row,
                    )
                )
            except (json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
                raise ValueError(f"Invalid event at {path}:{line_number}: {error}") from error

    if not events:
        raise ValueError(f"{path} contains no controller events")
    if not any(
        event.name == "controller_started" and event.data.get("provider") == "aws"
        for event in events
    ):
        raise ValueError(f"{path} does not contain a controller_started event for provider=aws")
    return sorted(events, key=lambda event: event.timestamp)


def routed_aws_nodes(event: Event) -> int:
    servers = event.data.get("servers")
    if not isinstance(servers, list):
        raise ValueError(f"{event.timestamp.isoformat()} routing_table has no servers list")
    return sum(server not in LOCAL_REPLICAS for server in servers)


def format_event(event: Event) -> str:
    data = event.data
    if event.name == "decision_scale_out":
        return f"count={data.get('count')}; {data.get('reason', '')}"
    if event.name == "node_launched":
        return (
            f"id={data.get('instance_id')}; type={data.get('type')}; "
            f"state={data.get('state')}; launched_at={data.get('launched_at')}; "
            f"healthy_after_s={data.get('seconds_to_healthy')}"
        )
    if event.name == "node_routed":
        return (
            f"node={data.get('node')}; upstream={data.get('upstream')}; "
            f"decision_to_routed_s={data.get('s_from_decision')}"
        )
    if event.name == "decision_scale_in":
        return f"node={data.get('node')}; {data.get('reason', '')}"
    if event.name == "node_unrouted":
        return f"node={data.get('node')}; reason={data.get('reason')}"
    if event.name == "node_drained":
        return (
            f"node={data.get('node')}; drain_s={data.get('s')}; "
            f"last_inflight={data.get('last_inflight')}"
        )
    if event.name == "node_terminated":
        result = data.get("result", [])
        states = ", ".join(
            f"{item.get('instance_id')}:{item.get('state')}" for item in result
        )
        return f"node={data.get('node')}; {states}"
    if event.name == "controller_stopped":
        return f"leftovers={data.get('leftovers')}"
    return ""


def print_timeline(events: list[Event]) -> None:
    print("| UTC | Event | Details |")
    print("|---|---|---|")
    for event in events:
        if event.name in TIMELINE_EVENTS:
            details = format_event(event).replace("|", "\\|")
            print(f"| {event.timestamp:%Y-%m-%d %H:%M:%S} | {event.name} | {details} |")


def plot_run(
    history: list[tuple[datetime, float]],
    events: list[Event],
    output: Path,
) -> None:
    load_start, load_end = history[0][0], history[-1][0]
    termination_events = [event for event in events if event.name == "node_terminated"]
    launch_events = [event for event in events if event.name == "node_launched"]
    if not launch_events or not termination_events:
        raise ValueError("AWS events must include node_launched and node_terminated")

    launch_times = [
        parse_timestamp(str(event.data["launched_at"]))
        if event.data.get("launched_at")
        else event.timestamp
        for event in launch_events
    ]
    last_termination = max(event.timestamp for event in termination_events)
    plot_end = max(load_end, last_termination)

    route_events = [event for event in events if event.name == "routing_table"]
    prior_routes = [event for event in route_events if event.timestamp <= load_start]
    current_count = routed_aws_nodes(prior_routes[-1]) if prior_routes else 0
    route_times = [load_start]
    route_counts = [current_count]
    for event in route_events:
        if load_start < event.timestamp <= plot_end:
            current_count = routed_aws_nodes(event)
            route_times.append(event.timestamp)
            route_counts.append(current_count)
    if route_times[-1] < plot_end:
        route_times.append(plot_end)
        route_counts.append(current_count)

    fig, request_axis = plt.subplots(figsize=(13, 6.5))
    request_axis.axvspan(
        min(launch_times),
        last_termination,
        color="tab:purple",
        alpha=0.09,
        label="AWS instance lifetime",
        zorder=0,
    )
    request_axis.plot(
        [point[0] for point in history],
        [point[1] for point in history],
        color="tab:blue",
        linewidth=1.8,
        label="Locust requests/s",
        zorder=3,
    )
    request_axis.set_ylabel("Requests per second")
    request_axis.set_xlabel("Time (UTC)")
    request_axis.grid(True, axis="both", alpha=0.25)
    request_axis.set_xlim(load_start, plot_end)

    node_axis = request_axis.twinx()
    node_axis.step(
        route_times,
        route_counts,
        where="post",
        color="tab:green",
        linewidth=2.2,
        label="AWS burst nodes in Nginx pool",
        zorder=2,
    )
    node_axis.set_ylabel("AWS burst nodes routed")
    node_axis.set_ylim(-0.15, max(2.5, max(route_counts, default=0) + 0.5))
    node_axis.set_yticks(range(0, max(2, max(route_counts, default=0)) + 1))

    marker_counts = {
        name: sum(event.name == name for event in events) for name in MARKERS
    }
    for event_name, (color, linestyle) in MARKERS.items():
        matching = [event for event in events if event.name == event_name]
        for index, event in enumerate(matching):
            request_axis.axvline(
                event.timestamp,
                color=color,
                linestyle=linestyle,
                linewidth=1.15,
                alpha=0.78,
                label=(
                    f"{event_name.replace('_', ' ')} ({marker_counts[event_name]})"
                    if index == 0
                    else "_nolegend_"
                ),
                zorder=1,
            )

    request_axis.xaxis.set_major_locator(mdates.AutoDateLocator())
    request_axis.xaxis.set_major_formatter(
        mdates.DateFormatter("%H:%M:%S", tz=UTC)
    )
    fig.autofmt_xdate(rotation=25, ha="right")
    fig.suptitle("Locust Load and AWS Burst Pool Lifecycle")
    request_axis.set_title(
        f"{load_start:%Y-%m-%d} UTC; request history ends at {load_end:%H:%M:%S} UTC",
        fontsize=9,
        pad=10,
    )
    handles, labels = request_axis.get_legend_handles_labels()
    right_handles, right_labels = node_axis.get_legend_handles_labels()
    request_axis.legend(
        handles + right_handles,
        labels + right_labels,
        loc="upper left",
        framealpha=0.95,
        fontsize=8,
    )
    fig.tight_layout()
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=200, bbox_inches="tight")
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Plot Locust Requests/s, AWS nodes in the Nginx pool, and lifecycle "
            "events on a shared UTC timeline."
        )
    )
    parser.add_argument("locust_history", type=Path, help="Locust *_stats_history.csv")
    parser.add_argument("controller_events", type=Path, help="Controller JSONL event log")
    parser.add_argument("output_png", type=Path, help="Destination chart PNG")
    args = parser.parse_args()

    try:
        history = read_locust_history(args.locust_history)
        events = read_events(args.controller_events)
        plot_run(history, events, args.output_png)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    print(f"Chart saved to {args.output_png}")
    print_timeline(events)


if __name__ == "__main__":
    main()
