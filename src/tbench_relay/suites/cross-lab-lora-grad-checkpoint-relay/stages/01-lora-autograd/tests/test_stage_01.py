import unittest
from lora_autograd import LoRALinear


class TestStage01LoRAAutograd(unittest.TestCase):
    def test_zero_b_identity_and_finite_diff_jacobian(self) -> None:
        w0 = [[0.5, -0.2, 0.1, 0.3], [0.1, 0.4, -0.3, 0.2], [-0.4, 0.1, 0.6, -0.1]]
        a = [[0.2, -0.1, 0.3, 0.4], [-0.3, 0.5, 0.1, -0.2]]
        b_zero = [[0.0, 0.0], [0.0, 0.0], [0.0, 0.0]]
        layer0 = LoRALinear(w0, a, b_zero, alpha=4.0)
        x = [1.0, -0.5, 0.8, 0.2]
        y0 = layer0.forward(x)
        for i in range(3):
            self.assertAlmostEqual(y0[i], sum(w0[i][j] * x[j] for j in range(4)), places=12)

        b = [[0.3, -0.2], [-0.1, 0.4], [0.2, 0.5]]
        layer = LoRALinear(w0, a, b, alpha=4.0)
        gy = [0.7, -0.4, 0.9]
        grads = layer.backward(x, gy)
        self.assertIsNone(grads["grad_w0"])
        eps = 1e-6

        for r in range(len(a)):
            for j in range(len(a[0])):
                a_p = [row[:] for row in a]
                a_m = [row[:] for row in a]
                a_p[r][j] += eps
                a_m[r][j] -= eps
                lp = sum(LoRALinear(w0, a_p, b, 4.0).forward(x)[k] * gy[k] for k in range(3))
                lm = sum(LoRALinear(w0, a_m, b, 4.0).forward(x)[k] * gy[k] for k in range(3))
                self.assertAlmostEqual(grads["grad_a"][r][j], (lp - lm) / (2 * eps), places=6)

        for i in range(len(b)):
            for r in range(len(b[0])):
                b_p = [row[:] for row in b]
                b_m = [row[:] for row in b]
                b_p[i][r] += eps
                b_m[i][r] -= eps
                lp = sum(LoRALinear(w0, a, b_p, 4.0).forward(x)[k] * gy[k] for k in range(3))
                lm = sum(LoRALinear(w0, a, b_m, 4.0).forward(x)[k] * gy[k] for k in range(3))
                self.assertAlmostEqual(grads["grad_b"][i][r], (lp - lm) / (2 * eps), places=6)

        for j in range(len(x)):
            x_p = x[:]
            x_m = x[:]
            x_p[j] += eps
            x_m[j] -= eps
            lp = sum(LoRALinear(w0, a, b, 4.0).forward(x_p)[k] * gy[k] for k in range(3))
            lm = sum(LoRALinear(w0, a, b, 4.0).forward(x_m)[k] * gy[k] for k in range(3))
            self.assertAlmostEqual(grads["grad_x"][j], (lp - lm) / (2 * eps), places=6)


if __name__ == "__main__":
    unittest.main()
