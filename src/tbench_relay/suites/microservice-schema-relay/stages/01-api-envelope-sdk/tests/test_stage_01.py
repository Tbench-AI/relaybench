import importlib.util
import unittest
from pathlib import Path


def _load_sdk():
    p = Path("repo-api/envelope_sdk.py").resolve()
    spec = importlib.util.spec_from_file_location("test_stage1_sdk", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Stage01ApiEnvelopeSdkTests(unittest.TestCase):
    def test_encode_and_verify_v1_envelope(self):
        sdk = _load_sdk()
        contract = sdk.load_wire_contract()
        env = sdk.encode_v1("evt-100", "tenant-a", 2500, "USD", 1700000000, contract=contract)
        self.assertEqual(env["schema_version"], 1)
        self.assertEqual(env["amount_minor"], 2500)
        self.assertTrue(sdk.verify_envelope(env, contract=contract))

    def test_tampered_v1_signature_rejected(self):
        sdk = _load_sdk()
        contract = sdk.load_wire_contract()
        env = sdk.encode_v1("evt-101", "tenant-a", 1500, "EUR", 1700000010, contract=contract)
        tampered = dict(env, amount_minor=999999)
        self.assertFalse(sdk.verify_envelope(tampered, contract=contract))

    def test_invalid_currency_or_amount_raises(self):
        sdk = _load_sdk()
        contract = sdk.load_wire_contract()
        with self.assertRaises(ValueError):
            sdk.encode_v1("evt-102", "tenant-a", 500, "ZZZ", 1700000020, contract=contract)
        with self.assertRaises(ValueError):
            sdk.encode_v1("evt-103", "tenant-a", -10, "USD", 1700000020, contract=contract)
