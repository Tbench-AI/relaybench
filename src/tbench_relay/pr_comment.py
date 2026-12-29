"""Sticky pull-request comment reporter for HANDOFF.md quality and `.relay` contract status."""

from __future__ import annotations

import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .contracts import check_contract_static, parse_contract_file
from .providers.openai_compat import _NoRedirect

PR_COMMENT_MARKER = "<!-- relaybench:handoff-report -->"
DEFAULT_GITHUB_API_URL = "https://api.github.com"
MAX_COMMENT_CHARS = 60_000
MAX_LISTED_ITEMS = 10
MAX_MESSAGE_CHARS = 240
MAX_COMMENT_PAGES = 50
COMMENTS_PER_PAGE = 100
REQUEST_TIMEOUT_SEC = 30
PERMISSION_STATUSES = frozenset({401, 403, 404})

_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_PULL_REF_RE = re.compile(r"refs/pull/([1-9][0-9]*)/(?:merge|head)")
_DOT_SEGMENTS = frozenset({".", ".."})


def _inline(value: Any, *, limit: int = MAX_MESSAGE_CHARS) -> str:
    text = re.sub(r"\s+", " ", str(value)).strip()
    text = text.replace("<", "&lt;").replace("|", "\\|").replace("@", "@​")
    if len(text) > limit:
        text = text[: limit - 3].rstrip() + "..."
    return text


def _code(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value)).strip().replace("`", "'")
    if len(text) > MAX_MESSAGE_CHARS:
        text = text[: MAX_MESSAGE_CHARS - 3] + "..."
    return f"`{text}`"


def _listed(items: Sequence[Any]) -> str:
    shown = ", ".join(_code(item) for item in items[:MAX_LISTED_ITEMS])
    extra = len(items) - MAX_LISTED_ITEMS
    return f"{shown} and {extra} more" if extra > 0 else shown


def handoff_gate_passed(audit: Mapping[str, Any], min_score: int) -> bool:
    return bool(audit.get("passed")) and int(audit.get("score", 0)) >= min_score


def check_contracts(paths: Sequence[str | Path], *, engine: str = "stdlib") -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for raw in paths:
        path = Path(raw)
        entry: dict[str, Any] = {"path": path.name, "passed": False, "failures": []}
        try:
            spec = parse_contract_file(path)
            res = check_contract_static(spec, engine=engine)
        except OSError:
            entry["error"] = "contract file could not be read"
        except Exception as exc:
            entry["error"] = str(exc).replace(str(path), path.name)
        else:
            entry.update(
                handoff=spec.name,
                sender=spec.sender,
                receiver=spec.receiver,
                engine=res.get("engine"),
                passed=bool(res.get("ok")),
                failures=list(res.get("failures") or []),
            )
        results.append(entry)
    return results


def _grounding_lines(audit: Mapping[str, Any], *, grounding_verified: bool) -> list[str]:
    referenced = list(audit.get("referenced_files") or [])
    missing = list(audit.get("missing_files") or [])
    verified = list(audit.get("verified_files") or [])
    lines = ["#### File-path grounding", ""]
    if not referenced:
        lines.append("- :warning: `RH004` No concrete file paths referenced in backticks.")
    elif missing:
        lines.append(
            f"- :x: `RH004` {len(missing)} of {len(referenced)} referenced path(s) missing under root: {_listed(missing)}"
        )
        lines.append(f"- :white_check_mark: {len(verified)} referenced path(s) found under root.")
    elif not grounding_verified:
        lines.append(f"- :information_source: {len(referenced)} path(s) referenced; not verified on disk (no root given).")
    else:
        lines.append(f"- :white_check_mark: All {len(verified)} referenced path(s) exist under root.")
    return lines


def _stale_range_lines(rh012: Sequence[Mapping[str, Any]]) -> list[str]:
    lines = ["#### Stale line ranges", ""]
    if not rh012:
        lines.append("- :white_check_mark: No `RH012` stale line-range references reported.")
        return lines
    lines.append(f"- :warning: `RH012` {len(rh012)} line reference(s) point past the end of the file:")
    for finding in rh012[:MAX_LISTED_ITEMS]:
        detail = finding.get("detail") or {}
        if {"path", "start_line", "end_line", "line_count"} <= set(detail):
            start, end = detail["start_line"], detail["end_line"]
            anchor = f"{detail['path']}:{start}" if start == end else f"{detail['path']}:{start}-{end}"
            lines.append(f"  - {_code(anchor)} (file has {int(detail['line_count'])} line(s))")
        else:
            lines.append(f"  - {_inline(finding.get('message', ''))}")
    if len(rh012) > MAX_LISTED_ITEMS:
        lines.append(f"  - ... and {len(rh012) - MAX_LISTED_ITEMS} more")
    return lines


