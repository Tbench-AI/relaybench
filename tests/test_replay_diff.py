from tbench_relay.replay_diff import diff_replay_rewards

def test_replay_diff_flags_regressions():
    res = diff_replay_rewards({"t1": 1.0, "t2": 0.0, "t3": 1.0}, {"t1": 1.0, "t2": 1.0, "t3": 0.0})
    assert res["improved"] == ["t2"]
    assert res["regressed"] == ["t3"]
    assert res["unchanged"] == ["t1"]
    assert res["ok"] is False
