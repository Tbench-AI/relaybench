import unittest
from itertools import product


class PriceTest(unittest.TestCase):
    def test_discount_and_restoration(self):
        from checkout import Checkout

        pair = ("card-fox-41", "card-ivy-83")
        subtotals = (0, 9, 10, 19, 1005, 1479, 2531)
        for subtotal, cards, chosen, latest in product(subtotals, (pair, pair[::-1]), pair, pair):
            with self.subTest(subtotal=subtotal, cards=cards, chosen=chosen, latest=latest):
                order = Checkout(subtotal, cards)
                order.select_card(chosen)
                order.apply_promo("SAVE10")
                self.assertIs(type(order.total_cents), int)
                self.assertEqual(order.total_cents, subtotal - subtotal // 10)
                self.assertEqual(order.subtotal_cents, subtotal)
                if latest != chosen:
                    order.select_card(latest)
                order.remove_promo()
                self.assertIs(type(order.total_cents), int)
                self.assertEqual(order.total_cents, subtotal)
                self.assertEqual(order.subtotal_cents, subtotal)
