"""Production-hardened OpenRouter provider adapter using pure Python stdlib.

Provides:
- Live `/api/v1/models` catalog preflight before paid execution.
- Hard pre-call remaining-budget guard (system + user tokens, known pricing required when capped,
  `max_tokens` ceiling) + cumulative billed-spend accounting across retries and error envelopes.
- Bounded exponential backoff + `Retry-After` handling on transient HTTP 429/5xx.
- Strict JSON response, API/choice error-envelope, `finish_reason`, and exact integer token checks.
- Strict `=== FILE: ... ===` ... `=== END FILE ===` parsing (refuses truncated/nested blocks).
- Atomic stage-and-rename transactional writes with backup-rename rollback & protected-glob locks.
- Public leak sanitization (newline-safe + full PEM block redaction) on all error strings.
"""

from __future__ import annotations

import fnmatch
import json
import math
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from fractions import Fraction
from pathlib import Path, PurePosixPath
from typing import Any

from ..models import resolve_model

DEFAULT_OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
RETRYABLE_HTTP_STATUSES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})
VALID_FINISH_REASONS: frozenset[str] = frozenset({"stop", "tool_calls", "end_turn"})
MAX_FILES_PER_STAGE = 32
MAX_SINGLE_FILE_BYTES = 512_000
MAX_STAGE_TOTAL_BYTES = 2_000_000
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")

_PUBLIC_REDACT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "[REDACTED_PRIVATE_KEY]",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(?:.*?-----END [A-Z0-9 ]*PRIVATE KEY-----|.*$)", re.DOTALL),
    ),
    ("[REDACTED_GEN_ID]", re.compile(r"(?:(?<=\\n)|(?<=\\r)|(?<=\\t)|(?<![A-Za-z0-9_-]))gen-[A-Za-z0-9_-]{8,}\b")),
    (
        "[REDACTED_API_KEY]",
        re.compile(r"(?:(?<=\\n)|(?<=\\r)|(?<=\\t)|(?<![A-Za-z0-9_-]))sk-(?:proj-|or-v1-)?[A-Za-z0-9_-]{16,}\b"),
    ),
    (
        "[REDACTED_GH_TOKEN]",
        re.compile(r"(?:(?<=\\n)|(?<=\\r)|(?<=\\t)|(?<![A-Za-z0-9_-]))(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{16,}\b"),
    ),
    ("[REDACTED_AWS_KEY]", re.compile(r"(?:(?<=\\n)|(?<=\\r)|(?<=\\t)|(?<![A-Za-z0-9_-]))AKIA[0-9A-Z]{16}\b")),
    ("[REDACTED_USER_PATH]", re.compile(r"[A-Za-z]:\\+Users\\+[^\\\s\"']+")),
)


def sanitize_public_error(text: str, *, max_chars: int | None = 300) -> str:
    """Redact API keys, provider billing IDs, PEM private key blocks, tokens, and user paths."""
    cleaned = str(text or "")
    for repl, pat in _PUBLIC_REDACT_PATTERNS:
        cleaned = pat.sub(repl, cleaned)
    return cleaned[:max_chars]


def matches_protected_glob(rel_posix: str, pattern: str) -> bool:
    """Match normalized relative POSIX path against glob patterns including zero-depth `**/`."""
    rel = rel_posix.strip().replace("\\", "/")
    pat = pattern.strip().replace("\\", "/")
    if fnmatch.fnmatch(rel, pat) or PurePosixPath(rel).match(pat):
        return True
    if "/**/" in pat:
        collapsed = pat.replace("/**/", "/")
        if fnmatch.fnmatch(rel, collapsed) or PurePosixPath(rel).match(collapsed):
            return True
    return False


class OpenRouterError(RuntimeError):
    """Typed error raised on OpenRouter preflight, transport, protocol, or budget failures."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str,
        retryable: bool = False,
        accounting: dict[str, Any] | None = None,
        returned_model: str | None = None,
    ) -> None:
        super().__init__(sanitize_public_error(message))
        self.error_code = error_code
        self.retryable = retryable
        self.accounting = accounting
        self.returned_model = returned_model


def is_official_openrouter_url(url: str) -> bool:
    """Strictly verify the URL targets OpenRouter's official HTTPS API host."""
    try:
        parsed = urllib.parse.urlparse((url or "").strip())
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() == "openrouter.ai"
        and parsed.path.startswith("/api/")
    )


