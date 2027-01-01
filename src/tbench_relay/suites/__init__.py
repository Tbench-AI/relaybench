"""Dynamic RelayBench suite discovery from wheel resources or external directories."""

from __future__ import annotations

import os
import shutil
import stat
import tomllib
from collections.abc import Sequence
from importlib import resources
from pathlib import Path
from typing import Any

from ..suite_validation import validate_directory_tree, validate_relative_path, validate_suite_manifest


def _parse_manifest(slug: str, toml_text: str, source_kind: str, fs_path: Path | None = None) -> dict[str, Any]:
    raw = tomllib.loads(toml_text)
    task = raw.get("task") or {}
    relay = raw.get("relay") or {}
    agent = raw.get("agent") or {}
    env = raw.get("environment") or {}
    verifier = raw.get("verifier") or {}
    stages = list(relay.get("stages") or [])
    raw_profiles = relay.get("profiles") or {}
    profiles = (
        {str(k): dict(v) if isinstance(v, dict) else v for k, v in raw_profiles.items()}
        if isinstance(raw_profiles, dict)
        else raw_profiles
    )
    raw_agent_timeout = agent.get("timeout_sec")
    agent_timeout_sec = (
        float(raw_agent_timeout)
        if raw_agent_timeout is not None and not isinstance(raw_agent_timeout, bool) and isinstance(raw_agent_timeout, (int, float))
        else raw_agent_timeout
    )
    raw_repos = list(env.get("repos") or [])
    repos: list[dict[str, Any]] = []
    repo_protected_globs: dict[str, list[str]] = {}
    protected_globs: list[str] = [
        validate_relative_path(pat, field=f"environment.protected_globs[{idx}]")
        for idx, pat in enumerate(list(env.get("protected_globs") or []))
    ]
    for idx, r in enumerate(raw_repos):
        if not isinstance(r, dict):
            repos.append(r)
            continue
        rname = str(r.get("name") or "").strip()
        rpath = validate_relative_path(r.get("path") or rname, field=f"environment.repos[{idx}].path")
        rglobs = [
            validate_relative_path(pat, field=f"environment.repos[{rname or idx}].protected_globs[{gidx}]")
            for gidx, pat in enumerate(list(r.get("protected_globs") or []))
        ]
        repos.append({"name": rname, "path": rpath, "protected_globs": rglobs})
        repo_protected_globs[rname] = rglobs
        for g in rglobs:
            full_pat = f"{rpath}/{g}"
            if full_pat not in protected_globs:
                protected_globs.append(full_pat)

    meta = {
        "slug": slug,
        "name": str(task.get("name") or f"tbench-relay/{slug}"),
        "domain": str(task.get("domain") or "General"),
        "ecosystem_focus": str(task.get("ecosystem_focus") or "Cross-Lab"),
        "description": str(task.get("description") or ""),
        "visibility": "public_reference" if source_kind == "packaged" else "local",
        "source_kind": source_kind,
        "fs_path": str(fs_path) if fs_path is not None else None,
        "schema_version": str(raw.get("schema_version") or "relay-0.1"),
        "topology": str(relay.get("topology") or "sequential"),
        "handoff_path": str(relay.get("handoff_path") or "HANDOFF.md"),
        "handoff_max_bytes": int(relay.get("handoff_max_bytes") if relay.get("handoff_max_bytes") is not None else 16_384),
        "min_stage_ablation_drop": float(
            relay.get("min_stage_ablation_drop") if relay.get("min_stage_ablation_drop") is not None else 0.25
        ),
        "regrade_max_diff": float(
            relay.get("regrade_max_diff") if relay.get("regrade_max_diff") is not None else 0.0
        ),
        "default_chain": list(relay.get("default_chain") or []),
        "agent_timeout_sec": agent_timeout_sec,
        "profiles": profiles,
        "protected_globs": protected_globs,
        "repos": repos,
        "repo_protected_globs": repo_protected_globs,
        "network_mode": str(verifier.get("network_mode") or env.get("network_mode") or "no-network"),
        "stages": stages,
        "stage_count": len(stages),
    }
    validate_suite_manifest(meta)
    return meta


