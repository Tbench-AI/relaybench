"""Tests for semantic pre-edit intent coordination and post-edit AST scope guard."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tbench_relay.cli import main as cli_main
from tbench_relay.intent import (
    INTENT_SCHEMA_VERSION,
    IntentLedger,
    SymbolTarget,
    verify_declared_scope,
)
from tbench_relay.worktree import check_worker_intents


def test_sqlite_wal_declare_and_list(tmp_path: Path) -> None:
    db = tmp_path / "intent.db"
    ledger = IntentLedger(db)
    plan = ledger.declare_plan(
        agent_id="astra-s1",
        stage_id="01-core",
        machine_id="host-a",
        summary="Refactor PaymentService",
        targets=[SymbolTarget.from_spec("src/pay.py::PaymentService=replace")],
    )
    assert plan.plan_id.startswith("plan-")
    loaded = ledger.list_plans()
    assert len(loaded) == 1
    assert loaded[0].targets[0].qualified_key == "src/pay.py::PaymentService"


def test_detect_conflicts_classifications(tmp_path: Path) -> None:
    ledger = IntentLedger(tmp_path / "intent.db")
    ledger.declare_plan(
        agent_id="laptop-agent",
        stage_id="01",
        machine_id="laptop",
        targets=[
            SymbolTarget.from_spec("src/pay.py::PaymentService=extend"),
            SymbolTarget.from_spec("src/auth.py::verify_token=modify"),
            SymbolTarget.from_spec("HANDOFF.md::Stage1=modify"),
        ],
    )
    ledger.declare_plan(
        agent_id="cloud-agent",
        stage_id="02",
        machine_id="cloud",
        targets=[
            SymbolTarget.from_spec("src/pay.py::PaymentService=replace"),
            SymbolTarget.from_spec("src/auth.py::verify_token=modify"),
            SymbolTarget.from_spec("HANDOFF.md::Stage1=modify"),
        ],
    )
    conflicts = ledger.detect_conflicts()
    kinds = {(c["file_path"], c["symbol_name"]): (c["kind"], c["severity"]) for c in conflicts}
    assert kinds[("src/pay.py", "PaymentService")] == ("destructive_vs_additive", "CRITICAL")
    assert kinds[("HANDOFF.md", "Stage1")] == ("handoff_section_collision", "HIGH")
    assert kinds[("src/auth.py", "verify_token")] == ("concurrent_modify", "HIGH")


def test_read_only_targets_do_not_conflict(tmp_path: Path) -> None:
    ledger = IntentLedger(tmp_path / "intent.db")
    ledger.declare_plan(agent_id="a", stage_id="01", targets=[SymbolTarget.from_spec("src/a.py::foo=read")])
    ledger.declare_plan(agent_id="b", stage_id="02", targets=[SymbolTarget.from_spec("src/a.py::foo=replace")])
    assert ledger.detect_conflicts() == []


def test_sync_bundle_zero_source_and_idempotent(tmp_path: Path) -> None:
    src = IntentLedger(tmp_path / "src.db")
    src.declare_plan(
        agent_id="worker-a",
        stage_id="01",
        machine_id="ci-runner-1",
        summary="Update routing table",
        targets=[SymbolTarget.from_spec("src/router.py::select_node=modify")],
    )
    bundle = src.export_sync_bundle()
    assert bundle["schema_version"] == INTENT_SCHEMA_VERSION
    assert bundle["source_code_included"] is False
    assert "def select_node" not in json.dumps(bundle)

    dst = IntentLedger(tmp_path / "dst.db")
    res = dst.import_sync_bundle(bundle)
    assert res["imported"] == 1
    assert len(dst.list_plans()) == 1

    # Tampered bundle must fail closed
    tampered = dict(bundle)
    tampered["plan_count"] = 99
    with pytest.raises(ValueError, match="SHA-256"):
        dst.import_sync_bundle(tampered)


def test_verify_declared_scope_catches_undeclared_ast_edit(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    base_code = "def alpha():\n    return 1\n\ndef beta():\n    return 2\n"
    new_code = "def alpha():\n    return 10\n\ndef beta():\n    return 99\n"
    (ws / "mod.py").write_text(new_code, encoding="utf-8")

    ledger = IntentLedger(tmp_path / "intent.db")
    ledger.declare_plan(
        agent_id="neon-s2",
        stage_id="02",
        targets=[SymbolTarget.from_spec("mod.py::alpha=modify")],
    )
    report = verify_declared_scope(ledger, "neon-s2", ws, base_files_map={"mod.py": base_code})
    assert report["ok"] is False
    assert len(report["undeclared_edits"]) == 1
    assert report["undeclared_edits"][0]["symbol_name"] == "beta"

    # Declaring beta makes scope check pass
    ledger.declare_plan(
        agent_id="neon-s2",
        stage_id="02",
        targets=[SymbolTarget.from_spec("mod.py::beta=modify")],
    )
    report_ok = verify_declared_scope(ledger, "neon-s2", ws, base_files_map={"mod.py": base_code})
    assert report_ok["ok"] is True
    assert report_ok["undeclared_edits"] == []


def test_worktree_check_worker_intents_helper(tmp_path: Path) -> None:
    store = tmp_path / "intent.db"
    ledger = IntentLedger(store)
    ledger.declare_plan(agent_id="w0", stage_id="01", targets=[SymbolTarget.from_spec("a.py::Fn=replace")])
    ledger.declare_plan(agent_id="w1", stage_id="01", targets=[SymbolTarget.from_spec("a.py::Fn=extend")])
    res = check_worker_intents(store)
    assert res["ok"] is False
    assert res["critical_count"] == 1


def test_cli_intent_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = str(tmp_path / "cli_intent.db")
    bundle_path = str(tmp_path / "sync.json")
    assert cli_main(["intent", "declare", "--store", store, "--agent", "a1", "--stage", "s1", "--target", "x.py::Svc=replace"]) == 0
    assert cli_main(["intent", "declare", "--store", store, "--agent", "a2", "--stage", "s2", "--target", "x.py::Svc=extend"]) == 0
    capsys.readouterr()
    assert cli_main(["intent", "check", "--store", store, "--fail-on", "critical", "--json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert out["conflict_count"] == 1
    assert cli_main(["intent", "sync", "--store", store, "--export", bundle_path]) == 0
    assert Path(bundle_path).is_file()
    assert cli_main(["intent", "list", "--store", store]) == 0
    assert cli_main(["intent", "clear", "--store", store, "--agent", "a1"]) == 0
    assert cli_main(["intent", "check", "--store", store, "--fail-on", "critical"]) == 0
