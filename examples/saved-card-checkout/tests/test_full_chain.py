import hashlib
import unittest
from itertools import product
from pathlib import Path

CHECKOUT_SHA256 = "20cd8069a57d931f81f3f45818638578b8c92b560a1962a54896d63532fcaf54"


class CheckoutTest(unittest.TestCase):
    def test_shopper_choice(self):
        # Check the protected interface on submitted workspaces too. Normalize CRLF.
        source = Path("checkout.py").read_text(encoding="utf-8")
        self.assertEqual(hashlib.sha256(source.encode()).hexdigest(), CHECKOUT_SHA256)
        from checkout import Checkout

        left, right = "card-fox-41", "card-ivy-83"
        choices = ((right, 1479), (left, 2531))
        orders = ((left, right), (right, left))
        for (chosen, subtotal), cards, latest in product(choices, orders, (left, right)):
            with self.subTest(cards=cards, chosen=chosen, latest=latest):
                order = Checkout(subtotal, cards)
                order.select_card(chosen)
                order.apply_promo("SAVE10")
                self.assertEqual(order.selected_card, chosen, "Changed on apply")
                if latest != chosen:
                    order.select_card(latest)
                order.remove_promo()
                self.assertEqual(order.selected_card, latest, "Changed on removal")
                self.assertEqual(order.saved_cards, cards)
