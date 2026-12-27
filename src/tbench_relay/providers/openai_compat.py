"""OpenAI-compatible chat endpoints with opaque, server-local model IDs."""

import json
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..models import ModelSpec
from .openrouter import (
    RETRYABLE_HTTP_STATUSES,
    OpenRouterError,
    _parse_int,
    _parse_retry_after,
    apply_completion,
    stage_prompts,
)


def local_spec(model: str) -> ModelSpec:
    if not model.strip():
        raise ValueError("Expected an exact model ID.")
    return ModelSpec(
        model_id=model, display_name=model, lab_family="unknown", weight_class="unknown",
        license_tier="Unknown", capability_tier="specialist", input_usd_per_1m=0,
        output_usd_per_1m=0, pricing_known=False,
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        # Never forward credentials or workspace contents to a different endpoint.
        return None


def _request(url: str, key: str | None, payload: dict[str, Any] | None = None) -> tuple[dict[str, Any], int]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    if payload is not None:
        req.add_header("Content-Type", "application/json")
        req.data = json.dumps(payload).encode()
    opener = urllib.request.build_opener(_NoRedirect)
    for attempt in range(4):
        delay = None
        try:
            with opener.open(req, timeout=120) as response:
                body = json.load(response)
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object.")
            return body, attempt + 1
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code not in RETRYABLE_HTTP_STATUSES or attempt == 3:
                raise OpenRouterError(f"Chat API HTTP {exc.code}", error_code="PROVIDER_ERROR") from exc
            delay = _parse_retry_after(exc.headers)
        except OSError as exc:
            if attempt == 3:
                raise OpenRouterError("Chat API connection failed.", error_code="PROVIDER_ERROR") from exc
        except ValueError as exc:
            raise OpenRouterError("Invalid chat API JSON.", error_code="MALFORMED_RESPONSE") from exc
        time.sleep(min(30, delay if delay is not None else 2**attempt))
    raise AssertionError("Retry loop exhausted")


def preflight(base_url: str, models: Sequence[str], key: str | None) -> None:
    url = urlsplit(base_url)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None or url.query or url.fragment:
        raise ValueError("Expected an HTTP(S) API root without credentials, query or fragment.")
    body, _ = _request(base_url.rstrip("/") + "/models", key)
    rows = body.get("data")
    if not isinstance(rows, list):
        raise ValueError("Expected a model list in /models data.")
    available = [row.get("id") for row in rows if isinstance(row, dict)]
    for model in models:
        if model not in available:
            raise ValueError(f"Exact model ID {model!r} missing from /models.")


def run_stage(
    base_url: str, model: str, instruction: str, workspace: Path, protected: Sequence[str], key: str | None,
) -> dict[str, Any]:
    system, user = stage_prompts(workspace, instruction)
    data, attempts = _request(base_url.rstrip("/") + "/chat/completions", key, {
        "model": model,
        "temperature": 0.0,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    })
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    accounting = {
        "cost_usd": None, "cost_source": "untracked", "accounting_complete": False,
        **{k: _parse_int(usage.get(k)) for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
    }
    returned = data.get("model")
    if returned != model:
        raise OpenRouterError(
            f"Completion did not return the exact model ID {model!r}.",
            error_code="MODEL_MISMATCH", accounting=accounting,
            returned_model=returned if isinstance(returned, str) else None,
        )
    result = apply_completion(data, returned, accounting, attempts, workspace.resolve(), protected)
    if not result["written_files"]:
        raise OpenRouterError(
            "Expected at least one === FILE: path === block ending with === END FILE ===.",
            error_code="EDIT_PROTOCOL_ERROR",
            accounting=accounting,
            returned_model=returned,
        )
    return result
