# Phase 4: Load Testing and Cost Management

> **Draft status:** The load/AWS correlation chart, measured results, and two cropped Grafana panels are included. The required AWS Budget screenshot has not been captured or supplied, so the budget configuration is not verified. Add the genuine screenshot at Figure 26 before exporting the final report.

## Proof of elasticity

### Test setup

We sent Locust traffic through Nginx at `http://localhost:8080`, not directly to an API container. The AWS controller ran on the host and used Prometheus telemetry to scale two `t3.micro` EC2 burst nodes into the Nginx pool. The run used 48 Locust users with a target throughput of one request per user per second. The checked-in Locust task for this run requested `GET /api/work?ms=150`.

The Locust history contains 298 aggregate samples from **2026-12-01 22:46:42 UTC** through **22:51:50 UTC**. The aggregate statistics report **14,356 requests**, **0 failures**, an average rate of **46.67 requests/s**, a median response time of **330 ms**, a mean of **409.28 ms**, a 95th percentile of **770 ms**, and a maximum of **1,593.97 ms**. The highest one-second history sample was **50.3 requests/s**. We report the observed rate rather than assuming that 48 users always produce exactly 48 requests/s.

The tested `ms=150` endpoint differs from the earlier `ms=100` calibration recipe in the Phase 4 handoff. This report describes the run that was actually captured; it does not treat the two workloads as identical.

### Correlated load and AWS pool

Run the chart generator from the repository root. It joins Locust's epoch timestamps to the controller's ISO-8601 UTC event timestamps, counts non-local servers in each Nginx `routing_table`, and marks scale decisions, routing, and termination events.

```bash
/home/cloud/p4venv/bin/python phase4/phase4_chart.py \
  evidence/phase4/run48-aws-150ms_stats_history.csv \
  controller/logs/events-20261201T224541Z.jsonl \
  phase4/figures/load-vs-aws-20261201.png
```

<p align="center"><img src="figures/load-vs-aws-20261201.png" alt="Locust request rate correlated with AWS burst pool size and lifecycle events" width="900"></p>
<p align="center"><em>Figure 23. Locust request rate and AWS burst-pool membership over the shared UTC timeline. The shaded interval covers EC2 launch through the final termination.</em></p>

The chart uses the actual Locust samples and controller events. It does not synthesize request rates after the final sample. The source files are [the Locust history CSV](../evidence/phase4/run48-aws-150ms_stats_history.csv) and [the controller JSONL log](../controller/logs/events-20261201T224541Z.jsonl).

### AWS lifecycle results

The event log identifies the provider as `aws`, records EC2 instance IDs and public IPs, and records the nodes entering and leaving the router. Both instances were `t3.micro` and reached healthy/routed status. The measured lifetimes were approximately **6 minutes 58 seconds** and **8 minutes 4 seconds**, within the 5-to-10-minute micro-lifespan target.

| UTC timestamp | Event | Observation |
|---|---|---|
| 2026-12-01 22:46:09 | Controller started | Provider was `aws`; maximum burst was 2. |
| 2026-12-01 22:47:21 | Scale-out decision | Requested 2 nodes at CPU 1.01 and queue 12.5. |
| 2026-12-01 22:47:24 | EC2 launch time | Instances `i-069ce1ab9e58972a3` and `i-0b1df1c331932666e` launched as `t3.micro`. |
| 2026-12-01 22:48:56 | Nodes healthy | Both health checks passed, about 90.6–90.9 seconds after launch. |
| 2026-12-01 22:48:57 | Nodes routed | Both AWS nodes joined the Nginx pool, 95.62 seconds after the scale-out event by UTC timestamps; controller monotonic duration was 93.03 seconds. |
| 2026-12-01 22:53:46 | First scale-in decision | The first node was unrouted after the low-load cooldown; drain took 3.3 seconds. |
| 2026-12-01 22:54:21 | First node terminated | `i-069ce1ab9e58972a3` was terminated. |
| 2026-12-01 22:54:52 | Second scale-in decision | The remaining burst node was unrouted; drain took 2.8 seconds. |
| 2026-12-01 22:55:28 | Second node terminated | `i-0b1df1c331932666e` was terminated. |
| 2026-12-01 22:58:13 | Controller stopped | The controller reported `leftovers: []`. |

*Table 5. UTC timeline of the AWS burst test from the controller event log.*

The controller log provides the event-level evidence for this table. For independent AWS-side evidence, capture the EC2 lifecycle in CloudTrail Event history or show `aws-list` while instances are active, followed by `[]` after termination.

