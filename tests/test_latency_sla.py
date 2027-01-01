from tbench_relay.latency_sla import check_latency_sla

def test_latency_sla_percentiles():
    samples = [float(i) for i in range(1, 101)]
    r_ok = check_latency_sla(samples, max_p95_s=96.0, max_p99_s=100.0)
    assert r_ok["ok"] is True
    assert r_ok["p95_s"] == 95.0
    r_bad = check_latency_sla(samples, max_p95_s=80.0, max_p99_s=90.0)
    assert r_bad["ok"] is False
