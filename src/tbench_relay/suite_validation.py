"""Strict suite manifest and filesystem safety validation for RelayBench.

Prevents path traversal, symlink and Windows reparse-point escapes, unbounded
directory trees, and malformed suite manifests before materialization or execution.
"""

from __future__ import annotations

import math
import os
import re
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

SUPPORTED_SCHEMA_VERSIONS: frozenset[str] = frozenset({"relay-0.1", "relay-0.2"})
SUPPORTED_TOPOLOGIES: frozenset[str] = frozenset({"sequential", "swarm_fanout", "swarm_worktree", "multi_repo"})
_STAGE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")

DEFAULT_MAX_FILES = 2_000
DEFAULT_MAX_DEPTH = 16
DEFAULT_MAX_FILE_BYTES = 5_000_000
DEFAULT_MAX_TOTAL_BYTES = 50_000_000
_CACHE_DIR_NAMES: frozenset[str] = frozenset({"__pycache__", ".pytest_cache"})


def validate_relative_path(raw: Any, *, field: str) -> str:
    """Ensure a manifest path or glob stays strictly relative inside its root."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"Manifest field `{field}` must be a non-empty relative path string.")
    if "\x00" in raw:
        raise ValueError(f"Manifest field `{field}` contains a null byte.")
    normalized = raw.strip().replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_PREFIX_RE.match(normalized):
        raise ValueError(f"Manifest field `{field}` must be relative, got {raw!r}.")
    parts = [p for p in normalized.split("/") if p]
    if not parts or any(p in {".", ".."} or p.endswith((".", " ")) for p in parts):
        raise ValueError(f"Manifest field `{field}` contains disallowed path segments: {raw!r}.")
    return "/".join(parts)


def validate_suite_manifest(meta: Mapping[str, Any]) -> None:
    """Validate parsed suite metadata before materialization or execution."""
    slug = str(meta.get("slug") or "").strip()
    if not slug or "/" in slug or "\\" in slug or slug in {".", ".."}:
        raise ValueError(f"Invalid suite slug: {slug!r}")

    schema_version = str(meta.get("schema_version") or "").strip()
    if schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError(
            f"Suite `{slug}` uses unsupported schema_version {schema_version!r} "
            f"(supported: {sorted(SUPPORTED_SCHEMA_VERSIONS)})."
        )

    validate_relative_path(meta.get("handoff_path", "HANDOFF.md"), field="relay.handoff_path")

    handoff_max = meta.get("handoff_max_bytes")
    if isinstance(handoff_max, bool) or not isinstance(handoff_max, int) or not (256 <= handoff_max <= 1_048_576):
        raise ValueError(
            f"Suite `{slug}` handoff_max_bytes must be an integer in [256, 1048576], got {handoff_max!r}."
        )

    ablation_drop = meta.get("min_stage_ablation_drop")
    if (
        isinstance(ablation_drop, bool)
        or not isinstance(ablation_drop, (int, float))
        or not math.isfinite(ablation_drop)
        or not (0.0 < float(ablation_drop) <= 1.0)
    ):
        raise ValueError(
            f"Suite `{slug}` min_stage_ablation_drop must be finite in (0, 1], got {ablation_drop!r}."
        )

    regrade_diff = meta.get("regrade_max_diff")
    if (
        isinstance(regrade_diff, bool)
        or not isinstance(regrade_diff, (int, float))
        or not math.isfinite(regrade_diff)
        or not (0.0 <= float(regrade_diff) <= 1.0)
    ):
        raise ValueError(
            f"Suite `{slug}` regrade_max_diff must be finite in [0, 1], got {regrade_diff!r}."
        )

    protected_globs = meta.get("protected_globs")
    if not isinstance(protected_globs, list):
        raise ValueError(f"Suite `{slug}` environment.protected_globs must be a list.")
    for idx, pat in enumerate(protected_globs):
        validate_relative_path(pat, field=f"environment.protected_globs[{idx}]")

    topology = str(meta.get("topology") or "sequential").strip()
    if topology not in SUPPORTED_TOPOLOGIES:
        raise ValueError(
            f"Suite `{slug}` uses unsupported relay.topology {topology!r} "
            f"(supported: {sorted(SUPPORTED_TOPOLOGIES)})."
        )

    repos = meta.get("repos")
    if repos is not None:
        if not isinstance(repos, list):
            raise ValueError(f"Suite `{slug}` environment.repos must be a list of repo tables.")
        seen_repo_names: set[str] = set()
        norm_repo_paths: list[str] = []
        for idx, repo in enumerate(repos):
            if not isinstance(repo, Mapping):
                raise ValueError(f"Suite `{slug}` environment.repos[{idx}] must be a table/dict.")
            rname = str(repo.get("name") or "").strip()
            if not rname or not _STAGE_ID_RE.match(rname):
                raise ValueError(f"Suite `{slug}` environment.repos[{idx}] has invalid name {rname!r}.")
            if rname in seen_repo_names:
                raise ValueError(f"Suite `{slug}` has duplicate repo name {rname!r}.")
            seen_repo_names.add(rname)
            rpath = validate_relative_path(repo.get("path") or rname, field=f"environment.repos[{rname}].path")
            for prev in norm_repo_paths:
                if rpath == prev or rpath.startswith(prev + "/") or prev.startswith(rpath + "/"):
                    raise ValueError(
                        f"Suite `{slug}` has overlapping multi-repo paths: {prev!r} and {rpath!r}."
                    )
            norm_repo_paths.append(rpath)
            r_globs = repo.get("protected_globs") or []
            if not isinstance(r_globs, list):
                raise ValueError(f"Suite `{slug}` environment.repos[{rname}].protected_globs must be a list.")
            for gidx, pat in enumerate(r_globs):
                validate_relative_path(pat, field=f"environment.repos[{rname}].protected_globs[{gidx}]")
    if topology == "multi_repo" and (not isinstance(repos, list) or len(repos) < 2):
        raise ValueError(
            f"Suite `{slug}` with topology='multi_repo' must declare at least 2 [[environment.repos]] entries."
        )

    agent_timeout_sec = meta.get("agent_timeout_sec")
    if agent_timeout_sec is not None and (
        isinstance(agent_timeout_sec, bool)
        or not isinstance(agent_timeout_sec, (int, float))
        or not math.isfinite(agent_timeout_sec)
        or not (1.0 <= float(agent_timeout_sec) <= 86400.0)
    ):
        raise ValueError(
            f"Suite `{slug}` agent.timeout_sec must be in [1, 86400], got {agent_timeout_sec!r}."
        )

    profiles = meta.get("profiles")
    if profiles is not None:
        if not isinstance(profiles, Mapping):
            raise ValueError(f"Suite `{slug}` relay.profiles must be a mapping of profile tables.")
        for pname, pcfg in profiles.items():
            if not isinstance(pcfg, Mapping):
                raise ValueError(f"Suite `{slug}` relay.profiles.{pname} must be a table/dict.")
            if pcfg.get("chain_timeout_sec") is not None:
                cval = pcfg["chain_timeout_sec"]
                if (
                    isinstance(cval, bool)
                    or not isinstance(cval, (int, float))
                    or not math.isfinite(cval)
                    or not (1.0 <= float(cval) <= 86400.0)
                ):
                    raise ValueError(
                        f"Suite `{slug}` profile `{pname}` chain_timeout_sec must be in [1, 86400], got {cval!r}."
                    )
            for tkey in ("stage_timeout_sec", "stage_timeout_min_sec", "stage_timeout_max_sec"):
                if pcfg.get(tkey) is not None:
                    tval = pcfg[tkey]
                    if (
                        isinstance(tval, bool)
                        or not isinstance(tval, (int, float))
                        or not math.isfinite(tval)
                        or not (1.0 <= float(tval) <= 57600.0)
                    ):
                        raise ValueError(
                            f"Suite `{slug}` profile `{pname}` {tkey} must be in [1, 57600], got {tval!r}."
                        )
            if (
                pcfg.get("stage_timeout_min_sec") is not None
                and pcfg.get("stage_timeout_max_sec") is not None
                and float(pcfg["stage_timeout_min_sec"]) > float(pcfg["stage_timeout_max_sec"])
            ):
                raise ValueError(
                    f"Suite `{slug}` profile `{pname}` stage_timeout_min_sec cannot exceed stage_timeout_max_sec."
                )
            if pcfg.get("handoff_grace_sec") is not None:
                gval = pcfg["handoff_grace_sec"]
                if (
                    isinstance(gval, bool)
                    or not isinstance(gval, (int, float))
                    or not math.isfinite(gval)
                    or not (0.0 <= float(gval) <= 1800.0)
                ):
                    raise ValueError(
                        f"Suite `{slug}` profile `{pname}` handoff_grace_sec must be in [0, 1800], got {gval!r}."
                    )
            if "allow_stage_recovery" in pcfg and pcfg["allow_stage_recovery"] is not None:
                if not isinstance(pcfg["allow_stage_recovery"], bool):
                    raise ValueError(
                        f"Suite `{slug}` profile `{pname}` allow_stage_recovery must be a boolean."
                    )

    stages = meta.get("stages")
    if not isinstance(stages, list) or not stages:
        raise ValueError(f"Suite `{slug}` must define at least one [[relay.stages]] entry.")

    seen_ids: set[str] = set()
    for idx, st in enumerate(stages):
        if not isinstance(st, Mapping):
            raise ValueError(f"Suite `{slug}` stage index {idx} must be a table/dict.")
        sid = str(st.get("id") or "").strip()
        if not sid or not _STAGE_ID_RE.match(sid):
            raise ValueError(f"Suite `{slug}` stage index {idx} has invalid id {sid!r}.")
        if sid in seen_ids:
            raise ValueError(f"Suite `{slug}` has duplicate stage id {sid!r}.")
        seen_ids.add(sid)

        for req_key in ("instruction", "solution", "verifier"):
            validate_relative_path(st.get(req_key), field=f"relay.stages[{sid}].{req_key}")
        if st.get("inject_dir") is not None:
            validate_relative_path(st.get("inject_dir"), field=f"relay.stages[{sid}].inject_dir")
        if "timeout_sec" in st and st["timeout_sec"] is not None:
            tval = st["timeout_sec"]
            if (
                isinstance(tval, bool)
                or not isinstance(tval, (int, float))
                or not math.isfinite(tval)
                or not (1.0 <= float(tval) <= 57600.0)
            ):
                raise ValueError(
                    f"Suite `{slug}` stage `{sid}` timeout_sec must be in [1, 57600], got {tval!r}."
                )


def _is_link(path: Path, st: os.stat_result) -> bool:
    """Return True for a symlink, a Windows directory junction, or any other reparse point."""
    if stat.S_ISLNK(st.st_mode):
        return True
    if getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return True
    isjunction = getattr(os.path, "isjunction", None)
    return bool(isjunction is not None and isjunction(path))


def validate_directory_tree(
    root: Path,
    *,
    label: str = "directory",
    ignore_cache: bool = False,
    ignore_git: bool = False,
    ignore_git_roots: Sequence[str] = (),
    max_files: int = DEFAULT_MAX_FILES,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> dict[str, int]:
    """Verify a directory tree contains only safe regular files/dirs within resource bounds.

    Symlinks, Windows directory junctions and other reparse points are rejected everywhere.
    `ignore_git` leaves the root-level `.git` entry out of the size, count and depth limits, but links
    and special files inside it are still rejected.
    """
    if not root.exists():
        raise ValueError(f"{label} does not exist: {root}")
    if _is_link(root, os.lstat(root)):
        raise ValueError(f"{label} root must not be a symlink or reparse point: {root}")
    if not root.is_dir():
        raise ValueError(f"{label} must be a directory: {root}")

    resolved_root = root.resolve()
    git_root_set = {
        validate_relative_path(r, field="ignore_git_roots")
        for r in ignore_git_roots
        if str(r).strip() and str(r).strip() != "."
    }
    file_count = 0
    total_bytes = 0
    deepest = 0

    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        dp = Path(dirpath)
        rel_dir = dp.relative_to(resolved_root)
        depth = 0 if str(rel_dir) == "." else len(rel_dir.parts)
        deepest = max(deepest, depth)
        if depth > max_depth:
            raise ValueError(f"{label} exceeds max directory depth {max_depth}: {rel_dir.as_posix()}")

        kept_dirs: list[str] = []
        for dname in dirnames:
            dpath = dp / dname
            st = os.lstat(dpath)
            if _is_link(dpath, st):
                rel = dpath.relative_to(resolved_root).as_posix()
                raise ValueError(f"{label} contains disallowed symlink or reparse-point directory: {rel}")
            if not stat.S_ISDIR(st.st_mode):
                rel = dpath.relative_to(resolved_root).as_posix()
                raise ValueError(f"{label} contains non-directory entry where directory expected: {rel}")
            rel_dir_posix = rel_dir.as_posix()
            is_allowed_git_dir = dname == ".git" and (
                (ignore_git and depth == 0) or (rel_dir_posix in git_root_set)
            )
            if (ignore_cache and dname in _CACHE_DIR_NAMES) or is_allowed_git_dir:
                # Still inspect immediate entries inside cache dirs to prevent hiding symlinks/FIFOs there
                for c_dp, c_dirs, c_files in os.walk(dpath, followlinks=False):
                    for cd in c_dirs:
                        cst = os.lstat(Path(c_dp) / cd)
                        if _is_link(Path(c_dp) / cd, cst) or not stat.S_ISDIR(cst.st_mode):
                            raise ValueError(f"{label} contains disallowed entry in {dname} dir: {cd}")
                    for cf in c_files:
                        cst = os.lstat(Path(c_dp) / cf)
                        if _is_link(Path(c_dp) / cf, cst) or not stat.S_ISREG(cst.st_mode):
                            raise ValueError(f"{label} contains disallowed file in {dname} dir: {cf}")
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in filenames:
            fpath = dp / fname
            st = os.lstat(fpath)
            rel = fpath.relative_to(resolved_root).as_posix()
            if _is_link(fpath, st):
                raise ValueError(f"{label} contains disallowed symlink or reparse-point file: {rel}")
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"{label} contains disallowed special/non-regular file: {rel}")
            if ignore_cache and fname.endswith(".pyc"):
                continue
            if fname == ".git" and ((ignore_git and depth == 0) or (rel_dir.as_posix() in git_root_set)):
                continue
            try:
                fpath.resolve().relative_to(resolved_root)
            except ValueError as exc:
                raise ValueError(f"{label} path escapes root boundary: {rel}") from exc

            file_depth = depth + 1
            deepest = max(deepest, file_depth)
            if file_depth > max_depth:
                raise ValueError(f"{label} exceeds max file depth {max_depth}: {rel}")

            file_count += 1
            if file_count > max_files:
                raise ValueError(f"{label} exceeds max file count ({max_files}).")

            fsize = int(st.st_size)
            if fsize > max_file_bytes:
                raise ValueError(f"{label} file exceeds max size ({max_file_bytes} bytes): {rel} ({fsize} bytes)")
            total_bytes += fsize
            if total_bytes > max_total_bytes:
                raise ValueError(f"{label} exceeds max total size ({max_total_bytes} bytes).")

    return {"files": file_count, "total_bytes": total_bytes, "max_depth": deepest}
