from tbench_relay.drift_detector import detect_contract_drift

def test_detects_added_removed_changed_keys():
    res = detect_contract_drift({"a": 1, "b": 2}, {"a": 1, "b": 3, "c": 4})
    assert res["drifted"] is True
    assert res["added"] == ["c"]
    assert res["changed"] == ["b"]
    same = detect_contract_drift({"a": 1}, {"a": 1})
    assert same["drifted"] is False
    assert same["baseline_sha256"] == same["candidate_sha256"]
