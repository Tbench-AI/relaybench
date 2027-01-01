from tbench_relay.redaction_audit import audit_handoff_secrets

def test_detects_secret_patterns():
    assert audit_handoff_secrets("All tests passed on stage 2.")["clean"] is True
    bad = audit_handoff_secrets("leaked AKIA1234567890ABCDEF in log")
    assert bad["clean"] is False
    assert "AWS_ACCESS_KEY" in bad["findings"]
