"""Regression tests for OpenRouter provider preflight, retries, strict edits, accounting, and budget caps."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from tbench_relay.contracts import ContractError, extract_run_facts, parse_contract, verify_contract_runtime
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


_MODEL = "openai/gpt-5.4"
_CATALOG = {"data": [{"id": _MODEL, "pricing": {"prompt": "0.0000025", "completion": "0.000015"}}]}
_SMALL_USAGE = {"prompt_tokens": 150, "completion_tokens": 50, "total_tokens": 200, "cost": 0.001}


def _completion(usage: dict[str, Any] | None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": _MODEL,
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"content": "=== FILE: hello.py ===\nVALUE = 42\n=== END FILE ===\n"},
            }
        ],
    }
    if usage is not None:
        payload["usage"] = usage
    return payload


def _script_openrouter(
    monkeypatch, completion: dict[str, Any], *, rate_limited_first_usage: dict[str, Any] | None = None
) -> None:
    posts = {"n": 0}

    def fake_urlopen(req, timeout=120.0):
        if req.get_method() == "GET":
            return _FakeHTTPResponse(_CATALOG)
        posts["n"] += 1
        if posts["n"] == 1 and rate_limited_first_usage is not None:
            raise urllib.error.HTTPError(
                url=req.full_url,
                code=429,
                msg="Too Many Requests",
                hdrs={"Retry-After": "0"},
                fp=io.BytesIO(
                    json.dumps({"error": {"message": "rate limited"}, "usage": rate_limited_first_usage}).encode("utf-8")
                ),
            )
        return _FakeHTTPResponse(completion)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)


def _run_stage(tmp_path: Path, **kwargs: Any) -> dict[str, Any]:
    return run_openrouter_stage(
        model_id=_MODEL, instruction_text="Write hello.py", workspace=tmp_path, api_key="test-key", **kwargs
    )


def _eval_first_leg(tmp_path: Path) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    report = run_evaluation(
        suite_selectors=["ledger-settlement-relay"],
        driver="openrouter",
        chain=[_MODEL],
        trials=1,
        sandbox="local",
        api_key="test-key",
    )
    leg = report["tasks"][0]["trials"][0]["legs"][0]
    run_path = tmp_path / "run.json"
    run_path.write_text(json.dumps(report), encoding="utf-8")
    selection = {"suite": "ledger-settlement-relay", "trial": 0, "stage": leg["stage_id"]}
    return run_path, leg, selection


def _cap(clause: str):
    return parse_contract(f"handoff H from A ensures {clause} to B requires {clause}")


@pytest.mark.parametrize(
    ("first_usage", "total_tokens", "complete"),
    [
        ({"total_tokens": 2000}, 2200, False),
        ({"prompt_tokens": 1800}, None, False),
        ({"completion_tokens": 200, "cost": 0.01}, None, False),
        ({"prompt_tokens": 1800, "completion_tokens": 200, "cost": 0.01}, 2200, True),
    ],
)
def test_retry_token_total_covers_every_billed_attempt(
    tmp_path: Path, monkeypatch, first_usage: dict[str, Any], total_tokens: int | None, complete: bool
) -> None:
    _script_openrouter(monkeypatch, _completion(_SMALL_USAGE), rate_limited_first_usage=first_usage)
    res = _run_stage(tmp_path)
    assert res["attempts"] == 2
    assert res["total_tokens"] == total_tokens
    assert res["accounting_complete"] is complete


def test_completion_without_usage_after_billed_retry_is_incomplete(tmp_path: Path, monkeypatch) -> None:
    billed = {"prompt_tokens": 1800, "completion_tokens": 200, "cost": 0.01}
    _script_openrouter(monkeypatch, _completion(None), rate_limited_first_usage=billed)
    res = _run_stage(tmp_path)
    assert res["attempts"] == 2
    assert res["accounting_complete"] is False
    assert res["total_tokens"] is None


def test_eval_partial_retry_tokens_cannot_pass_a_token_cap(tmp_path: Path, monkeypatch) -> None:
    _script_openrouter(monkeypatch, _completion(_SMALL_USAGE), rate_limited_first_usage={"total_tokens": 2000})
    run_path, leg, selection = _eval_first_leg(tmp_path)
    assert leg["accounting_complete"] is False
    assert leg["total_tokens"] == 2200
    with pytest.raises(ContractError, match="token accounting is incomplete"):
        verify_contract_runtime(_cap("total_tokens <= 500"), run_path=run_path, **selection)


@pytest.mark.parametrize(
    ("provider_cost", "cost_usd", "cost_millicents"),
    [
        (0.0100004, 0.01, 1001),
        (0.01, 0.01, 1000),
        (0.07, 0.07, 7000),
        (0.00000001, 0.0, 1),
        (0.0, 0.0, 0),
    ],
)
def test_provider_cost_is_rounded_up_to_whole_millicents(
    tmp_path: Path, monkeypatch, provider_cost: float, cost_usd: float, cost_millicents: int
) -> None:
    _script_openrouter(monkeypatch, _completion({**_SMALL_USAGE, "cost": provider_cost}))
    res = _run_stage(tmp_path)
    assert res["cost_usd"] == cost_usd
    assert res["cost_millicents"] == cost_millicents
    assert type(res["cost_millicents"]) is int


@pytest.mark.parametrize(("prompt_tokens", "cost_millicents"), [(8, 752), (1000, 1000), (1001, 1001)])
def test_estimated_cost_is_rounded_up_from_exact_token_prices(
    tmp_path: Path, monkeypatch, prompt_tokens: int, cost_millicents: int
) -> None:
    _script_openrouter(monkeypatch, _completion({"prompt_tokens": prompt_tokens, "completion_tokens": 500}))
    res = _run_stage(
        tmp_path, catalog_entry={"prompt_usd_per_token": 0.0000025, "completion_usd_per_token": 0.000015}
    )
    assert res["cost_source"] == "catalog_pricing"
    assert res["cost_millicents"] == cost_millicents


def test_retried_cost_rounds_up_each_billed_attempt(tmp_path: Path, monkeypatch) -> None:
    usage = {**_SMALL_USAGE, "cost": 0.0000004}
    _script_openrouter(monkeypatch, _completion(usage), rate_limited_first_usage=usage)
    res = _run_stage(tmp_path)
    assert res["cost_usd"] == 0.0
    assert res["cost_millicents"] == 2
    assert res["accounting_complete"] is True


def test_eval_cost_rounding_cannot_pass_an_exceeded_cost_cap(tmp_path: Path, monkeypatch) -> None:
    _script_openrouter(monkeypatch, _completion({"prompt_tokens": 500, "completion_tokens": 300, "cost": 0.0100004}))
    run_path, leg, selection = _eval_first_leg(tmp_path)
    assert (leg["cost_usd"], leg["cost_millicents"], leg["accounting_complete"]) == (0.01, 1001, True)

    cap = _cap("cost_millicents <= 1000")
    over = verify_contract_runtime(cap, run_path=run_path, **selection)
    assert over["status"] == "FAIL"
    assert over["runtime"]["facts"] == {"cost_millicents": 1001}
    assert verify_contract_runtime(_cap("cost_millicents <= 1001"), run_path=run_path, **selection)["status"] == "PASS"

    report = json.loads(run_path.read_text(encoding="utf-8"))
    del report["tasks"][0]["trials"][0]["legs"][0]["cost_millicents"]
    with pytest.raises(ContractError, match="unit boundary"):
        extract_run_facts(report, referenced=("cost_millicents",), **selection)
