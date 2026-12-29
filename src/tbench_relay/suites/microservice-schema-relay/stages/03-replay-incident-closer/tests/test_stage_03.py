import importlib.util
import unittest
from pathlib import Path


def _load(rel: str, name: str):
    p = Path(rel).resolve()
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Stage03ReplayIncidentCloserTests(unittest.TestCase):
    def test_blocks_schema_downgrade_replay_v2_to_v1(self):
        sdk = _load("repo-api/envelope_sdk.py", "test_s3_sdk")
        guard_mod = _load("repo-worker/replay_guard.py", "test_s3_guard")
        contract = sdk.load_wire_contract()
        now = 1700001000
        e2 = sdk.encode_v2("evt-900", "globex", 4000, "USD", now - 10, "idem-900", "tr-900", 1, contract=contract)
        downgraded_v1 = sdk.encode_v1("evt-900", "globex", 4000, "USD", now - 5, contract=contract)

        proc = guard_mod.GuardedBatchProcessor()
        r1 = proc.process_batch([e2], now_epoch=now, atomic=True)
        self.assertFalse(r1["rolled_back"])
        self.assertEqual(len(r1["accepted"]), 1)

        r2 = proc.process_batch([downgraded_v1], now_epoch=now, atomic=True)
        self.assertTrue(r2["rolled_back"])
        self.assertEqual(len(r2["accepted"]), 0)
        self.assertTrue(any(item["reason"] == "schema_downgrade_replay" for item in r2["rejected"]))
        self.assertEqual(proc.ledger_minor_by_tenant["globex"], 4000)

    def test_clock_skew_exceeded_rejected(self):
        sdk = _load("repo-api/envelope_sdk.py", "test_s3_sdk2")
        guard_mod = _load("repo-worker/replay_guard.py", "test_s3_guard2")
        contract = sdk.load_wire_contract()
        now = 1700002000
        stale = sdk.encode_v2("evt-stale", "globex", 500, "USD", now - 600, "idem-s", "tr-s", 0, contract=contract)
        proc = guard_mod.GuardedBatchProcessor()
        res = proc.process_batch([stale], now_epoch=now, atomic=True)
        self.assertTrue(res["rolled_back"])
        self.assertTrue(any(item["reason"] == "clock_skew_exceeded" for item in res["rejected"]))
        self.assertEqual(proc.ledger_minor_by_tenant, {})

    def test_atomic_rollback_preserves_prior_state_on_poison_batch(self):
        sdk = _load("repo-api/envelope_sdk.py", "test_s3_sdk3")
        guard_mod = _load("repo-worker/replay_guard.py", "test_s3_guard3")
        contract = sdk.load_wire_contract()
        now = 1700003000
        good1 = sdk.encode_v2("evt-g1", "initech", 1200, "EUR", now - 20, "idem-g1", "tr-g1", 2, contract=contract)
        good2 = sdk.encode_v2("evt-g2", "initech", 3300, "EUR", now - 15, "idem-g2", "tr-g2", 3, contract=contract)
        poison_downgrade = sdk.encode_v1("evt-g1", "initech", 1200, "EUR", now - 5, contract=contract)

        proc = guard_mod.GuardedBatchProcessor()
        proc.process_batch([good1], now_epoch=now, atomic=True)
        res = proc.process_batch([good2, poison_downgrade], now_epoch=now, atomic=True)
        self.assertTrue(res["rolled_back"])
        self.assertEqual(proc.ledger_minor_by_tenant["initech"], 1200)
        self.assertNotIn("evt-g2", proc.seen_event_versions)
        self.assertNotIn("idem-g2", proc.seen_idempotency_keys)
