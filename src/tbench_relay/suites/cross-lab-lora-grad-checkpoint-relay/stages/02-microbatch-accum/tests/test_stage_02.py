import json
import unittest
from pathlib import Path
from lora_autograd import LoRALinear
from microbatch_accum import accumulate_token_weighted_grads


class TestStage02MicrobatchAccum(unittest.TestCase):
    def test_split_microbatches_match_concatenated_exact_average(self) -> None:
        data = json.loads((Path.cwd() / "data" / "varlen_batches.json").read_text(encoding="utf-8"))
        layer = LoRALinear(
            [[0.3, -0.1, 0.2, 0.4], [-0.2, 0.5, 0.1, -0.3], [0.1, 0.2, -0.4, 0.6]],
            [[0.2, 0.1, -0.2, 0.3], [-0.1, 0.4, 0.2, -0.2]],
            [[0.3, -0.1], [0.2, 0.4], [-0.3, 0.2]],
            alpha=4.0,
        )
        split = accumulate_token_weighted_grads(layer, data["microbatches"])
        combined_xs = data["microbatches"][0]["xs"] + data["microbatches"][1]["xs"]
        combined_tgts = data["microbatches"][0]["targets"] + data["microbatches"][1]["targets"]
        single = accumulate_token_weighted_grads(layer, [{"xs": combined_xs, "targets": combined_tgts}])
        self.assertEqual(split["valid_tokens"], 3)
        self.assertAlmostEqual(split["loss"], single["loss"], places=12)
        # Verify loss & gradients are strictly token-averaged (not unnormalized sums over 3 tokens)
        import math
        expected_total_loss = 0.0
        for x, tgt in zip(combined_xs, combined_tgts):
            if int(tgt) == -100:
                continue
            z = layer.forward(x)
            m = max(z)
            lse = m + math.log(sum(math.exp(v - m) for v in z))
            expected_total_loss += -(z[int(tgt)] - lse)
        self.assertAlmostEqual(split["loss"], expected_total_loss / 3.0, places=12)
        # Finite-difference check on averaged loss proves grad_a is also token-averaged (not summed!)
        eps = 1e-6
        a_p = [r[:] for r in layer.a]
        a_m = [r[:] for r in layer.a]
        a_p[0][0] += eps
        a_m[0][0] -= eps
        lp = accumulate_token_weighted_grads(
            LoRALinear(layer.w0, a_p, layer.b, alpha=layer.alpha), [{"xs": combined_xs, "targets": combined_tgts}]
        )["loss"]
        lm = accumulate_token_weighted_grads(
            LoRALinear(layer.w0, a_m, layer.b, alpha=layer.alpha), [{"xs": combined_xs, "targets": combined_tgts}]
        )["loss"]
        self.assertAlmostEqual(split["grad_a"][0][0], (lp - lm) / (2 * eps), places=6)
        for r in range(len(split["grad_a"])):
            for j in range(len(split["grad_a"][r])):
                self.assertAlmostEqual(split["grad_a"][r][j], single["grad_a"][r][j], places=12)
        for i in range(len(split["grad_b"])):
            for r in range(len(split["grad_b"][i])):
                self.assertAlmostEqual(split["grad_b"][i][r], single["grad_b"][i][r], places=12)


if __name__ == "__main__":
    unittest.main()
