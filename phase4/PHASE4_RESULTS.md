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
| 2026-12-01 22:48:57 | Nodes routed | Both AWS nodes joined the Nginx pool, 93.03 seconds after the scale-out decision. |
| 2026-12-01 22:53:46 | First scale-in decision | The first node was unrouted after the low-load cooldown; drain took 3.3 seconds. |
| 2026-12-01 22:54:21 | First node terminated | `i-069ce1ab9e58972a3` was terminated. |
| 2026-12-01 22:54:52 | Second scale-in decision | The remaining burst node was unrouted; drain took 2.8 seconds. |
| 2026-12-01 22:55:28 | Second node terminated | `i-0b1df1c331932666e` was terminated. |
| 2026-12-01 22:58:13 | Controller stopped | The controller reported `leftovers: []`. |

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

## References

Amazon Web Services. (n.d.). *Amazon EC2 T3 instances*. Retrieved December 1, 2026, from https://aws.amazon.com/ec2/instance-types/t3/

Amazon Web Services. (n.d.). *Amazon VPC pricing*. Retrieved December 1, 2026, from https://aws.amazon.com/vpc/pricing/

Amazon Web Services. (n.d.). *Managing your costs with AWS Budgets*. Retrieved December 1, 2026, from https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html
