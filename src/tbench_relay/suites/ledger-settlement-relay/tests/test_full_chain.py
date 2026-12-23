import json
import unittest
from pathlib import Path
from ledger_engine import DoubleEntryLedger
import fx_settlement
import wal_recovery


class TestFullChainLedger(unittest.TestCase):
    def test_end_to_end_ledger_fx_and_wal_governance(self) -> None:
        spec = json.loads((Path.cwd() / "config" / "suite_spec.json").read_text(encoding="utf-8"))
        closed = set(spec["closed_periods"])
        rates = json.loads((Path.cwd() / "rates" / "fx_published_2026.json").read_text(encoding="utf-8"))
        frames = json.loads((Path.cwd() / "incidents" / "corrupt_tail_wal.json").read_text(encoding="utf-8"))
        led = DoubleEntryLedger()
        led.post_entry(
            "base-q3",
            "2026-Q3",
            [{"account": "1010", "minor_units": 1000}, {"account": "3000", "minor_units": -1000}],
        )
        q3_seal = led.period_seal("2026-Q3")
        # 1000 GBP * 1.2645 = 1264.5 -> ROUND_HALF_EVEN must yield 1264 (delta = 14 -> account 4910 = -14)
        fx_res = fx_settlement.settle_fx_batch(
            led,
            [{"idempotency_key": "s1", "period": "2026-Q4", "currency": "GBP", "foreign_minor": 1000, "booked_usd_minor": 1250}],
            rates,
            closed,
        )
        self.assertEqual(fx_res["posted"], 1)
        self.assertEqual(led.trial_balance()["4910"], -14)
        rec = wal_recovery.recover_torn_wal(led, frames, closed)
        self.assertEqual(led.period_seal("2026-Q3"), q3_seal)
        self.assertEqual(rec["quarantined_frames"], ["f3-torn"])
        self.assertEqual(rec["trial_balance_sum"], 0)
        # Verify recovered WAL frame f1 (+2500 on 1010, -2500 on 2010) actually landed in ledger
        bal = led.trial_balance()
        self.assertEqual(bal["2010"], -2500)
        self.assertEqual(bal["1010"], 1000 + 1264 + 2500)


if __name__ == "__main__":
    unittest.main()