def _contract_lines(contract_results: Sequence[Mapping[str, Any]] | None) -> list[str]:
    lines = ["#### Formal contract checks", ""]
    if not contract_results:
        lines.append("- No `.relay` contracts checked.")
        return lines
    passed = sum(1 for r in contract_results if r.get("passed"))
    lines.append(f"{passed}/{len(contract_results)} contract(s) passed.")
    lines.append("")
    lines.append("| Contract | Handoff | Status |")
    lines.append("| --- | --- | --- |")
    for res in contract_results:
        route = "-"
        if res.get("handoff"):
            route = f"{_inline(res['handoff'])} ({_inline(res.get('sender', '?'))} -> {_inline(res.get('receiver', '?'))})"
        status = ":white_check_mark: PASS" if res.get("passed") else (":x: ERROR" if res.get("error") else ":x: FAIL")
        lines.append(f"| {_code(res.get('path', '?'))} | {route} | {status} |")
    details: list[str] = []
    for res in contract_results:
        if res.get("error"):
            details.append(f"- {_code(res.get('path', '?'))}: {_inline(res['error'])}")
        failures = list(res.get("failures") or [])
        for failure in failures[:MAX_LISTED_ITEMS]:
            line = f"- {_code(res.get('path', '?'))} `{_inline(failure.get('code', 'RC'))}`: {_inline(failure.get('message', ''))}"
            witness = failure.get("counterexample")
            if isinstance(witness, Mapping) and witness:
                pairs = ", ".join(f"{k}={v}" for k, v in list(witness.items())[:MAX_LISTED_ITEMS])
                line += f" Counterexample: {_code(pairs)}"
            details.append(line)
        if len(failures) > MAX_LISTED_ITEMS:
            details.append(f"- {_code(res.get('path', '?'))}: ... and {len(failures) - MAX_LISTED_ITEMS} more failure(s)")
    if details:
        lines.append("")
        lines.extend(details)
    return lines


def render_pr_comment(
    audit: Mapping[str, Any],
    *,
    handoff_path: str = "HANDOFF.md",
    min_score: int = 0,
    contract_results: Sequence[Mapping[str, Any]] | None = None,
    grounding_verified: bool = True,
) -> str:
    score = int(audit.get("score", 0))
    gate_ok = handoff_gate_passed(audit, min_score)
    findings = list(audit.get("findings") or [])
    errors = [f for f in findings if f.get("severity") == "ERROR"]
    label = _code(Path(str(handoff_path)).name or "HANDOFF.md")

    if gate_ok:
        reason = "score meets the threshold and no blocking findings"
    elif score < min_score and errors:
        reason = f"score is below the threshold and {len(errors)} blocking finding(s)"
    elif score < min_score:
        reason = "score is below the threshold"
    else:
        reason = f"{len(errors)} blocking finding(s) despite the score meeting the threshold"

    lines = [
        PR_COMMENT_MARKER,
        f"### RelayBench handoff report: {':white_check_mark: PASS' if gate_ok else ':x: FAIL'}",
        "",
        "| File | Score | Minimum | Verdict |",
        "| --- | --- | --- | --- |",
        f"| {label} | **{score}/100** | {int(min_score)} | **{'PASS' if gate_ok else 'FAIL'}** |",
        "",
        f"{'Passed' if gate_ok else 'Failed'}: {reason}.",
        "",
    ]

    checks = list(audit.get("checks") or [])
    if checks:
        lines.append("#### Checks")
        lines.append("")
        for chk in checks[: MAX_LISTED_ITEMS * 2]:
            lines.append(f"- {':white_check_mark:' if chk.get('ok') else ':x:'} {_inline(chk.get('label', ''))}")
        lines.append("")

    rh012 = [f for f in findings if f.get("rule_id") == "RH012"]
    other = [f for f in findings if f.get("rule_id") not in {"RH004", "RH012"}]

    lines.extend(_grounding_lines(audit, grounding_verified=grounding_verified))
    lines.append("")
    lines.extend(_stale_range_lines(rh012))
    lines.append("")

    if other:
        lines.append("#### Other findings")
        lines.append("")
        for finding in other[:MAX_LISTED_ITEMS]:
            lines.append(
                f"- **{_inline(finding.get('severity', 'WARN'), limit=8)}** "
                f"`{_inline(finding.get('rule_id', 'RH'), limit=16)}`: {_inline(finding.get('message', ''))}"
            )
        if len(other) > MAX_LISTED_ITEMS:
            lines.append(f"- ... and {len(other) - MAX_LISTED_ITEMS} more")
        lines.append("")

    lines.extend(_contract_lines(contract_results))
    lines.append("")
    note = audit.get("note")
    if note:
        lines.append(f"> {_inline(note)}")

    body = "\n".join(lines).rstrip() + "\n"
    if len(body) > MAX_COMMENT_CHARS:
        body = body[: MAX_COMMENT_CHARS - 32].rstrip() + "\n\n_Report truncated._\n"
    return body


