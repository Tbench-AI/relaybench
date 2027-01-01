import json
from tbench_relay.chain_sim import simulate_model_chain
from tbench_relay.cli import main
from tbench_relay.models import MODEL_REGISTRY


def test_simulate_model_chain_converges_to_analytic():
    mids = [m.model_id for m in MODEL_REGISTRY[:3]]
    res = simulate_model_chain(mids, trials=2000, handoff_penalty=0.1, seed=7)
    assert res["stages"] == 3
    assert abs(res["end_to_end_pass_rate"] - res["analytic_pass_rate"]) < 0.04
    assert res["ci_95"][0] <= res["end_to_end_pass_rate"] <= res["ci_95"][1]


def test_simulate_chain_cli_json(capsys):
    mid = MODEL_REGISTRY[0].model_id
    rc = main(["simulate-chain", "--chain", f"{mid},{mid}", "--trials", "200", "--format", "json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["stages"] == 2
    assert data["mean_cost_usd"] >= 0.0