<p align="center"><em>Figure 24. Locust's interactive run report with request and response-time statistics is available at <a href="../evidence/phase4/run48-aws-150ms.html">run48-aws-150ms.html</a>. Figure 23 is the static load graph aligned with the AWS lifecycle.</em></p>

<p align="center"><img src="figures/aws-routed-status.png" alt="Grafana and controller terminal showing two routed AWS burst nodes" width="900"></p>
<p align="center"><em>Figure 25. Controller-side live evidence during the AWS burst: the status output lists two routed nodes with pool=aws, alongside per-node Grafana metrics. The lifecycle event log is available at <a href="../controller/logs/events-20261201T224541Z.jsonl">events-20261201T224541Z.jsonl</a>.</em></p>

## FinOps and cost controls

The controller limited the burst to two `t3.micro` instances, removed them after the low-load cooldown, and stopped with no leftover instances. From the recorded launch and termination times, total EC2 instance time was approximately **0.2506 instance-hours**.

| Cost component | Calculation | Estimate |
|---|---:|---:|
| Linux `t3.micro` compute | 0.2506 instance-hours × $0.0104/hour | $0.00261 |
| In-use public IPv4 | 0.2506 address-hours × $0.005/hour | $0.00125 |
| T3 Unlimited surplus CPU credits, conservative upper estimate | 0.2506 instance-hours × 2 vCPUs × $0.05/vCPU-hour | $0.02506 |
| **Estimated subtotal** | Before EBS, transfer, tax, and account-specific discounts or credits | **$0.02892 (about $0.029)** |

The CPU-credit component assumes both vCPUs incur the full surplus rate for the entire instance time; this is a conservative estimate, not a measured charge.

The actual amount billed for this run was not available in the supplied evidence. AWS Budgets and billing data can update after the resources have terminated, so the estimate must not be presented as an invoice total. Verify the actual amount later in Billing and Cost Management.

The project requires a **monthly USD 1.00 cost budget with an email notification threshold**. The required configuration screenshot was not supplied in the workspace; do not treat this requirement as verified until the actual AWS screen is inserted below.

<p align="center"><em>Figure 26. Required screenshot: AWS Billing and Cost Management showing the monthly USD 1.00 cost budget, its actual-spend notification threshold, and the notification email. Insert the genuine screenshot here; redact unrelated personal or account details.</em></p>

Other cost safeguards documented for the project include the two-node burst cap, a 900-second maximum node lifetime, project-tag-based instance management, and orphan cleanup at controller startup and shutdown. The successful run ended with `leftovers: []`.

## Grafana evidence

The supplied Grafana screenshots show per-node CPU and request rates, the AWS pool size, and the controller entering cooldown after the load ended. We cropped the panels for the report to exclude unrelated desktop and chat content. Grafana used browser-local time (UTC−8); Figure 23 and the controller event log use UTC.

<p align="center"><img src="figures/grafana-cpu-rps.png" alt="Grafana per-node CPU and requests per second during the AWS burst" width="900"></p>
<p align="center"><em>Figure 27. Grafana per-node CPU utilization and request rate during the burst. The dashboard labels the AWS nodes by their public endpoints.</em></p>

<p align="center"><img src="figures/grafana-scale-in.png" alt="Grafana controller cooldown and two AWS burst nodes before scale-in" width="900"></p>
<p align="center"><em>Figure 28. Grafana showed the controller in cooldown with two AWS burst nodes still routed after load stopped, before their subsequent scale-in.</em></p>

<p align="center"><img src="figures/grafana-work-p95-by-pool.png" alt="Grafana p95 and mean response latency for /work split by local and AWS pools" width="500"></p>
<p align="center"><em>Figure 29. Grafana's /work latency panel displayed p95 and mean series for the local and AWS pools. The supplied screenshot is a visual record, not an export of the underlying time series.</em></p>

## Hybrid network latency

Locust's `run48-aws-150ms` CSVs and HTML report contain one aggregate `/api/work` row, not separate statistics for the local and AWS upstreams. Across the run, Locust recorded **14,356 requests and 0 failures**. End-to-end response time had a **330 ms median**, **409.28 ms mean**, **770 ms p95**, and **1,593.97 ms maximum**. The task requested `/api/work?ms=150`; the `150 ms` parameter is the target CPU-work duration, not a network-latency measurement.