def discover_suites(extra_dir: Path | None = None) -> list[dict[str, Any]]:
    """Discover all packaged public_reference suites (and optional local suites directory)."""
    suites: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()

    if extra_dir is not None:
        base = extra_dir.resolve()
        if (base / "task.toml").is_file():
            meta = _parse_manifest(base.name, (base / "task.toml").read_text(encoding="utf-8"), "local", base)
            suites.append(meta)
            seen_slugs.add(meta["slug"])
        elif base.is_dir():
            for child in sorted(base.iterdir(), key=lambda p: p.name):
                if child.is_symlink():
                    raise ValueError(f"Disallowed symlink suite directory under {base}: {child.name}")
                tf = child / "task.toml"
                if child.is_dir() and tf.is_file():
                    meta = _parse_manifest(child.name, tf.read_text(encoding="utf-8"), "local", child)
                    suites.append(meta)
                    seen_slugs.add(meta["slug"])

    pkg_root = resources.files("tbench_relay").joinpath("suites")
    for entry in sorted(pkg_root.iterdir(), key=lambda p: p.name):
        tf = entry.joinpath("task.toml")
        if entry.is_dir() and tf.is_file() and entry.name not in seen_slugs:
            meta = _parse_manifest(entry.name, tf.read_text(encoding="utf-8"), "packaged", None)
            suites.append(meta)
            seen_slugs.add(meta["slug"])

    suites.sort(key=lambda s: s["slug"])
    return suites


def select_suites(
    suite_selectors: Sequence[str] = (),
    *,
    extra_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Select suites by slug or path. Raises ValueError on empty match (never silently succeeds)."""
    available = discover_suites(extra_dir=extra_dir)
    if not suite_selectors:
        if not available:
            raise ValueError("No RelayBench suites discovered.")
        return available

    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sel in suite_selectors:
        cand_path = Path(sel)
        if cand_path.is_symlink():
            raise ValueError(f"Refusing symlink suite path: {sel!r}")
        if cand_path.is_dir() and (cand_path / "task.toml").is_file():
            meta = _parse_manifest(
                cand_path.resolve().name,
                (cand_path / "task.toml").read_text(encoding="utf-8"),
                "local",
                cand_path.resolve(),
            )
            if meta["slug"] not in seen:
                selected.append(meta)
                seen.add(meta["slug"])
            continue
        match = next(
            (s for s in available if s["slug"] == sel or s["name"] == sel),
            None,
        )
        if match is None:
            known = ", ".join(s["slug"] for s in available)
            raise ValueError(f"Unknown RelayBench suite {sel!r}. Available: {known}")
        if match["slug"] not in seen:
            selected.append(match)
            seen.add(match["slug"])

    if not selected:
        raise ValueError("Empty suite selection; refusing to report empty success.")
    return selected


def _copy_safe_local_tree(src_root: Path, dst_root: Path) -> None:
    """Copy a validated regular-file tree without following symlinks."""
    resolved_src = src_root.resolve()
    dst_root.mkdir(parents=True, exist_ok=True)
    for dp, dirnames, filenames in os.walk(resolved_src, followlinks=False):
        dp_path = Path(dp)
        rel_dir = dp_path.relative_to(resolved_src)
        dirnames[:] = [d for d in dirnames if d not in {"__pycache__", ".pytest_cache"}]
        out_dir = dst_root / rel_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        for d in dirnames:
            if (dp_path / d).is_symlink():
                raise ValueError(f"Disallowed symlink directory during suite copy: {(rel_dir / d).as_posix()}")
        for fn in filenames:
            if fn.endswith(".pyc"):
                continue
            sfile = dp_path / fn
            st = os.lstat(sfile)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise ValueError(f"Disallowed non-regular file during suite copy: {(rel_dir / fn).as_posix()}")
            shutil.copyfile(sfile, out_dir / fn)


def materialize_suite(meta: dict[str, Any], dest_dir: Path) -> Path:
    """Validate and copy a packaged or local suite cleanly into a writable temporary directory."""
    validate_suite_manifest(meta)
    target = dest_dir / meta["slug"]
    if target.exists():
        shutil.rmtree(target)

    if meta["source_kind"] == "local" and meta["fs_path"]:
        src_path = Path(meta["fs_path"])
        validate_directory_tree(src_path, label=f"suite `{meta['slug']}`", ignore_cache=True)
        _copy_safe_local_tree(src_path, target)
        validate_directory_tree(target, label=f"materialized suite `{meta['slug']}`")
        return target

    pkg_suite = resources.files("tbench_relay").joinpath("suites", meta["slug"])

    def _copy_traversable(src: Any, dst: Path) -> None:
        dst.mkdir(parents=True, exist_ok=True)
        for item in src.iterdir():
            if item.name in {"__pycache__", ".pytest_cache"} or item.name.endswith(".pyc"):
                continue
            if isinstance(item, Path) and item.is_symlink():
                raise ValueError(f"Disallowed symlink in packaged suite `{meta['slug']}`: {item.name}")
            out = dst / item.name
            if item.is_dir():
                _copy_traversable(item, out)
            else:
                out.write_bytes(item.read_bytes())

    _copy_traversable(pkg_suite, target)
    validate_directory_tree(target, label=f"materialized suite `{meta['slug']}`")
    return target