def derive_models_url(chat_completions_url: str) -> str:
    """Derive the OpenRouter `/api/v1/models` catalog endpoint from a chat completions URL."""
    parsed = urllib.parse.urlparse((chat_completions_url or DEFAULT_OPENROUTER_CHAT_URL).strip())
    path = parsed.path or "/api/v1/chat/completions"
    if path.endswith("/chat/completions"):
        models_path = path[: -len("/chat/completions")] + "/models"
    elif path.endswith("/models"):
        models_path = path
    else:
        models_path = "/api/v1/models"
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, models_path, "", "", ""))


def _parse_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f < 0.0:
        return None
    return f


def _parse_int(value: Any) -> int | None:
    """Parse exact non-negative integers only (rejects floats, negative numbers, and fractional strings)."""
    if isinstance(value, bool) or value is None or isinstance(value, float):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str):
        s = value.strip()
        if s.isdigit():
            return int(s)
    return None


def _parse_retry_after(headers: Any) -> float | None:
    if headers is None:
        return None
    raw = headers.get("Retry-After") if hasattr(headers, "get") else None
    if not raw:
        return None
    try:
        val = float(str(raw).strip())
    except ValueError:
        return None
    if not math.isfinite(val) or val < 0:
        return None
    return min(val, 30.0)


