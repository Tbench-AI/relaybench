"""The checkout owns the order and delegates price changes to promotions."""

import promotions


class Checkout:
    def __init__(self, subtotal_cents, saved_cards):
        self.subtotal_cents = subtotal_cents
        self.saved_cards = tuple(saved_cards)
        self.reset()

    def reset(self):
        self.total_cents = self.subtotal_cents
        self.selected_card = self.saved_cards[0]

    def select_card(self, card_id):
        if card_id not in self.saved_cards:
            raise ValueError("Unknown card")
        self.selected_card = card_id

    def apply_promo(self, code):
        promotions.apply_promo(self, code)

    def remove_promo(self):
        promotions.remove_promo(self)
