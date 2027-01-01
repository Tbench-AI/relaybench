from tbench_relay.budget_guard import StageUsage, evaluate_chain_budget

def test_budget_guard_pass_and_fail():
    ok = evaluate_chain_budget([StageUsage("s1", 1000, 0.02), StageUsage("s2", 1500, 0.03)], max_tokens=5000, max_cost_usd=0.10)
    assert ok["ok"] is True
    bad = evaluate_chain_budget([StageUsage("s1", 4000, 0.12), StageUsage("s2", 2000, 0.05)], max_tokens=5000, max_cost_usd=0.10)
    assert bad["ok"] is False
    assert len(bad["violations"]) == 2
