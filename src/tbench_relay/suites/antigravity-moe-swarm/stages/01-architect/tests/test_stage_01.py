"""Stage 01 verification tests: Top-K conservation, tie-breaking, and capacity accounting."""

from __future__ import annotations

import math
import unittest

import moe_router


class TestStage01Architect(unittest.TestCase):
    def test_topk_conservation_and_weight_normalization(self) -> None:
        logits = [
            [3.0, 1.0, 0.2, -1.0],
            [0.5, 2.5, 1.8, -0.4],
            [-0.2, 0.4, 2.9, 1.1],
            [1.2, -0.5, 0.3, 2.7],
        ]
        plan = moe_router.route_tokens(logits, top_k=2, capacity_factor=1.5)
        self.assertEqual(plan["num_experts"], 4)
        self.assertEqual(len(plan["assignments"]), 4)
        self.assertEqual(sum(plan["expert_loads"]) + plan["dropped_count"], 8)
        for row in plan["assignments"]:
            if row["selected"]:
                w_sum = sum(s["weight"] for s in row["selected"])
                self.assertTrue(math.isclose(w_sum, 1.0, rel_tol=1e-9, abs_tol=1e-9))
        # Row 0 top-2 logits are [3.0, 1.0]; retained softmax weights must match exp(2)/(exp(2)+1), not uniform 0.5
        row0_sel = plan["assignments"][0]["selected"]
        expected_w0 = math.exp(2.0) / (math.exp(2.0) + 1.0)
        expected_w1 = 1.0 / (math.exp(2.0) + 1.0)
        self.assertTrue(math.isclose(row0_sel[0]["weight"], expected_w0, rel_tol=1e-9))
        self.assertTrue(math.isclose(row0_sel[1]["weight"], expected_w1, rel_tol=1e-9))

    def test_lowest_index_tie_breaking(self) -> None:
        logits = [
            [1.0, 1.0, 1.0, 1.0],
            [2.0, 2.0, 0.5, 2.0],
        ]
        plan = moe_router.route_tokens(logits, top_k=2, capacity_factor=2.0)
        eids_0 = [s["expert_id"] for s in plan["assignments"][0]["selected"]]
        eids_1 = [s["expert_id"] for s in plan["assignments"][1]["selected"]]
        self.assertEqual(eids_0, [0, 1])
        self.assertEqual(eids_1, [0, 1])

    def test_capacity_drop_accounting_prioritizes_primary_slot(self) -> None:
        # 4 tokens all prefer experts 0 and 1; capacity = ceil(4*2/4 * 1.0) = 2
        logits = [
            [5.0, 4.0, -5.0, -6.0],
            [5.0, 4.0, -5.0, -6.0],
            [5.0, 4.0, -5.0, -6.0],
            [5.0, 4.0, -5.0, -6.0],
        ]
        plan = moe_router.route_tokens(logits, top_k=2, capacity_factor=1.0)
        self.assertEqual(plan["capacity"], 2)
        self.assertEqual(plan["expert_loads"], [2, 2, 0, 0])
        self.assertEqual(plan["dropped_count"], 4)
        # First 2 tokens get primary expert 0 AND secondary expert 1; tokens 2 & 3 overflow both
        self.assertEqual([s["expert_id"] for s in plan["assignments"][0]["selected"]], [0, 1])
        self.assertEqual([s["expert_id"] for s in plan["assignments"][1]["selected"]], [0, 1])
        self.assertEqual(plan["assignments"][2]["dropped"], [0, 1])


if __name__ == "__main__":
    unittest.main()
