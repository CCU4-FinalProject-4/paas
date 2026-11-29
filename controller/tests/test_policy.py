from controller.brain.policy import (
    Memory,
    Policy,
    Sample,
    decide,
    desired_total,
    is_stable,
    predicted_cpu_after_removal,
)

P = Policy()


def sample(t, cpu, routed=2, ready=0, pending=0, draining=0, age=None, join=None, leave=None):
    return Sample(t, cpu, 0.0, routed, ready, pending, draining, age, join, leave)


def run(samples, mem=None):
    mem = mem or Memory()
    out = []
    for s in samples:
        d, mem = decide(P, mem, s)
        out.append(d)
    return out, mem


def test_short_spike_does_not_burst():
    decisions, _ = run([sample(t, 0.95) for t in (0, 5, 10)] + [sample(15, 0.40)])
    assert {d.action for d in decisions} == {"hold"}


def test_sustained_load_bursts_once():
    decisions, _ = run([sample(t, 0.95) for t in (0, 5, 10, 15)])
    assert [d.action for d in decisions] == ["hold", "hold", "hold", "scale_out"]
    assert decisions[-1].count == 2  # ceil(2 * 0.95 / 0.5) = 4 -> +2, capped at max_burst


def test_burst_size_follows_hpa_ratio_and_cap():
    assert desired_total(2, 0.72, 0.5) == 3
    assert desired_total(2, 1.0, 0.5) == 4
    d, _ = decide(P, Memory(hot_since=0), sample(20, 0.72))
    assert (d.action, d.count) == ("scale_out", 1)
    d, _ = decide(P, Memory(hot_since=0), sample(20, 0.99, routed=3, ready=1, join=60))
    assert (d.action, d.count) == ("scale_out", 1)  # room for one more only


def test_no_duplicate_launch_while_pending():
    d, _ = decide(P, Memory(hot_since=0), sample(30, 0.95, pending=1))
    assert d.action == "hold" and "progress" in d.reason


def test_stabilization_after_join():
    d, _ = decide(P, Memory(hot_since=0), sample(30, 0.90, routed=3, ready=1, join=10))
    assert d.action == "hold" and "stabilizing" in d.reason


def test_queue_alone_can_trigger():
    s = Sample(20, 0.50, 6.0, 2, 0, 0, 0, None, None, None)
    d, _ = decide(P, Memory(hot_since=0), s)
    assert d.action == "scale_out"


def test_missing_telemetry_never_scales_and_resets_timers():
    d, mem = decide(P, Memory(hot_since=0, cold_since=0), sample(100, None, ready=1))
    assert d.action == "hold" and mem == Memory()


def test_cooldown_then_scale_in():
    base = dict(routed=3, ready=1, age=200)
    decisions, _ = run([sample(t, 0.05, **base) for t in range(0, 95, 5)])
    assert all(d.action == "hold" for d in decisions[:-1])
    assert decisions[-1].action == "scale_in"


def test_spike_during_cooldown_restarts_it():
    base = dict(routed=3, ready=1, age=200)
    seq = [sample(t, 0.05, **base) for t in range(0, 60, 5)]
    seq += [sample(60, 0.60, **base)]  # inside the band: not cold any more
    seq += [sample(t, 0.05, **base) for t in range(65, 170, 5)]
    decisions, _ = run(seq)
    first_in = next(i for i, d in enumerate(decisions) if d.action == "scale_in")
    assert seq[first_in].t >= 65 + P.cooldown_in_s


def test_minimum_age_and_removal_gap():
    d, _ = decide(P, Memory(cold_since=0), sample(100, 0.05, routed=3, ready=1, age=60))
    assert d.action == "hold" and "minimum age" in d.reason
    d, _ = decide(P, Memory(cold_since=0), sample(100, 0.05, routed=4, ready=2, age=200, leave=10))
    assert d.action == "hold" and "between removals" in d.reason


def test_no_scale_in_while_draining():
    d, _ = decide(
        P, Memory(cold_since=0), sample(200, 0.05, routed=3, ready=1, age=300, draining=1)
    )
    assert d.action == "hold"


def test_stability_condition():
    for n in (3, 4):
        assert is_stable(P, n)
    assert not is_stable(Policy(scale_in_cpu=0.5, scale_out_cpu=0.7), 3)
    assert predicted_cpu_after_removal(0.24, 3) < P.scale_out_cpu
