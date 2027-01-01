"""Static schema, timeout, and instruction/verifier path linter for local RelayBench suites."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def lint_suite_dir(suite_dir: Path) -> dict[str, Any]:
    """Statically validate a local RelayBench suite directory for structural integrity."""
    issues: list[dict[str, str]] = []
    if not suite_dir.is_dir():
        return {
            "suite_dir": str(suite_dir),
            "ok": False,
            "error_count": 1,
            "warning_count": 0,
            "issues": [{"severity": "error", "code": "STE001", "message": f"Suite directory not found: {suite_dir}"}],
        }

    spec_path = suite_dir / "environment" / "workspace" / "config" / "suite_spec.json"
    if not spec_path.is_file():
        spec_path = suite_dir / "config" / "suite_spec.json"
    if not spec_path.is_file():
        issues.append({"severity": "error", "code": "STE002", "message": "Missing suite_spec.json"})
        return {"suite_dir": str(suite_dir), "ok": False, "error_count": 1, "warning_count": 0, "issues": issues}

    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    except Exception as exc:
        issues.append({"severity": "error", "code": "STE003", "message": f"Invalid JSON in suite_spec.json: {exc}"})
        return {"suite_dir": str(suite_dir), "ok": False, "error_count": 1, "warning_count": 0, "issues": issues}

    if not spec.get("slug"):
        issues.append({"severity": "error", "code": "STE004", "message": "suite_spec.json missing non-empty `slug`."})

    raw_stages = spec.get("stages")
    stage_count = 0
    if isinstance(raw_stages, int):
        stage_count = raw_stages
        if raw_stages < 2:
            issues.append({"severity": "error", "code": "STE005", "message": "RelayBench suites must define at least 2 stages."})
    elif isinstance(raw_stages, list):
        stage_count = len(raw_stages)
        if len(raw_stages) < 2:
            issues.append({"severity": "error", "code": "STE005", "message": "RelayBench suites must define at least 2 stages."})
        seen_ids: set[str] = set()
        for idx, st in enumerate(raw_stages):
            sid = str(st.get("id") or st.get("stage_id") or "")
            if not sid:
                issues.append({"severity": "error", "code": "STE006", "message": f"Stage index {idx} missing stage `id`."})
            elif sid in seen_ids:
                issues.append({"severity": "error", "code": "STE007", "message": f"Duplicate stage id `{sid}`."})
            seen_ids.add(sid)
            timeout = st.get("timeout_sec")
            if timeout is not None and (not isinstance(timeout, (int, float)) or timeout <= 0):
                issues.append({"severity": "error", "code": "STE008", "message": f"Stage `{sid}` has invalid timeout_sec={timeout!r}."})
            instr = st.get("instruction_path")
            if isinstance(instr, str) and not (suite_dir / instr).is_file():
                issues.append({"severity": "error", "code": "STE009", "message": f"Stage `{sid}` instruction_path missing: {instr}"})
    else:
        issues.append({"severity": "error", "code": "STE005", "message": "RelayBench suites must define at least 2 stages."})

    if not (suite_dir / "environment" / "workspace").exists() and not (suite_dir / "workspace").exists() and not (suite_dir / "starter").exists():
        issues.append({"severity": "warning", "code": "STE010", "message": "No workspace/ or starter/ directory found in suite root."})

    errors = sum(1 for i in issues if i["severity"] == "error")
    warnings = sum(1 for i in issues if i["severity"] == "warning")
    return {
        "suite_dir": str(suite_dir),
        "slug": str(spec.get("slug") or suite_dir.name),
        "stage_count": stage_count,
        "ok": errors == 0,
        "error_count": errors,
        "warning_count": warnings,
        "issues": issues,
    }
