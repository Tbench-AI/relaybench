"""Quota-safe checkpoint/resume, POSIX tar workspace snapshots, and per-stage model parsing."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import tarfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

CHECKPOINT_SCHEMA_VERSION = "relay.checkpoint/1"
EXIT_PAUSED_QUOTA = 42

# Structured quota/rate-limit phrases inspected ONLY on error codes/messages/stderr
# (never bare "429" so token counts like "output_tokens": 429 never trigger false pauses).
STRICT_QUOTA_PATTERNS: tuple[str, ...] = (
    "purchase more credits",
    "usage limit",
    "rate_limit_exceeded",
    "rate limit exceeded",
    "insufficient_quota",
    "quota exceeded",
    "quota_exhausted",
    "billing_hard_limit_reached",
    "http 429",
    "status 429",
    "status: 429",
    "429 too many requests",
    "too many requests",
    "out of credits",
    "credit balance",
)

_QUOTA_ERROR_CODES: frozenset[str] = frozenset(
    {
        "QUOTA_EXCEEDED",
        "QUOTA_EXHAUSTED",
        "RATE_LIMIT_EXCEEDED",
        "INSUFFICIENT_QUOTA",
        "HTTP_429",
        "PAUSED_QUOTA",
    }
)


def is_quota_error(
    error_code: str | None = None,
    error_message: str | None = None,
    stderr: str | None = None,
) -> bool:
    """Return True iff structured error metadata indicates provider quota or rate-limit exhaustion."""
    if error_code and str(error_code).strip().upper() in _QUOTA_ERROR_CODES:
        return True
    haystack = f"{error_message or ''}\n{stderr or ''}".lower()
    if not haystack.strip():
        return False
    return any(pat in haystack for pat in STRICT_QUOTA_PATTERNS)


def parse_stage_models(
    spec: str | None,
    base_chain: Sequence[str],
    num_stages: int,
) -> list[str]:
    """Overlay 1-indexed heterogeneous per-stage overrides (`1=modelA,2=modelB`) onto `base_chain`."""
    if num_stages < 1:
        raise ValueError("num_stages must be >= 1.")
    models = list(base_chain)
    if not models:
        raise ValueError("base_chain must contain at least one model ID.")
    if len(models) < num_stages:
        models.extend([models[-1]] * (num_stages - len(models)))
    models = models[:num_stages]
    if not spec or not spec.strip():
        return models

    for raw_item in spec.split(","):
        item = raw_item.strip()
        if not item:
            continue
        if "=" not in item:
            raise ValueError(
                f"Invalid --stage-models entry {item!r}: expected '<1-based-index>=<model-id>'."
            )
        lhs, rhs = item.split("=", 1)
        try:
            idx = int(lhs.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid stage index in --stage-models: {lhs!r}.") from exc
        if not (1 <= idx <= num_stages):
            raise ValueError(
                f"Stage index {idx} in --stage-models is out of range [1, {num_stages}]."
            )
        model_id = rhs.strip()
        if not model_id:
            raise ValueError(f"Empty model ID for stage {idx} in --stage-models.")
        models[idx - 1] = model_id
    return models


def save_workspace_tar(
    workspace: Path,
    tar_path: Path,
    *,
    exclude_dirs: Sequence[str] = (".git", "__pycache__", ".pytest_cache"),
) -> dict[str, Any]:
    """Atomically archive a workspace tree into a deterministic POSIX tar snapshot."""
    ws_root = workspace.resolve()
    if not ws_root.is_dir():
        raise FileNotFoundError(f"Workspace directory not found: {workspace}")

    excluded = set(exclude_dirs)
    tar_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = tar_path.with_suffix(tar_path.suffix + ".tmp")
    file_count = 0
    total_bytes = 0

    try:
        with tarfile.open(tmp_path, mode="w", format=tarfile.PAX_FORMAT) as tf:
            for dp, dirnames, filenames in os.walk(ws_root, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if d not in excluded)
                filenames.sort()
                dp_path = Path(dp)
                rel_dir = dp_path.relative_to(ws_root)
                if rel_dir != Path("."):
                    ti_d = tarfile.TarInfo(name=rel_dir.as_posix())
                    ti_d.type = tarfile.DIRTYPE
                    ti_d.mode = 0o755
                    ti_d.mtime = 0
                    tf.addfile(ti_d)
                for fn in filenames:
                    fp = dp_path / fn
                    rel = (rel_dir / fn).as_posix() if rel_dir != Path(".") else fn
                    if fp.is_symlink():
                        raise ValueError(f"Refusing to snapshot workspace symlink: {rel}")
                    data = fp.read_bytes()
                    ti = tarfile.TarInfo(name=rel)
                    ti.size = len(data)
                    ti.mode = 0o755 if os.access(fp, os.X_OK) and os.name != "nt" else 0o644
                    ti.mtime = 0
                    tf.addfile(ti, io.BytesIO(data))
                    file_count += 1
                    total_bytes += len(data)
        tmp_path.replace(tar_path)
    finally:
        tmp_path.unlink(missing_ok=True)

    tar_sha = hashlib.sha256(tar_path.read_bytes()).hexdigest()
    return {
        "tar_path": str(tar_path),
        "file_count": file_count,
        "total_bytes": total_bytes,
        "tar_sha256": tar_sha,
    }


def _safe_tar_member_path(ws_root: Path, member_name: str) -> Path:
    if not member_name or member_name.startswith("/") or "\\" in member_name:
        raise ValueError(f"Unsafe tar member path: {member_name!r}")
    norm = member_name
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm or norm.startswith("/"):
        raise ValueError(f"Unsafe tar member path: {member_name!r}")
    parts = PurePosixPath(norm).parts
    if not parts or any(p in ("..", ".", "") for p in parts):
        raise ValueError(f"Tar member attempts path traversal: {member_name!r}")
    dst = (ws_root / norm).resolve()
    try:
        dst.relative_to(ws_root)
    except ValueError as exc:
        raise ValueError(f"Tar member escapes workspace root: {member_name!r}") from exc
    return dst


def restore_workspace_tar(workspace: Path, tar_path: Path) -> int:
    """Purge a workspace (including dotfiles) and safely restore all files from a POSIX tar snapshot."""
    if not tar_path.is_file():
        raise FileNotFoundError(f"Checkpoint tar not found: {tar_path}")
    workspace.mkdir(parents=True, exist_ok=True)
    ws_root = workspace.resolve()

    # Full purge including dotfiles so stale hidden artifacts never leak across resumed stages.
    for child in list(ws_root.iterdir()):
        if child.is_symlink() or child.is_file():
            child.unlink()
        elif child.is_dir():
            shutil.rmtree(child)

    restored = 0
    with tarfile.open(tar_path, mode="r") as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk():
                raise ValueError(f"Refusing to restore link entry from checkpoint tar: {member.name!r}")
            if member.name in (".", "./"):
                continue
            dst = _safe_tar_member_path(ws_root, member.name)
            if member.isdir():
                dst.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                raise ValueError(f"Unsupported tar member type: {member.name!r}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                continue
            dst.write_bytes(src.read())
            restored += 1
    return restored


def save_checkpoint_atomic(ckpt_path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically persist a checkpoint JSON record."""
    ckpt_path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "schema": CHECKPOINT_SCHEMA_VERSION,
        **dict(payload),
        "updated_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }
    tmp = ckpt_path.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
        tmp.replace(ckpt_path)
    finally:
        tmp.unlink(missing_ok=True)


def load_checkpoint(ckpt_path: Path) -> dict[str, Any]:
    """Load and validate a RelayBench checkpoint JSON file."""
    if not ckpt_path.is_file():
        raise FileNotFoundError(f"Checkpoint file not found: {ckpt_path}")
    data = json.loads(ckpt_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != CHECKPOINT_SCHEMA_VERSION:
        raise ValueError(f"Invalid RelayBench checkpoint schema in {ckpt_path}")
    return data
