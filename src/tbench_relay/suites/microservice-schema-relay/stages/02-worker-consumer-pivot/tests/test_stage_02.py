import importlib.util
import unittest
from pathlib import Path


def _load(rel: str, name: str):
    p = Path(rel).resolve()
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Stage02WorkerConsumerPivotTests(unittest.TestCase):
    def test_v2_envelope_and_v1_backward_compat(self):
        sdk = _load("repo-api/envelope_sdk.py", "test_s2_sdk")
        contract = sdk.load_wire_contract()
        e1 = sdk.encode_v1("evt-v1", "acme", 1000, "USD", 1700000100, contract=contract)
        e2 = sdk.encode_v2("evt-v2", "acme", 2200, "GBP", 1700000105, "idem-2", "tr-2", 3, contract=contract)
        self.assertTrue(sdk.verify_envelope(e1, contract=contract))
        self.assertTrue(sdk.verify_envelope(e2, contract=contract))
        self.assertEqual(e2["schema_version"], 2)

    def test_mixed_v1_v2_batch_dedup_and_ledger(self):
        sdk = _load("repo-api/envelope_sdk.py", "test_s2_sdk2")
        cons_mod = _load("repo-worker/consumer.py", "test_s2_consumer")
        contract = sdk.load_wire_contract()
        e1 = sdk.encode_v1("evt-1", "acme", 1000, "USD", 1700000100, contract=contract)
        e2 = sdk.encode_v2("evt-2", "acme", 2500, "USD", 1700000105, "idem-k2", "tr-1", 2, contract=contract)
        e2_dup = sdk.encode_v2("evt-2b", "acme", 2500, "USD", 1700000106, "idem-k2", "tr-2", 2, contract=contract)
        consumer = cons_mod.WorkerConsumer()
        out = consumer.ingest_batch([e1, e1, e2, e2_dup])
        self.assertEqual(len(out["accepted"]), 2)
        self.assertEqual(len(out["duplicates"]), 2)
        self.assertEqual(len(out["dlq"]), 0)
        self.assertEqual(consumer.ledger_minor_by_tenant["acme"], 3500)

    def test_tampered_and_oversized_batch_handling(self):
        sdk = _load("repo-api/envelope_sdk.py", "test_s2_sdk3")
        cons_mod = _load("repo-worker/consumer.py", "test_s2_consumer3")
        contract = sdk.load_wire_contract()
        bad = dict(sdk.encode_v2("evt-bad", "acme", 500, "EUR", 1700000110, "idem-bad", "tr-bad", 1, contract=contract))
        bad["signature"] = "0" * 64
        consumer = cons_mod.WorkerConsumer()
        out = consumer.ingest_batch([bad])
        self.assertEqual(len(out["accepted"]), 0)
        self.assertEqual(len(out["dlq"]), 1)
        with self.assertRaises(ValueError):
            consumer.ingest_batch([bad] * 101)
