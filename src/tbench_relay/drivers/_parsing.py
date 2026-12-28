"""Extract harness-reported identity and usage from result objects, JSONL and summaries."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TypedDict


@dataclass(frozen=True, slots=True)
class HarnessMetadata:
    returned_model: str | None
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    cost_usd: float | None


class _Usage(TypedDict, total=False):
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cost_usd: float


_TOKEN_FIELDS = {
    "input_tokens": ("input_tokens", "prompt_tokens", "inputTokens"),
    "output_tokens": ("output_tokens", "completion_tokens", "outputTokens"),
    "total_tokens": ("total_tokens", "totalTokens"),
}
_COST_FIELDS = ("cost_usd", "total_cost_usd", "costUsd", "accumulated_cost", "cost")
_CONFIG_EVENTS = ("system", "init", "session.start", "session.started", "thread.started", "configuration")
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_NUMBER = r"[0-9][0-9,]*(?:\.[0-9]+)?[kKmM]?"
_AIDER_COST_FIELDS = r"Cost:\s*\$([0-9]+(?:\.[0-9]+)?)\s+message(?:,\s*\$([0-9]+(?:\.[0-9]+)?)\s+session)?"
_AIDER_TOKENS = re.compile(
    rf"\s*Tokens:\s*({_NUMBER})\s+sent,\s*(?:{_NUMBER}\s+cache (?:write|hit),\s*)*"
    rf"({_NUMBER})\s+received\.?(?:\s+{_AIDER_COST_FIELDS}\.?)?\s*",
)
_AIDER_COST = re.compile(rf"\s*{_AIDER_COST_FIELDS}\.?\s*")


def _tokens(value: object) -> int | None:
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(_NUMBER, value):
        number = value.replace(",", "").lower()
        if number.endswith(("k", "m")):
            scale = 1_000 if number.endswith("k") else 1_000_000
            whole, _, fraction = number[:-1].partition(".")
            try:
                return int(whole) * scale + int((fraction + "000000")[:len(str(scale)) - 1])
            except ValueError:
                return None
        if number.isascii() and number.isdecimal():
            try:
                return int(number)
            except ValueError:
                return None
    return None


def _cost(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError):
        return None
    return result if math.isfinite(result) and result >= 0 else None


def _records(text: str) -> Iterator[dict]:
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        for line in text.splitlines():
            if not line.lstrip().startswith("{"):
                continue
            try:
                value = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(value, dict):
                yield value
    else:
        for row in value if isinstance(value, list) else [value]:
            if isinstance(row, dict):
                yield row


def _model_id(value: object) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= 256 and not any(ch.isspace() for ch in value):
        return value
    return None


def _read_usage(data: dict, *, include_cached_input: bool = False) -> _Usage:
    def count(field: str) -> int | None:
        for key in _TOKEN_FIELDS[field]:
            if (value := _tokens(data.get(key))) is not None:
                return value
        return None

    usage: _Usage = {}
    if (inputs := count("input_tokens")) is not None:
        cache_write = _tokens(data.get("cache_creation_input_tokens", 0)) if include_cached_input else 0
        cache_read = _tokens(data.get("cache_read_input_tokens", 0)) if include_cached_input else 0
        if cache_write is not None and cache_read is not None:
            usage["input_tokens"] = inputs + cache_write + cache_read
    if (outputs := count("output_tokens")) is not None:
        usage["output_tokens"] = outputs
    if (total := count("total_tokens")) is not None:
        usage["total_tokens"] = total
    for key in _COST_FIELDS:
        if (cost := _cost(data.get(key))) is not None:
            usage["cost_usd"] = cost
            break
    return usage


def _openhands_state_usage(row: dict) -> dict:
    if row.get("kind") != "ConversationStateUpdateEvent" or not isinstance(value := row.get("value"), dict):
        return {}
    if row.get("key") == "full_state":
        value = value.get("stats")
    elif row.get("key") != "stats":
        return {}
    metrics = value.get("usage_to_metrics") if isinstance(value, dict) else None
    if not isinstance(metrics, dict):
        return {}
    totals = {}
    for snapshot in metrics.values():
        if not isinstance(snapshot, dict):
            continue
        tokens = snapshot.get("accumulated_token_usage")
        counters = _read_usage({**snapshot, **tokens} if isinstance(tokens, dict) else snapshot)
        for field, amount in counters.items():
            totals[field] = totals.get(field, 0) + amount
    return totals


def _json_evidence(harness: str, text: str) -> tuple[set[str], _Usage]:
    models: set[str] = set()
    usage: _Usage = {}
    for row in _records(text):
        if row.get("type") in _CONFIG_EVENTS:
            continue
        containers = [row]
        containers.extend(
            nested for name in ("result", "metadata", "response", "message", "llm_metrics")
            if isinstance(nested := row.get(name), dict)
        )
        if harness == "openhands" and (state_usage := _openhands_state_usage(row)):
            containers.append(state_usage)
        for data in containers:
            for key in ("returned_model", "model", "model_id"):
                if model := _model_id(data.get(key)):
                    models.add(model)
            if isinstance(by_model := data.get("modelUsage"), dict):
                models.update(model for key in by_model if (model := _model_id(key)))
            accounting = data.get("usage")
            evidence = {**data, **accounting} if isinstance(accounting, dict) else data
            # A later record with usage replaces the previous counters. JSONL often
            # includes intermediate values followed by an aggregate result.
            record_usage = _read_usage(evidence)
            if any(field in record_usage for field in _TOKEN_FIELDS):
                for field in ("input_tokens", "output_tokens", "total_tokens"):
                    usage.pop(field, None)
            usage.update(record_usage)
    return models, usage


def _aider_usage(text: str) -> _Usage:
    usage: _Usage = {}
    for line in text.splitlines():
        if match := _AIDER_TOKENS.fullmatch(line):
            sent_text, received_text, message_cost, session_cost = match.groups()
            sent, received = _tokens(sent_text), _tokens(received_text)
            if sent is not None and received is not None:
                usage["input_tokens"] = usage.get("input_tokens", 0) + sent
                usage["output_tokens"] = usage.get("output_tokens", 0) + received
        elif match := _AIDER_COST.fullmatch(line):
            message_cost, session_cost = match.groups()
        else:
            continue
        if (amount := _cost(session_cost or message_cost)) is not None:
            usage["cost_usd"] = amount if session_cost else usage.get("cost_usd", 0.0) + amount
    return usage


def parse_output(harness: str, stdout: str, stderr: str) -> HarnessMetadata:
    clean_stdout, clean_stderr = _ANSI.sub("", stdout), _ANSI.sub("", stderr)
    models: set[str] = set()
    if harness == "aider":
        usage = _aider_usage(clean_stdout + "\n" + clean_stderr)
        cost = usage.get("cost_usd")
    else:
        stdout_models, stdout_usage = _json_evidence(harness, clean_stdout)
        stderr_models, stderr_usage = _json_evidence(harness, clean_stderr)
        models = stdout_models | stderr_models
        # Keep token counters from one stream so their scopes agree.
        usage = next((stats for stats in (stdout_usage, stderr_usage)
                      if any(field in stats for field in _TOKEN_FIELDS)), {})
        cost = stdout_usage.get("cost_usd", stderr_usage.get("cost_usd"))
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    total_tokens = usage.get("total_tokens")
    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens
    return HarnessMetadata(
        next(iter(models)) if len(models) == 1 else None,
        input_tokens, output_tokens, total_tokens, cost,
    )