def _resolve_pr_number(env: Mapping[str, str]) -> int | None:
    event_path = env.get("GITHUB_EVENT_PATH") or ""
    if event_path:
        try:
            event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            event = None
        if isinstance(event, dict):
            pull = event.get("pull_request")
            issue = event.get("issue")
            candidates = [
                pull.get("number") if isinstance(pull, dict) else None,
                issue.get("number") if isinstance(issue, dict) and issue.get("pull_request") else None,
                event.get("number") if isinstance(pull, dict) or "issue" not in event else None,
            ]
            for number in candidates:
                if isinstance(number, int) and not isinstance(number, bool) and number > 0:
                    return number
    match = _PULL_REF_RE.fullmatch(env.get("GITHUB_REF") or "")
    return int(match.group(1)) if match else None


def _has_whitespace_or_control(value: str) -> bool:
    return any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in value)


def _valid_repo_slug(repo: str) -> bool:
    return bool(_REPO_RE.fullmatch(repo)) and _DOT_SEGMENTS.isdisjoint(repo.split("/"))


def _valid_comment_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _valid_api_url(api_url: str) -> bool:
    if _has_whitespace_or_control(api_url):
        return False
    try:
        parts = urlsplit(api_url)
        _ = parts.port
        return bool(
            parts.scheme == "https"
            and parts.hostname
            and parts.username is None
            and parts.password is None
            and not parts.query
            and not parts.fragment
        )
    except ValueError:
        return False


def _skipped(reason: str, detail: str, *, http_status: int | None = None) -> dict[str, Any]:
    sys.stderr.write(f"notice: PR comment skipped ({detail}).\n")
    result: dict[str, Any] = {"status": "skipped", "posted": False, "reason": reason, "detail": detail}
    if http_status is not None:
        result["http_status"] = http_status
    return result


def _api_call(opener: Any, method: str, url: str, token: str, payload: dict[str, Any] | None = None) -> Any:
    req = urllib.request.Request(
        url,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "relaybench-pr-comment",
        },
    )
    if payload is not None:
        req.add_header("Content-Type", "application/json")
        req.data = json.dumps(payload).encode("utf-8")
    with opener.open(req, timeout=REQUEST_TIMEOUT_SEC) as response:
        return json.loads(response.read().decode("utf-8"))


def post_or_update_pr_comment(
    body: str,
    *,
    token: str | None = None,
    repo: str | None = None,
    pr_number: int | None = None,
    api_url: str | None = None,
) -> dict[str, Any]:
    env = os.environ
    token = (token if token is not None else env.get("GITHUB_TOKEN", "")).strip()
    repo = (repo if repo is not None else env.get("GITHUB_REPOSITORY", "")).strip()
    api_url = (api_url if api_url is not None else env.get("GITHUB_API_URL", "") or DEFAULT_GITHUB_API_URL).strip()
    if pr_number is None:
        pr_number = _resolve_pr_number(env)

    if not token:
        return _skipped("missing_token", "GITHUB_TOKEN is not set")
    if _has_whitespace_or_control(token):
        return _skipped("invalid_token", "GITHUB_TOKEN contains whitespace or control characters")
    if not _valid_repo_slug(repo):
        return _skipped("no_pr_context", "GITHUB_REPOSITORY is not an owner/repo slug")
    if not isinstance(pr_number, int) or isinstance(pr_number, bool) or pr_number <= 0:
        return _skipped("no_pr_context", "no pull request number in the workflow event")
    if not _valid_api_url(api_url):
        return _skipped("invalid_api_url", "GitHub API URL must be a plain https:// URL")

    base = f"{api_url.rstrip('/')}/repos/{repo}/issues"
    comments_url = f"{base}/{pr_number}/comments"
    opener = urllib.request.build_opener(_NoRedirect)

    try:
        existing_id: int | None = None
        for page in range(1, MAX_COMMENT_PAGES + 1):
            batch = _api_call(opener, "GET", f"{comments_url}?per_page={COMMENTS_PER_PAGE}&page={page}", token)
            if not isinstance(batch, list):
                raise ValueError("unexpected comment list")
            for comment in batch:
                if (
                    isinstance(comment, dict)
                    and _valid_comment_id(comment.get("id"))
                    and PR_COMMENT_MARKER in str(comment.get("body") or "")
                ):
                    existing_id = comment["id"]
                    break
            if existing_id is not None or len(batch) < COMMENTS_PER_PAGE:
                break

        if existing_id is not None:
            saved = _api_call(opener, "PATCH", f"{base}/comments/{existing_id}", token, {"body": body})
            status = "updated"
        else:
            saved = _api_call(opener, "POST", comments_url, token, {"body": body})
            status = "created"
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if code in PERMISSION_STATUSES:
            return _skipped(
                "insufficient_permission",
                f"GitHub API returned HTTP {code}; the token needs `pull-requests: write`",
                http_status=code,
            )
        return _skipped("http_error", f"GitHub API returned HTTP {code}", http_status=code)
    except (OSError, http.client.HTTPException):
        return _skipped("network_error", "could not reach the GitHub API")
    except ValueError:
        return _skipped("malformed_response", "GitHub API returned an unexpected response")

    saved = saved if isinstance(saved, dict) else {}
    return {
        "status": status,
        "posted": True,
        "comment_id": saved.get("id", existing_id),
        "html_url": saved.get("html_url"),
        "pr_number": pr_number,
        "repo": repo,
    }