Prometheus retained server-side `http_request_duration_seconds` histograms with `pool` labels for the time both pools were active. We queried the 173-second shared-load window from **22:48:57 to 22:51:50 UTC**, beginning when AWS nodes entered the Nginx pool and ending at the last Locust history sample. The histogram estimates about **4,035 AWS-pool requests** and **4,038 local-pool requests** during that interval. Their sum, about 8,072, is within 0.2% of Locust's 8,082-request cumulative-count increase over the same sampled interval. Counts from Prometheus `increase()` are estimates and can be fractional because the function extrapolates to the range boundaries.

| API handler metric, shared-load window | AWS pool | Local pool | Local minus AWS |
|---|---:|---:|---:|
| Requests, estimated | 4,035 | 4,038 | — |
| Mean | 192.57 ms | 224.80 ms | +32.23 ms |
| Median (histogram estimate) | 180.93 ms | 203.53 ms | +22.60 ms |
| p95 (histogram estimate) | 329.32 ms | 454.83 ms | +125.51 ms |

These are **API-side handler durations**, not network round-trip measurements. The FastAPI middleware starts its timer after a request reaches the API process, so its histogram does not include the client-to-Nginx leg or Nginx-to-upstream transport. It shows that, during this interval, AWS API handlers had lower measured duration than local handlers; it does **not** show that the full hybrid path was faster or that AWS reduced network latency. Different server execution and queueing conditions can affect handler duration, and these metrics do not isolate their causes. The Prometheus histogram quantiles are estimates based on buckets, not exact per-request percentiles. The underlying per-pool values and interval are recorded in [hybrid-pool-latency.csv](figures/hybrid-pool-latency.csv).

The Locust values above are the complementary **client-observed aggregate** across both pools. Their 330 ms median and 770 ms p95 include the complete request path but cannot be split by upstream from the supplied Locust CSV/HTML. Figure 29 visually shows separate local/AWS p95 and mean series, but its screenshot is not raw measurement data. No Nginx access-log extract for this run with per-request `upstream_addr`, `request_time`, and `upstream_response_time` was retained in the supplied evidence. Therefore, a numeric local-versus-AWS **end-to-end network penalty** cannot be defensibly calculated from this run. The server-side comparison above is the strongest numeric pool comparison supported by the retained data.

## Dynamic routing delays

The controller event file confirms that AWS scaling completed automatically: it requested two nodes, routed both healthy EC2 instances into Nginx, then drained and terminated each after load subsided. Table 5 summarizes the observed timeline. The first Locust history sample with a non-zero cumulative request count is at **22:46:43 UTC**; the scale-out decision was logged at **22:47:21.384 UTC**, about **38.4 seconds later**. The history is sampled once per second, and the controller log does not retain every telemetry tick, so these files do not establish the exact threshold-crossing instant or break that detection time into individual rate-window and sustain periods.

The scale-out decision was logged at 22:47:21.384 UTC, while AWS recorded the instance launch time at 22:47:24 UTC. Each instance reached the running state **14 seconds after launch** and passed the health check after **90.6 and 90.9 seconds**. The controller's `node_routed` events followed the scale-out event by **95.62 seconds** in wall-clock timestamps. Its `s_from_decision` field reports **93.03 seconds**, a monotonic duration measured from the beginning of the controller tick rather than from the later JSONL decision-event timestamp. Most of the provisioning wait was therefore between EC2 reaching `running` and the API becoming healthy. The event file does not separately time the Nginx reload itself; `node_routed` was logged 20 and 28 ms after the `routing_table` event, which is emitted after the pool update/reload operation returns.

The final Locust history sample is at **22:51:50 UTC**. The two scale-in decisions were logged **116.2 and 182.9 seconds** after that sample. The event log does not record every low-load sample, so those intervals include both the wait for the scale-in condition/cooldown and controller polling. Once unrouted, draining took **3.3 and 2.8 seconds**. The provider reported **31.0 and 30.8 seconds** for EC2 termination; the wall-clock differences between the `node_drained` and `node_terminated` events were **32.4 and 32.5 seconds**, including event and operation overhead. From AWS launch to termination, the nodes lived **417.9 seconds (6 min 58 sec)** and **484.2 seconds (8 min 4 sec)**, meeting the project's 5-to-10-minute micro-lifespan target.

## References

Amazon Web Services. (n.d.). *Amazon EC2 T3 instances*. Retrieved December 1, 2026, from https://aws.amazon.com/ec2/instance-types/t3/

Amazon Web Services. (n.d.). *Amazon VPC pricing*. Retrieved December 1, 2026, from https://aws.amazon.com/vpc/pricing/

Amazon Web Services. (n.d.). *Managing your costs with AWS Budgets*. Retrieved December 1, 2026, from https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html
