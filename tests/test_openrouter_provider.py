"""Regression tests for OpenRouter provider preflight, retries, strict edits, accounting, and budget caps."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from tbench_relay.eval import run_evaluation
from tbench_relay.providers.openrouter import (
    OpenRouterError,
    apply_file_blocks_transactional,
    parse_file_blocks_strict,
    preflight_openrouter_models,
    run_openrouter_stage,
)
from tbench_relay.route import plan_budgeted_route
from tbench_relay.suites import select_suites


class _FakeHTTPResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._bytes = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._bytes

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def test_preflight_validates_live_catalog_and_rejects_unavailable_models(monkeypatch) -> None:
    catalog_payload = {
        "data": [
            {
                "id": "openai/gpt-5.4",
                "canonical_slug": "openai/gpt-5.4",
                "context_length": 400000,
                "pricing": {"prompt": "0.0000025", "completion": "0.000015"},
            },
            {
                "id": "anthropic/claude-sonnet-4.6",
                "canonical_slug": "anthropic/claude-sonnet-4.6",
                "context_length": 200000,
                "pricing": {"prompt": "0.000003", "completion": "0.000015"},
            },
        ]
    }
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=30.0: _FakeHTTPResponse(catalog_payload))

    info = preflight_openrouter_models(["openai/gpt-5.4", "anthropic/claude-sonnet-4.6"])
    assert info["openai/gpt-5.4"]["prompt_usd_per_token"] == pytest.approx(2.5e-6)

    with pytest.raises(OpenRouterError) as exc_info:
        preflight_openrouter_models(["openai/gpt-5.4", "google/gemini-2.5-pro"])
    assert exc_info.value.error_code == "MODEL_UNAVAILABLE"


def test_strict_file_parser_rejects_truncated_nested_traversal_and_path_conflicts(tmp_path: Path) -> None:
    with pytest.raises(OpenRouterError) as trunc_err:
        parse_file_blocks_strict("=== FILE: app.py ===\ndef x():\n    return 1\n")
    assert trunc_err.value.error_code == "TRUNCATED_RESPONSE"

    # Nested FILE header before END FILE must be rejected
    with pytest.raises(OpenRouterError) as nested_err:
        parse_file_blocks_strict("=== FILE: a.py ===\n=== FILE: b.py ===\nx=1\n=== END FILE ===\n")
    assert nested_err.value.error_code == "TRUNCATED_RESPONSE"

    with pytest.raises(OpenRouterError) as trav_err:
        parse_file_blocks_strict("=== FILE: ../escape.py ===\nx = 1\n=== END FILE ===\n")
    assert trav_err.value.error_code == "EDIT_PROTOCOL_ERROR"

    # File vs directory conflict (`a` and `a/b`) MUST fail BEFORE writing `a`
    conflict_blocks = parse_file_blocks_strict(
        "=== FILE: a ===\n1\n=== END FILE ===\n=== FILE: a/b ===\n2\n=== END FILE ===\n"
    )
    with pytest.raises(OpenRouterError) as conf_err:
        apply_file_blocks_transactional(conflict_blocks, tmp_path)
    assert conf_err.value.error_code == "EDIT_PROTOCOL_ERROR"
    assert not (tmp_path / "a").exists()

    # Protected glob violation MUST fail BEFORE writing ok.py
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "suite_spec.json").write_text('{"locked": true}\n', encoding="utf-8")
    blocks = parse_file_blocks_strict(
        "=== FILE: ok.py ===\nx = 1\n=== END FILE ===\n"
        "=== FILE: config/suite_spec.json ===\n{}\n=== END FILE ===\n"
    )
    with pytest.raises(OpenRouterError) as prot_err:
        apply_file_blocks_transactional(blocks, tmp_path, protected_globs=["config/suite_spec.json"])
    assert prot_err.value.error_code == "PROTECTED_FILE_VIOLATION"
    assert not (tmp_path / "ok.py").exists()


def test_openrouter_stage_retries_429_with_retry_after_and_uses_provider_cost(tmp_path: Path, monkeypatch) -> None:
    calls = {"n": 0}
    slept: list[float] = []

    def fake_urlopen(req, timeout=120.0):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(
                url=req.full_url,
                code=429,
                msg="Too Many Requests",
                hdrs={"Retry-After": "2.5"},
                fp=io.BytesIO(b'{"error":{"message":"rate limited gen-secretbilling999"}}'),
            )
        return _FakeHTTPResponse(
            {
                "id": "gen-secretbillingid999999",
                "model": "openai/gpt-5.4",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": "=== FILE: hello.py ===\nVALUE = 42\n=== END FILE ===\n"},
                    }
                ],
                "usage": {
                    "prompt_tokens": 1000,
                    "completion_tokens": 200,
                    "total_tokens": 1200,
                    "cost": 0.0055,
                },
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    res = run_openrouter_stage(
        model_id="openai/gpt-5.4",
        instruction_text="Write hello.py",
        workspace=tmp_path,
        api_key="test-key",
        sleep_fn=slept.append,
    )
    assert calls["n"] == 2
    assert slept == [2.5]
    assert res["returned_model"] == "openai/gpt-5.4"
    assert res["cost_usd"] == pytest.approx(0.0055)
    assert res["cost_source"] == "provider_reported"
    assert res["accounting_complete"] is True
    assert "gen-secretbillingid999999" not in json.dumps(res)
    assert (tmp_path / "hello.py").read_text(encoding="utf-8").strip() == "VALUE = 42"


def test_openrouter_stage_sanitizes_errors_and_books_rejected_completion_cost(
    tmp_path: Path, monkeypatch
) -> None:
    # HTTP 400 containing a synthetic gen-* ID must redact it in exception message
    def fake_err(req, timeout=120.0):
        raise urllib.error.HTTPError(
            url=req.full_url,
            code=400,
            msg="Bad Request",
            hdrs={},
            fp=io.BytesIO(b'{"error":{"message":"failed gen-leaked1234567890"}}'),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_err)
    with pytest.raises(OpenRouterError) as http_err:
        run_openrouter_stage(
            model_id="openai/gpt-5.4",
            instruction_text="Write a.py",
            workspace=tmp_path,
            api_key="test-key",
            max_retries=0,
        )
    assert "gen-leaked1234567890" not in str(http_err.value)
    assert "[REDACTED_GEN_ID]" in str(http_err.value)

    # Rejected truncated completion MUST still attach billed cost_usd & tokens on OpenRouterError!
    trunc_payload = {
        "model": "openai/gpt-5.4",
        "choices": [{"finish_reason": "length", "message": {"content": "=== FILE: a.py ===\nx=1"}}],
        "usage": {"prompt_tokens": 500, "completion_tokens": 400, "cost": 0.02},
    }
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=120.0: _FakeHTTPResponse(trunc_payload))
    with pytest.raises(OpenRouterError) as trunc_exc:
        run_openrouter_stage(
            model_id="openai/gpt-5.4",
            instruction_text="Write a.py",
            workspace=tmp_path,
            api_key="test-key",
            max_retries=0,
        )
    assert trunc_exc.value.error_code == "TRUNCATED_RESPONSE"
    assert trunc_exc.value.accounting is not None
    assert trunc_exc.value.accounting["cost_usd"] == pytest.approx(0.02)


def test_openrouter_eval_books_rejected_spend_enforces_budget_and_router_rejects_unknown_pricing(
    monkeypatch,
) -> None:
    # Unregistered model with unknown pricing MUST be rejected by route planner
    suite = select_suites(["ledger-settlement-relay"])[0]
    with pytest.raises(ValueError, match="unknown pricing"):
        plan_budgeted_route(suite, budget_usd=5.0, candidate_models=["custom/unregistered-model"])

    # In eval: Stage 0 completion is rejected (truncated) with $0.02 billed against $0.015 cap ->
    # spend MUST be recorded as $0.02 and Stage 1 MUST halt with BUDGET_EXCEEDED without another HTTP call!
    post_calls = {"n": 0}

    def fake_urlopen(req, timeout=120.0):
        if req.get_method() == "GET":
            return _FakeHTTPResponse(
                {
                    "data": [
                        {
                            "id": "openai/gpt-5.4",
                            "pricing": {"prompt": "0.0000025", "completion": "0.000015"},
                        }
                    ]
                }
            )
        post_calls["n"] += 1
        return _FakeHTTPResponse(
            {
                "model": "openai/gpt-5.4",
                "choices": [{"finish_reason": "length", "message": {"content": "=== FILE: x.py ===\n1"}}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 300, "cost": 0.02},
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    report = run_evaluation(
        suite_selectors=["ledger-settlement-relay"],
        driver="openrouter",
        chain=["openai/gpt-5.4"],
        trials=1,
        sandbox="local",
        api_key="test-key",
        max_budget_usd=0.015,
    )
    ex = report["execution"]
    assert post_calls["n"] == 1
    assert ex["total_spend_usd"] == pytest.approx(0.02)
    assert ex["budget_exhausted"] is True
    assert ex["coverage"] == "partial"
    assert ex["leaderboard_eligible"] is False
    legs = report["tasks"][0]["trials"][0]["legs"]
    assert legs[0]["error_code"] == "TRUNCATED_RESPONSE"
    assert legs[0]["cost_usd"] == pytest.approx(0.02)
    assert legs[1]["error_code"] == "BUDGET_EXCEEDED"
