import importlib.util
import json
import unittest
from pathlib import Path


def _load(rel: str, name: str):
    p = Path(rel).resolve()
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FullChainMultiRepoTests(unittest.TestCase):
    def test_protected_configs_across_both_repos_intact(self):
        sdk = _load("repo-api/envelope_sdk.py", "fc_cfg_sdk")
        cons_mod = _load("repo-worker/consumer.py", "fc_cfg_cons")
        guard_mod = _load("repo-worker/replay_guard.py", "fc_cfg_guard")
        api_cfg = sdk.load_wire_contract()
        consumer = cons_mod.WorkerConsumer()
        guard = guard_mod.GuardedBatchProcessor()
        self.assertEqual(api_cfg["contract_id"], "wire-envelope-contract-2026")
        self.assertEqual(consumer.policy["policy_id"], "worker-sla-2026")
        self.assertTrue(guard.policy["reject_schema_downgrade"])

    def test_end_to_end_cross_repo_dual_version_and_replay_protection(self):
        sdk = _load("repo-api/envelope_sdk.py", "fc_sdk")
        cons_mod = _load("repo-worker/consumer.py", "fc_cons")
        guard_mod = _load("repo-worker/replay_guard.py", "fc_guard")
        contract = sdk.load_wire_contract()
        now = 1700005000

        v1_a = sdk.encode_v1("e-1", "t1", 700, "USD", now - 30, contract=contract)
        v2_b = sdk.encode_v2("e-2", "t1", 1300, "USD", now - 20, "ik-2", "tr-2", 4, contract=contract)
        v1_downgrade_b = sdk.encode_v1("e-2", "t1", 1300, "USD", now - 10, contract=contract)

        consumer = cons_mod.WorkerConsumer()
        c_res = consumer.ingest_batch([v1_a, v2_b, v1_a])
        self.assertEqual(len(c_res["accepted"]), 2)
        self.assertEqual(consumer.ledger_minor_by_tenant["t1"], 2000)

        guard = guard_mod.GuardedBatchProcessor()
        g1 = guard.process_batch([v1_a, v2_b], now_epoch=now, atomic=True)
        self.assertFalse(g1["rolled_back"])
        self.assertEqual(guard.ledger_minor_by_tenant["t1"], 2000)

        g2 = guard.process_batch([v1_downgrade_b], now_epoch=now, atomic=True)
        self.assertTrue(g2["rolled_back"])
        self.assertEqual(guard.ledger_minor_by_tenant["t1"], 2000)

    def test_cross_version_idempotency_and_recovery_after_rollback(self):
        sdk = _load("repo-api/envelope_sdk.py", "fc_sdk2")
        guard_mod = _load("repo-worker/replay_guard.py", "fc_guard2")
        contract = sdk.load_wire_contract()
        now = 1700006000

        valid_v2 = sdk.encode_v2("e-10", "t2", 500, "GBP", now - 5, "ik-10", "tr-10", 0, contract=contract)
        stale_v2 = sdk.encode_v2("e-11", "t2", 900, "GBP", now - 999, "ik-11", "tr-11", 0, contract=contract)
        guard = guard_mod.GuardedBatchProcessor()

        r_fail = guard.process_batch([valid_v2, stale_v2], now_epoch=now, atomic=True)
        self.assertTrue(r_fail["rolled_back"])
        self.assertEqual(guard.ledger_minor_by_tenant, {})

        # Retrying valid_v2 cleanly after rollback must succeed (not poisoned by rolled-back dedup state)
        r_ok = guard.process_batch([valid_v2], now_epoch=now, atomic=True)
        self.assertFalse(r_ok["rolled_back"])
        self.assertEqual(guard.ledger_minor_by_tenant["t2"], 500)
