import pytest
from tbench_relay.topology_score import score_dag_topology

def test_dag_depth_and_cycle_detection():
    s = score_dag_topology([("a", "b"), ("a", "c"), ("b", "d"), ("c", "d")])
    assert s["nodes"] == 4
    assert s["critical_path_depth"] == 3
    assert s["max_fan_in"] == 2
    assert s["max_fan_out"] == 2
    with pytest.raises(ValueError):
        score_dag_topology([("a", "b"), ("b", "a")])
