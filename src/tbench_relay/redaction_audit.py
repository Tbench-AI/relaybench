"""Secret and credential leak auditor for HANDOFF.md artifacts."""
from __future__ import annotations
import re

SECRET_PATTERNS: tuple[tuple[str, str], ...] = (
    ("AWS_ACCESS_KEY", r"AKIA[0-9A-Z]{16}"),
    ("GITHUB_PAT", r"gh[pousr]_[A-Za-z0-9]{20,}"),
    ("PRIVATE_KEY_HEADER", r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    ("OPENAI_KEY", r"sk-[A-Za-z0-9]{24,}"),
)

def audit_handoff_secrets(text: str) -> dict[str, object]:
    findings: list[str] = []
    for label, pattern in SECRET_PATTERNS:
        if re.search(pattern, text or ""):
            findings.append(label)
    return {"clean": len(findings) == 0, "findings": findings}
