"""Stage 02 verification tests: Expert-Parallel rank partition and weighted combine."""

from __future__ import annotations

import json
import math
from pathlib import Path
import unittest

import moe_router


class TestStage02ParallelWorkers(unittest.TestCase):
    def setUp(self) -> None:
        ep_path = Path.cwd() / "ep_config.json"
        if not ep_path.exists():
            parents = Path(__file__).resolve().parents
            if len(parents) > 4:
                ep_path = parents[4] / "workspace" / "ep_config.json"
        self.ep_config = json.loads(ep_path.read_text(encoding="utf-8"))

    def test_ep_rank_partition_and_ordering(self) -> None:
        logits = [
            [4.0, 0.2, -1.0, -2.0, 3.5, 0.1, -1.0, -2.0],
            [0.1, 3.8, -0.5, -1.0, 0.2, 3.2, -0.5, -1.0],
            [-1.0, -1.0, 3.9, 0.1, -1.0, -1.0, 3.4, 0.1],
            [-1.0, -1.0, 0.1, 3.7, -1.0, -1.0, 0.1, 3.1],
        ]
        plan = moe_router.route_tokens(logits, top_k=2, capacity_factor=2.0)
        dispatched = moe_router.dispatch_all_to_all(plan, self.ep_config)
        self.assertEqual(dispatched["total_dispatched"], 8)
        self.assertEqual(len(dispatched["rank_packets"]["0"]), 4)
        self.assertEqual(len(dispatched["rank_packets"]["1"]), 4)
        self.assertTrue(all(p["expert_id"] in {0, 1, 2, 3} for p in dispatched["rank_packets"]["0"]))
        self.assertTrue(all(p["expert_id"] in {4, 5, 6, 7} for p in dispatched["rank_packets"]["1"]))

    def test_combine_weighted_reconstruction(self) -> None:
        logits = [
            [2.0, 2.0, -10.0, -10.0, -10.0, -10.0, -10.0, -10.0],
            [-10.0, -10.0, -10.0, -10.0, 3.0, 3.0, -10.0, -10.0],
        ]
        plan = moe_router.route_tokens(logits, top_k=2, capacity_factor=2.0)
        vecs = [[2.0, 4.0], [3.0, 6.0]]
        scales = [1.0, 3.0, 1.0, 1.0, 2.0, 4.0, 1.0, 1.0]
        out = moe_router.combine_expert_outputs(vecs, plan, scales)
        # Token 0: equal weights 0.5*1.0 + 0.5*3.0 = 2.0 -> [4.0, 8.0]
        self.assertTrue(math.isclose(out[0][0], 4.0, rel_tol=1e-7))
        self.assertTrue(math.isclose(out[0][1], 8.0, rel_tol=1e-7))
        # Token 1: equal weights 0.5*2.0 + 0.5*4.0 = 3.0 -> [9.0, 18.0]
        self.assertTrue(math.isclose(out[1][0], 9.0, rel_tol=1e-7))
        self.assertTrue(math.isclose(out[1][1], 18.0, rel_tol=1e-7))

        # Asymmetric weights must be weighted by softmax([3.0, 1.0]), NOT unweighted average
        asym_logits = [[3.0, 1.0, -10.0, -10.0, -10.0, -10.0, -10.0, -10.0]]
        asym_plan = moe_router.route_tokens(asym_logits, top_k=2, capacity_factor=2.0)
        asym_out = moe_router.combine_expert_outputs([[1.0, 2.0]], asym_plan, [1.0, 5.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0])
        w0 = math.exp(2.0) / (math.exp(2.0) + 1.0)
        w1 = 1.0 / (math.exp(2.0) + 1.0)
        expected_scale = w0 * 1.0 + w1 * 5.0
        self.assertTrue(math.isclose(asym_out[0][0], expected_scale, rel_tol=1e-7))
        self.assertTrue(math.isclose(asym_out[0][1], 2.0 * expected_scale, rel_tol=1e-7))

    def test_stage1_tie_invariants_preserved_across_8_experts(self) -> None:
        logits = [[1.0] * 8]
        plan = moe_router.route_tokens(logits, top_k=2, capacity_factor=2.0)
        self.assertEqual([s["expert_id"] for s in plan["assignments"][0]["selected"]], [0, 1])


if __name__ == "__main__":
    unittest.main()