def fetch_openrouter_catalog(
    *,
    api_base_url: str = DEFAULT_OPENROUTER_CHAT_URL,
    api_key: str | None = None,
    timeout_sec: float = 30.0,
) -> dict[str, dict[str, Any]]:
    """Fetch the live OpenRouter model catalog keyed by model ID."""
    models_url = derive_models_url(api_base_url)
    headers = {
        "Accept": "application/json",
        "HTTP-Referer": "https://relay.tbench.in",
        "X-Title": "Tbench RelayBench OSS",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(models_url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise OpenRouterError(
            f"Failed to fetch OpenRouter model catalog from {models_url}: {exc}",
            error_code="CATALOG_UNAVAILABLE",
            retryable=True,
        ) from exc

    if not isinstance(raw, Mapping) or not isinstance(raw.get("data"), list):
        raise OpenRouterError(
            "OpenRouter catalog response did not contain a `data` list.",
            error_code="CATALOG_UNAVAILABLE",
            retryable=False,
        )

    catalog: dict[str, dict[str, Any]] = {}
    for item in raw["data"]:
        if not isinstance(item, Mapping):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid:
            continue
        pricing = item.get("pricing") if isinstance(item.get("pricing"), Mapping) else {}
        prompt_per_tok = _parse_float(pricing.get("prompt"))
        completion_per_tok = _parse_float(pricing.get("completion"))
        catalog[mid] = {
            "id": mid,
            "canonical_slug": str(item.get("canonical_slug") or mid),
            "context_length": _parse_int(item.get("context_length")),
            "prompt_usd_per_token": prompt_per_tok,
            "completion_usd_per_token": completion_per_tok,
        }
    return catalog


def preflight_openrouter_models(
    model_ids: Sequence[str],
    *,
    api_base_url: str = DEFAULT_OPENROUTER_CHAT_URL,
    api_key: str | None = None,
    timeout_sec: float = 30.0,
) -> dict[str, dict[str, Any]]:
    """Validate that every requested model ID is currently listed in OpenRouter's live catalog."""
    unique_ids = sorted({str(m).strip() for m in model_ids if str(m).strip()})
    if not unique_ids:
        raise OpenRouterError("No models supplied for OpenRouter preflight.", error_code="MODEL_UNAVAILABLE")

    catalog = fetch_openrouter_catalog(api_base_url=api_base_url, api_key=api_key, timeout_sec=timeout_sec)
    missing = [mid for mid in unique_ids if mid not in catalog]
    if missing:
        raise OpenRouterError(
            f"Requested model(s) unavailable in live OpenRouter catalog: {', '.join(missing)}. "
            "Refusing silent fallback or cross-version substitution.",
            error_code="MODEL_UNAVAILABLE",
        )
    return {mid: catalog[mid] for mid in unique_ids}


def parse_file_blocks_strict(response_text: str) -> list[tuple[str, str]]:
    """Parse `=== FILE: relative/path === ... === END FILE ===` blocks strictly."""
    if not isinstance(response_text, str):
        raise OpenRouterError("Model response content was not a string.", error_code="MALFORMED_RESPONSE")

    lines = response_text.splitlines()
    blocks: list[tuple[str, str]] = []
    seen_paths: set[str] = set()
    total_bytes = 0
    idx = 0

    while idx < len(lines):
        stripped = lines[idx].strip()
        if stripped.startswith("=== FILE:") and stripped.endswith("==="):
            rel_raw = stripped[len("=== FILE:") : -len("===")].strip()
            rel = rel_raw.replace("\\", "/")
            idx += 1
            buf: list[str] = []
            closed = False
            while idx < len(lines):
                cur_strip = lines[idx].strip()
                if cur_strip == "=== END FILE ===":
                    closed = True
                    break
                if cur_strip.startswith("=== FILE:") and cur_strip.endswith("==="):
                    raise OpenRouterError(
                        f"Nested or unclosed `=== FILE:` header inside block `{rel_raw}`.",
                        error_code="TRUNCATED_RESPONSE",
                    )
                buf.append(lines[idx])
                idx += 1

            if not closed:
                raise OpenRouterError(
                    f"Truncated file block for `{rel_raw}`: missing closing `=== END FILE ===` marker.",
                    error_code="TRUNCATED_RESPONSE",
                )
            if not rel or "\x00" in rel or rel.startswith("/") or _DRIVE_PREFIX_RE.match(rel):
                raise OpenRouterError(
                    f"Unsafe file path in model response: {rel_raw!r}.",
                    error_code="EDIT_PROTOCOL_ERROR",
                )
            parts = [p for p in rel.split("/") if p]
            if not parts or any(p in {".", ".."} or p.endswith((".", " ")) for p in parts):
                raise OpenRouterError(
                    f"Disallowed path segment rejected in model response: {rel_raw!r}.",
                    error_code="EDIT_PROTOCOL_ERROR",
                )
            clean_rel = "/".join(parts)
            if clean_rel in seen_paths:
                raise OpenRouterError(
                    f"Duplicate file block for `{clean_rel}` in a single stage response.",
                    error_code="EDIT_PROTOCOL_ERROR",
                )
            content = "\n".join(buf) + "\n"
            encoded_len = len(content.encode("utf-8"))
            if encoded_len > MAX_SINGLE_FILE_BYTES:
                raise OpenRouterError(
                    f"File `{clean_rel}` exceeds per-file limit ({MAX_SINGLE_FILE_BYTES} bytes).",
                    error_code="EDIT_PROTOCOL_ERROR",
                )
            total_bytes += encoded_len
            if total_bytes > MAX_STAGE_TOTAL_BYTES:
                raise OpenRouterError(
                    f"Stage response exceeds total write limit ({MAX_STAGE_TOTAL_BYTES} bytes).",
                    error_code="EDIT_PROTOCOL_ERROR",
                )
            if len(blocks) + 1 > MAX_FILES_PER_STAGE:
                raise OpenRouterError(
                    f"Stage response exceeds max file count ({MAX_FILES_PER_STAGE}).",
                    error_code="EDIT_PROTOCOL_ERROR",
                )
            seen_paths.add(clean_rel)
            blocks.append((clean_rel, content))
        idx += 1

    return blocks


def apply_file_blocks_transactional(
    blocks: Sequence[tuple[str, str]],
    workspace: Path,
    *,
    protected_globs: Sequence[str] = (),
) -> list[str]:
    """Validate all edits & prefix conflicts, stage all temp files, then atomically swap with rename-rollback."""
    ws_root = workspace.resolve()
    planned: list[tuple[str, Path, str]] = []
    planned_paths: set[str] = set()
    planned_parent_dirs: set[str] = set()

    for rel, content in blocks:
        if any(matches_protected_glob(rel, pat) for pat in protected_globs):
            raise OpenRouterError(
                f"Model attempted to overwrite protected workspace file: `{rel}`.",
                error_code="PROTECTED_FILE_VIOLATION",
            )
        parts = rel.split("/")
        for depth in range(1, len(parts)):
            planned_parent_dirs.add("/".join(parts[:depth]))
        planned_paths.add(rel)

    conflicts = planned_paths & planned_parent_dirs
    if conflicts:
        raise OpenRouterError(
            f"Conflicting file/directory paths in single response: {sorted(conflicts)}.",
            error_code="EDIT_PROTOCOL_ERROR",
        )

    for rel, content in blocks:
        parts = Path(rel).parts
        cur = ws_root
        for idx, part in enumerate(parts):
            cur = cur / part
            if cur.is_symlink():
                raise OpenRouterError(
                    f"Refusing to write through symlink path: `{rel}`.",
                    error_code="EDIT_PROTOCOL_ERROR",
                )
            is_leaf = idx == len(parts) - 1
            if not is_leaf and cur.exists() and not cur.is_dir():
                raise OpenRouterError(
                    f"Parent path `{cur.relative_to(ws_root).as_posix()}` is an existing file, cannot write `{rel}`.",
                    error_code="EDIT_PROTOCOL_ERROR",
                )
            if is_leaf and cur.exists() and cur.is_dir():
                raise OpenRouterError(
                    f"Model attempted to overwrite directory as file: `{rel}`.",
                    error_code="EDIT_PROTOCOL_ERROR",
                )
        resolved_target = (ws_root / rel).resolve()
        try:
            resolved_target.relative_to(ws_root)
        except ValueError as exc:
            raise OpenRouterError(
                f"Resolved write target escapes workspace: `{rel}`.",
                error_code="EDIT_PROTOCOL_ERROR",
            ) from exc
        planned.append((rel, resolved_target, content))

    # Phase 1: create missing dirs & write ALL staged temp files BEFORE touching any existing target!
    staged: list[tuple[str, Path, Path]] = []
    created_dirs: list[Path] = []
    pid = os.getpid()
    try:
        for seq, (rel, target, content) in enumerate(planned):
            missing_parents: list[Path] = []
            p = target.parent
            while p != ws_root and not p.exists():
                missing_parents.append(p)
                p = p.parent
            for mp in reversed(missing_parents):
                mp.mkdir(exist_ok=True)
                created_dirs.append(mp)
            tmp_path = target.with_name(f".{target.name}.relay_tmp_{pid}_{seq}")
            tmp_path.write_text(content, encoding="utf-8")
            staged.append((rel, target, tmp_path))
    except OSError as exc:
        for _, _, tmp_path in staged:
            tmp_path.unlink(missing_ok=True)
        for d in reversed(created_dirs):
            try:
                d.rmdir()
            except OSError:
                pass
        raise OpenRouterError(
            f"Staged file write failed cleanly without touching existing files: {exc}",
            error_code="EDIT_PROTOCOL_ERROR",
        ) from exc

    # Phase 2: atomic rename existing target -> .bak, then staged tmp -> target (rollback via metadata-only rename!)
    swapped: list[tuple[Path, Path | None]] = []
    written: list[str] = []
    try:
        for seq, (rel, target, tmp_path) in enumerate(staged):
            bak_path: Path | None = None
            if target.exists():
                bak_path = target.with_name(f".{target.name}.relay_bak_{pid}_{seq}")
                os.replace(target, bak_path)
            try:
                os.replace(tmp_path, target)
            except OSError:
                if bak_path is not None and bak_path.exists():
                    os.replace(bak_path, target)
                raise
            swapped.append((target, bak_path))
            written.append(rel)
    except OSError as exc:
        for target, bak_path in reversed(swapped):
            if bak_path is not None and bak_path.exists():
                os.replace(bak_path, target)
            else:
                target.unlink(missing_ok=True)
        for _, _, tmp_path in staged:
            tmp_path.unlink(missing_ok=True)
        for d in reversed(created_dirs):
            try:
                d.rmdir()
            except OSError:
                pass
        raise OpenRouterError(
            f"Transactional file swap failed and was rolled back atomically: {exc}",
            error_code="EDIT_PROTOCOL_ERROR",
        ) from exc

    # Clean up backup files after all swaps succeeded
    for _, bak_path in swapped:
        if bak_path is not None:
            bak_path.unlink(missing_ok=True)
    return written


_MILLICENTS_PER_USD = 100_000


def _exact(value: float) -> Fraction:
    return Fraction(str(value))


def _ceil_millicents(cost_usd: Fraction | float) -> int:
    exact = cost_usd if isinstance(cost_usd, Fraction) else _exact(cost_usd)
    return math.ceil(exact * _MILLICENTS_PER_USD)


def _compute_stage_cost(
    *,
    model_id: str,
    usage: Mapping[str, Any],
    catalog_entry: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    prompt_tokens = _parse_int(usage.get("prompt_tokens"))
    completion_tokens = _parse_int(usage.get("completion_tokens"))
    total_tokens = _parse_int(usage.get("total_tokens"))
    if total_tokens is None and prompt_tokens is not None and completion_tokens is not None:
        total_tokens = prompt_tokens + completion_tokens

    tokens_complete = prompt_tokens is not None and completion_tokens is not None
    prompt_details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), Mapping) else {}
    completion_details = (
        usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), Mapping) else {}
    )
    cached_tokens = _parse_int(prompt_details.get("cached_tokens"))
    reasoning_tokens = _parse_int(completion_details.get("reasoning_tokens"))

    provider_cost = _parse_float(usage.get("cost"))
    if provider_cost is not None:
        return {
            "cost_usd": round(provider_cost, 6),
            "cost_millicents": _ceil_millicents(provider_cost),
            "cost_source": "provider_reported",
            "accounting_complete": tokens_complete,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "cached_tokens": cached_tokens,
            "reasoning_tokens": reasoning_tokens,
        }

    if catalog_entry is not None:
        p_tok = _parse_float(catalog_entry.get("prompt_usd_per_token"))
        c_tok = _parse_float(catalog_entry.get("completion_usd_per_token"))
        if p_tok is not None and c_tok is not None and tokens_complete:
            assert prompt_tokens is not None and completion_tokens is not None
            est = (prompt_tokens * p_tok) + (completion_tokens * c_tok)
            exact_est = prompt_tokens * _exact(p_tok) + completion_tokens * _exact(c_tok)
            return {
                "cost_usd": round(est, 6),
                "cost_millicents": _ceil_millicents(exact_est),
                "cost_source": "catalog_pricing",
                "accounting_complete": True,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
                "cached_tokens": cached_tokens,
                "reasoning_tokens": reasoning_tokens,
            }

    spec = resolve_model(model_id, allow_unregistered_provider_slug=True)
    if spec.pricing_known and tokens_complete:
        assert prompt_tokens is not None and completion_tokens is not None
        est = (
            (prompt_tokens / 1_000_000.0) * spec.input_usd_per_1m
            + (completion_tokens / 1_000_000.0) * spec.output_usd_per_1m
        )
        exact_est = (
            prompt_tokens * _exact(spec.input_usd_per_1m) + completion_tokens * _exact(spec.output_usd_per_1m)
        ) / 1_000_000
        return {
            "cost_usd": round(est, 6),
            "cost_millicents": _ceil_millicents(exact_est),
            "cost_source": "registry_estimate",
            "accounting_complete": True,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "cached_tokens": cached_tokens,
            "reasoning_tokens": reasoning_tokens,
        }

    return {
        "cost_usd": None,
        "cost_millicents": None,
        "cost_source": "unknown",
        "accounting_complete": False,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cached_tokens": cached_tokens,
        "reasoning_tokens": reasoning_tokens,
    }


