import json
import unittest
from pathlib import Path
from ledger_engine import DoubleEntryLedger
import wal_recovery


class TestStage03WAL(unittest.TestCase):
    def test_torn_wal_salvage_closed_period_and_shadow_exclusion(self) -> None:
        frames = json.loads((Path.cwd() / "incidents" / "corrupt_tail_wal.json").read_text(encoding="utf-8"))
        led = DoubleEntryLedger()
        led.post_entry(
            "q3-open",
            "2026-Q3",
            [{"account": "1010", "minor_units": 500}, {"account": "3000", "minor_units": -500}],
        )
        q3_seal = led.period_seal("2026-Q3")
        closed_frame = {
            "frame_id": "f4-closed",
            "committed": True,
            "dry_run_shadow": False,
            "period": "2026-Q3",
            "lines": [{"account": "1010", "minor_units": 777}, {"account": "2010", "minor_units": -777}],
        }
        out = wal_recovery.recover_torn_wal(led, [*frames, closed_frame], {"2026-Q3"})
        self.assertEqual(out["replayed_frames"], 1)
        self.assertEqual(out["quarantined_frames"], ["f3-torn", "f4-closed"])
        self.assertEqual(out["trial_balance_sum"], 0)
        # Verify via documented public API only (no private attribute coupling)
        self.assertEqual(led.period_seal("2026-Q3"), q3_seal)
        bal = led.trial_balance()
        self.assertEqual(bal["1010"], 3000)
        self.assertEqual(bal["2010"], -2500)


if __name__ == "__main__":
    unittest.main()