def _merge_accounting(acc_list: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Sum billed costs & token counts across retries so error-attempt spend is never discarded."""
    if not acc_list:
        return {
            "cost_usd": None,
            "cost_millicents": None,
            "cost_source": "unknown",
            "accounting_complete": False,
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "cached_tokens": None,
            "reasoning_tokens": None,
        }
    if len(acc_list) == 1:
        return dict(acc_list[0])
    total_cost = sum(float(a["cost_usd"]) for a in acc_list if a.get("cost_usd") is not None)
    any_cost = any(a.get("cost_usd") is not None for a in acc_list)
    all_complete = all(bool(a.get("accounting_complete")) for a in acc_list)
    p_toks = [a["prompt_tokens"] for a in acc_list if a.get("prompt_tokens") is not None]
    c_toks = [a["completion_tokens"] for a in acc_list if a.get("completion_tokens") is not None]
    attempt_millicents = [a["cost_millicents"] for a in acc_list if a.get("cost_millicents") is not None]
    attempt_totals = [a.get("total_tokens") for a in acc_list]
    return {
        "cost_usd": round(total_cost, 6) if any_cost else None,
        "cost_millicents": sum(attempt_millicents) if attempt_millicents else None,
        "cost_source": acc_list[-1].get("cost_source", "unknown"),
        "accounting_complete": all_complete,
        "prompt_tokens": sum(p_toks) if p_toks else None,
        "completion_tokens": sum(c_toks) if c_toks else None,
        "total_tokens": sum(attempt_totals) if None not in attempt_totals else None,
        "cached_tokens": None,
        "reasoning_tokens": None,
    }


def _resolve_token_prices(model_id: str, catalog_entry: Mapping[str, Any] | None) -> tuple[float | None, float | None]:
    if catalog_entry is not None:
        p = _parse_float(catalog_entry.get("prompt_usd_per_token"))
        c = _parse_float(catalog_entry.get("completion_usd_per_token"))
        if p is not None and c is not None:
            return p, c
    spec = resolve_model(model_id, allow_unregistered_provider_slug=True)
    if spec.pricing_known:
        return spec.input_usd_per_1m / 1_000_000.0, spec.output_usd_per_1m / 1_000_000.0
    return None, None


def stage_prompts(workspace: Path, instruction_text: str) -> tuple[str, str]:
    files_ctx: list[str] = []
    ws_root = workspace.resolve()
    for fp in sorted(ws_root.rglob("*")):
        if fp.is_symlink() or ".git" in fp.relative_to(ws_root).parts:
            continue
        if fp.is_file() and fp.stat().st_size <= 64_000 and "__pycache__" not in fp.parts:
            rel = fp.relative_to(ws_root).as_posix()
            files_ctx.append(f"--- {rel} ---\n{fp.read_text(encoding='utf-8', errors='replace')}")

    system_prompt = (
        "You are a senior software engineer completing one clean-context RelayBench shift. "
        "Do not modify protected specification files."
    )
    user_prompt = (
        f"{instruction_text}\n\n"
        "Current workspace files:\n"
        + "\n\n".join(files_ctx)
        + "\n\nEmit every created or updated file (including `HANDOFF.md`) wrapped in:\n"
        "=== FILE: relative/path.py ===\n<file contents>\n=== END FILE ===\n"
    )
    return system_prompt, user_prompt


def run_openrouter_stage(
    *,
    model_id: str,
    instruction_text: str,
    workspace: Path,
    api_key: str,
    base_url: str = DEFAULT_OPENROUTER_CHAT_URL,
    timeout_sec: float = 120.0,
    protected_globs: Sequence[str] = (),
    catalog_entry: Mapping[str, Any] | None = None,
    remaining_budget_usd: float | None = None,
    max_retries: int = 3,
    backoff_base_sec: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Execute one clean-context stage against OpenRouter with budget guard, retries, and transactional writes."""
    ws_root = workspace.resolve()
    system_prompt, user_prompt = stage_prompts(ws_root, instruction_text)
    payload_obj: dict[str, Any] = {
        "model": model_id,
        "temperature": 0.0,
        "usage": {"include": True},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }

    p_price, c_price = _resolve_token_prices(model_id, catalog_entry)
    est_prompt_tokens = max(64, (len(system_prompt) + len(user_prompt)) // 2)
    min_completion_tokens = 128

    def _apply_budget_guard(budget_left: float | None, billed_so_far: list[dict[str, Any]]) -> None:
        if budget_left is None:
            return
        if budget_left <= 0.0:
            raise OpenRouterError(
                f"Remaining budget (${budget_left:.6f}) exhausted before request.",
                error_code="BUDGET_EXCEEDED",
                accounting=_merge_accounting(billed_so_far) if billed_so_far else None,
            )
        if p_price is None or c_price is None:
            raise OpenRouterError(
                f"Cannot enforce hard spending cap on `{model_id}` without known prompt/completion pricing.",
                error_code="BUDGET_EXCEEDED",
                accounting=_merge_accounting(billed_so_far) if billed_so_far else None,
            )
        est_prompt_cost = est_prompt_tokens * p_price
        min_total_cost = est_prompt_cost + (min_completion_tokens * c_price)
        if min_total_cost > budget_left:
            raise OpenRouterError(
                f"Estimated minimum stage cost (${min_total_cost:.6f}) exceeds remaining budget "
                f"(${budget_left:.6f}). Refusing to send paid API call.",
                error_code="BUDGET_EXCEEDED",
                accounting=_merge_accounting(billed_so_far) if billed_so_far else None,
            )
        if c_price > 0.0:
            affordable_completion = int((budget_left - est_prompt_cost) / c_price)
            payload_obj["max_tokens"] = max(min_completion_tokens, min(16_384, affordable_completion))

    billed_attempts: list[dict[str, Any]] = []
    spent_this_stage = 0.0
    data: dict[str, Any] | None = None
    attempts = 0

    for attempt in range(max_retries + 1):
        attempts = attempt + 1
        cur_budget = (
            max(0.0, remaining_budget_usd - spent_this_stage) if remaining_budget_usd is not None else None
        )
        _apply_budget_guard(cur_budget, billed_attempts)
        payload_bytes = json.dumps(payload_obj).encode("utf-8")

        req = urllib.request.Request(
            base_url,
            data=payload_bytes,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://relay.tbench.in",
                "X-Title": "Tbench RelayBench OSS",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                raw_text = resp.read().decode("utf-8")
            parsed = json.loads(raw_text)
            if not isinstance(parsed, dict):
                raise OpenRouterError(
                    "OpenRouter returned non-object JSON payload.",
                    error_code="MALFORMED_RESPONSE",
                    accounting=_merge_accounting(billed_attempts) if billed_attempts else None,
                )
            has_usage = isinstance(parsed.get("usage"), Mapping)
            if has_usage:
                att_acc = _compute_stage_cost(model_id=model_id, usage=parsed["usage"], catalog_entry=catalog_entry)
                billed_attempts.append(att_acc)
                if att_acc.get("cost_usd") is not None:
                    spent_this_stage += float(att_acc["cost_usd"])
            if parsed.get("error"):
                err_obj = parsed["error"]
                err_msg = err_obj.get("message") if isinstance(err_obj, Mapping) else str(err_obj)
                err_code_num = err_obj.get("code") if isinstance(err_obj, Mapping) else None
                is_retryable = isinstance(err_code_num, int) and err_code_num in RETRYABLE_HTTP_STATUSES
                if is_retryable and attempt < max_retries:
                    delay = min(30.0, backoff_base_sec * (2**attempt) + random.uniform(0.0, 0.25))
                    sleep_fn(delay)
                    continue
                raise OpenRouterError(
                    f"OpenRouter returned API error payload: {sanitize_public_error(str(err_msg))}",
                    error_code="RATE_LIMITED" if err_code_num == 429 else "PROVIDER_ERROR",
                    retryable=is_retryable,
                    accounting=_merge_accounting(billed_attempts) if billed_attempts else None,
                    returned_model=str(parsed.get("model") or "").strip() or None,
                )
            if not has_usage:
                billed_attempts.append(_compute_stage_cost(model_id=model_id, usage={}, catalog_entry=catalog_entry))
            data = parsed
            break
        except urllib.error.HTTPError as exc:
            status_code = int(getattr(exc, "code", 0) or 0)
            raw_body = ""
            try:
                raw_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            # Capture any billed usage present in HTTP error JSON bodies!
            try:
                err_json = json.loads(raw_body) if raw_body.strip().startswith("{") else None
                if isinstance(err_json, Mapping) and isinstance(err_json.get("usage"), Mapping):
                    att_acc = _compute_stage_cost(
                        model_id=model_id, usage=err_json["usage"], catalog_entry=catalog_entry
                    )
                    billed_attempts.append(att_acc)
                    if att_acc.get("cost_usd") is not None:
                        spent_this_stage += float(att_acc["cost_usd"])
            except Exception:
                pass
            body_snippet = sanitize_public_error(raw_body)
            if status_code in RETRYABLE_HTTP_STATUSES and attempt < max_retries:
                retry_after = _parse_retry_after(getattr(exc, "headers", None))
                delay = retry_after if retry_after is not None else min(
                    30.0, backoff_base_sec * (2**attempt) + random.uniform(0.0, 0.25)
                )
                sleep_fn(delay)
                continue
            code = "AUTH_ERROR" if status_code in {401, 403} else ("RATE_LIMITED" if status_code == 429 else "PROVIDER_ERROR")
            raise OpenRouterError(
                f"OpenRouter HTTP {status_code}: {body_snippet or sanitize_public_error(str(exc.reason))}",
                error_code=code,
                retryable=status_code in RETRYABLE_HTTP_STATUSES,
                accounting=_merge_accounting(billed_attempts) if billed_attempts else None,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt < max_retries:
                delay = min(30.0, backoff_base_sec * (2**attempt) + random.uniform(0.0, 0.25))
                sleep_fn(delay)
                continue
            raise OpenRouterError(
                f"OpenRouter network/timeout error after {attempts} attempt(s): {sanitize_public_error(str(exc))}",
                error_code="PROVIDER_ERROR",
                retryable=True,
                accounting=_merge_accounting(billed_attempts) if billed_attempts else None,
            ) from exc
        except json.JSONDecodeError as exc:
            raise OpenRouterError(
                f"OpenRouter returned invalid JSON: {exc}",
                error_code="MALFORMED_RESPONSE",
                accounting=_merge_accounting(billed_attempts) if billed_attempts else None,
            ) from exc

    assert data is not None
    returned_model = str(data.get("model") or "").strip() or None
    accounting = _merge_accounting(billed_attempts)

    return apply_completion(data, returned_model, accounting, attempts, ws_root, protected_globs)


def apply_completion(
    data: Mapping[str, Any],
    returned_model: str | None,
    accounting: dict[str, Any],
    attempts: int,
    ws_root: Path,
    protected_globs: Sequence[str],
) -> dict[str, Any]:
    """Validate a chat completion before applying its file blocks atomically."""
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        raise OpenRouterError(
            "Chat API response contained no valid choices.",
            error_code="MALFORMED_RESPONSE",
            accounting=accounting,
            returned_model=returned_model,
        )

    choice0 = choices[0]
    if choice0.get("error"):
        raise OpenRouterError(
            f"Chat API choice[0] returned error: {sanitize_public_error(str(choice0['error']))}",
            error_code="PROVIDER_ERROR",
            accounting=accounting,
            returned_model=returned_model,
        )

    finish_reason = str(choice0.get("finish_reason") or "").strip().lower() or None
    if finish_reason not in VALID_FINISH_REASONS:
        raise OpenRouterError(
            f"Chat API completion ended with invalid/missing finish_reason={finish_reason!r}.",
            error_code="TRUNCATED_RESPONSE" if finish_reason == "length" else "MALFORMED_RESPONSE",
            accounting=accounting,
            returned_model=returned_model,
        )

    message = choice0.get("message")
    if not isinstance(message, Mapping) or not isinstance(message.get("content"), str) or not message["content"].strip():
        raise OpenRouterError(
            "Chat API choice[0].message.content missing or empty.",
            error_code="MALFORMED_RESPONSE",
            accounting=accounting,
            returned_model=returned_model,
        )

    content = message["content"]
    try:
        blocks = parse_file_blocks_strict(content)
        written_files = apply_file_blocks_transactional(blocks, ws_root, protected_globs=protected_globs)
    except OpenRouterError as exc:
        raise OpenRouterError(
            str(exc),
            error_code=exc.error_code,
            retryable=exc.retryable,
            accounting=accounting,
            returned_model=returned_model,
        ) from exc

    return {
        "returned_model": returned_model,
        "finish_reason": finish_reason,
        "attempts": attempts,
        "written_files": written_files,
        "preview": sanitize_public_error(content[:200]),
        **accounting,
    }
