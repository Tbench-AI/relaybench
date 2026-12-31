"""Semantic pre-edit intent coordination and post-edit AST scope verification.

Clean-room Apache 2.0-NC implementation using Python 3.11+ stdlib only (`sqlite3`,
`ast`, `hashlib`, `json`, `subprocess`). Coordinates concurrent coding agents on one
machine via a local WAL-mode SQLite ledger and across multiple machines or CI runners
via zero-source typed JSON sync bundles (SHA-256 content-addressed).

Pre-edit plan checks are advisory. `verify_declared_scope()` closes the undeclared
symbol-edit gap by comparing AST symbol bodies against each agent's declared plan.
"""

from __future__ import annotations

import ast
import hashlib
import json
import sqlite3
import subprocess
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

INTENT_SCHEMA_VERSION = "relaybench.intent.v1"
VALID_OPS = frozenset({"read", "extend", "modify", "replace", "delete"})
DESTRUCTIVE_OPS = frozenset({"replace", "delete"})
WRITE_OPS = frozenset({"extend", "modify", "replace", "delete"})
DEFAULT_TTL_SEC = 7200
DEFAULT_STORE_REL = Path(".git") / "relay-intent.db"


def _canonical_sha256(obj: Any) -> str:
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _normalize_path(raw: str) -> str:
    p = raw.replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    return p


@dataclass(frozen=True)
class SymbolTarget:
    """Typed declaration of an agent's intended operation on a file symbol or section."""

    file_path: str
    symbol_name: str
    op: str

    def __post_init__(self) -> None:
        if self.op not in VALID_OPS:
            raise ValueError(f"Unsupported intent op {self.op!r}; expected one of {sorted(VALID_OPS)}")
        norm_file = _normalize_path(self.file_path)
        if not norm_file:
            raise ValueError("file_path must not be empty")
        if not self.symbol_name.strip():
            raise ValueError("symbol_name must not be empty")
        object.__setattr__(self, "file_path", norm_file)
        object.__setattr__(self, "symbol_name", self.symbol_name.strip())

    @property
    def qualified_key(self) -> str:
        return f"{self.file_path}::{self.symbol_name}"

    def to_dict(self) -> dict[str, str]:
        return {"file_path": self.file_path, "symbol_name": self.symbol_name, "op": self.op}

    @classmethod
    def from_spec(cls, spec: str) -> SymbolTarget:
        """Parse `<file.py>::<Symbol>=<op>` or `<file.py>=<op>` (symbol `*`)."""
        if "=" not in spec:
            raise ValueError(f"Invalid target spec {spec!r}; expected file.py::Symbol=op")
        lhs, op = spec.rsplit("=", 1)
        if "::" in lhs:
            file_path, symbol_name = lhs.split("::", 1)
        else:
            file_path, symbol_name = lhs, "*"
        return cls(file_path=file_path, symbol_name=symbol_name, op=op.strip().lower())


@dataclass
class IntentPlan:
    """Declared editing intent for a single agent shift or worktree worker."""

    plan_id: str
    agent_id: str
    stage_id: str
    machine_id: str
    summary: str
    targets: list[SymbolTarget] = field(default_factory=list)
    declared_at: float = 0.0
    ttl_sec: int = DEFAULT_TTL_SEC
    status: str = "active"

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "agent_id": self.agent_id,
            "stage_id": self.stage_id,
            "machine_id": self.machine_id,
            "summary": self.summary,
            "targets": [t.to_dict() for t in self.targets],
            "declared_at": self.declared_at,
            "ttl_sec": self.ttl_sec,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> IntentPlan:
        targets = [
            SymbolTarget(
                file_path=str(t["file_path"]),
                symbol_name=str(t["symbol_name"]),
                op=str(t["op"]),
            )
            for t in (data.get("targets") or [])
        ]
        return cls(
            plan_id=str(data["plan_id"]),
            agent_id=str(data["agent_id"]),
            stage_id=str(data.get("stage_id") or "default"),
            machine_id=str(data.get("machine_id") or "local"),
            summary=str(data.get("summary") or ""),
            targets=targets,
            declared_at=float(data.get("declared_at") or 0.0),
            ttl_sec=int(data.get("ttl_sec") or DEFAULT_TTL_SEC),
            status=str(data.get("status") or "active"),
        )


def resolve_default_store(root: Path | None = None) -> Path:
    base = (root or Path.cwd()).resolve()
    git_dir = base / ".git"
    if git_dir.is_dir():
        return git_dir / "relay-intent.db"
    if git_dir.is_file():
        # Worktree `.git` pointer file
        raw = git_dir.read_text(encoding="utf-8", errors="replace").strip()
        if raw.lower().startswith("gitdir:"):
            target = Path(raw.split(":", 1)[1].strip())
            if not target.is_absolute():
                target = (base / target).resolve()
            return target / "relay-intent.db"
    return base / ".relay-intent.db"


class IntentLedger:
    """WAL-mode SQLite ledger storing typed intent plans with zero source-code payloads."""

    def __init__(self, store_path: str | Path) -> None:
        self.store_path = Path(store_path)
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.store_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS intent_plans (
                    plan_id TEXT PRIMARY KEY,
                    agent_id TEXT NOT NULL,
                    stage_id TEXT NOT NULL,
                    machine_id TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    targets_json TEXT NOT NULL,
                    declared_at REAL NOT NULL,
                    ttl_sec INTEGER NOT NULL,
                    status TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def declare_plan(
        self,
        *,
        agent_id: str,
        stage_id: str,
        targets: Sequence[SymbolTarget],
        summary: str = "",
        machine_id: str = "local",
        ttl_sec: int = DEFAULT_TTL_SEC,
        plan_id: str | None = None,
        declared_at: float | None = None,
        status: str = "active",
    ) -> IntentPlan:
        if not agent_id.strip():
            raise ValueError("agent_id must not be empty")
        if not targets:
            raise ValueError("At least one SymbolTarget is required")
        plan = IntentPlan(
            plan_id=plan_id or f"plan-{uuid.uuid4().hex[:12]}",
            agent_id=agent_id.strip(),
            stage_id=stage_id.strip() or "default",
            machine_id=machine_id.strip() or "local",
            summary=summary.strip(),
            targets=list(targets),
            declared_at=time.time() if declared_at is None else float(declared_at),
            ttl_sec=int(ttl_sec),
            status=status,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO intent_plans
                    (plan_id, agent_id, stage_id, machine_id, summary, targets_json, declared_at, ttl_sec, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan.plan_id,
                    plan.agent_id,
                    plan.stage_id,
                    plan.machine_id,
                    plan.summary,
                    json.dumps([t.to_dict() for t in plan.targets], sort_keys=True),
                    plan.declared_at,
                    plan.ttl_sec,
                    plan.status,
                ),
            )
            conn.commit()
        return plan

    def list_plans(self, *, active_only: bool = True, now: float | None = None) -> list[IntentPlan]:
        ts = time.time() if now is None else float(now)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM intent_plans ORDER BY declared_at ASC, plan_id ASC"
            ).fetchall()
        plans: list[IntentPlan] = []
        for row in rows:
            if active_only:
                if row["status"] != "active":
                    continue
                if row["ttl_sec"] > 0 and (float(row["declared_at"]) + int(row["ttl_sec"])) < ts:
                    continue
            plans.append(
                IntentPlan.from_dict(
                    {
                        "plan_id": row["plan_id"],
                        "agent_id": row["agent_id"],
                        "stage_id": row["stage_id"],
                        "machine_id": row["machine_id"],
                        "summary": row["summary"],
                        "targets": json.loads(row["targets_json"]),
                        "declared_at": row["declared_at"],
                        "ttl_sec": row["ttl_sec"],
                        "status": row["status"],
                    }
                )
            )
        return plans

    def clear_plans(self, *, agent_id: str | None = None) -> int:
        with self._connect() as conn:
            if agent_id:
                cur = conn.execute("DELETE FROM intent_plans WHERE agent_id = ?", (agent_id,))
            else:
                cur = conn.execute("DELETE FROM intent_plans")
            conn.commit()
            return int(cur.rowcount)

    def detect_conflicts(
        self,
        *,
        protected_globs: Sequence[str] = ("config/suite_spec.json",),
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """Detect deterministic pre-edit semantic collisions across distinct agents."""
        plans = self.list_plans(active_only=True, now=now)
        protected_norm = {_normalize_path(g) for g in protected_globs}
        conflicts: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str, str, str]] = set()

        def _targets_overlap(a: SymbolTarget, b: SymbolTarget) -> bool:
            if a.file_path != b.file_path:
                return False
            return a.symbol_name == b.symbol_name or a.symbol_name == "*" or b.symbol_name == "*"

        for i in range(len(plans)):
            pa = plans[i]
            for j in range(i + 1, len(plans)):
                pb = plans[j]
                if pa.agent_id == pb.agent_id:
                    continue
                for ta in pa.targets:
                    for tb in pb.targets:
                        if ta.op not in WRITE_OPS or tb.op not in WRITE_OPS:
                            continue
                        if not _targets_overlap(ta, tb):
                            continue
                        pair_id = (
                            min(pa.agent_id, pb.agent_id),
                            max(pa.agent_id, pb.agent_id),
                            ta.file_path,
                            ta.symbol_name if ta.symbol_name != "*" else tb.symbol_name,
                        )
                        if pair_id in seen_keys:
                            continue
                        seen_keys.add(pair_id)

                        is_handoff = ta.file_path.endswith("HANDOFF.md") or ta.file_path in protected_norm
                        if (ta.op in DESTRUCTIVE_OPS) ^ (tb.op in DESTRUCTIVE_OPS):
                            kind = "destructive_vs_additive"
                            severity = "CRITICAL"
                        elif ta.op in DESTRUCTIVE_OPS and tb.op in DESTRUCTIVE_OPS:
                            kind = "concurrent_destructive"
                            severity = "CRITICAL"
                        elif is_handoff:
                            kind = "handoff_section_collision"
                            severity = "HIGH"
                        else:
                            kind = "concurrent_modify"
                            severity = "HIGH"

                        conflicts.append(
                            {
                                "kind": kind,
                                "severity": severity,
                                "file_path": ta.file_path,
                                "symbol_name": pair_id[3],
                                "agents": [
                                    {"agent_id": pa.agent_id, "stage_id": pa.stage_id, "machine_id": pa.machine_id, "op": ta.op},
                                    {"agent_id": pb.agent_id, "stage_id": pb.stage_id, "machine_id": pb.machine_id, "op": tb.op},
                                ],
                                "recommendation": (
                                    "Serialize shifts or split target scope before editing."
                                    if severity == "CRITICAL"
                                    else "Coordinate section/symbol ownership or rebase before merging."
                                ),
                            }
                        )
        severity_rank = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}
        conflicts.sort(key=lambda c: (severity_rank.get(c["severity"], 9), c["file_path"], c["symbol_name"]))
        return conflicts

    def export_sync_bundle(self, *, active_only: bool = True, now: float | None = None) -> dict[str, Any]:
        """Export zero-source typed coordination records for multi-machine / CI sync."""
        plans = [p.to_dict() for p in self.list_plans(active_only=active_only, now=now)]
        body = {
            "schema_version": INTENT_SCHEMA_VERSION,
            "source_code_included": False,
            "plan_count": len(plans),
            "plans": plans,
        }
        return dict(body, bundle_sha256=_canonical_sha256(body))

    def import_sync_bundle(self, bundle: Mapping[str, Any]) -> dict[str, Any]:
        """Idempotently merge a verified zero-source sync bundle from another machine or CI."""
        if bundle.get("schema_version") != INTENT_SCHEMA_VERSION:
            raise ValueError(f"Unsupported sync bundle schema: {bundle.get('schema_version')!r}")
        if bundle.get("source_code_included"):
            raise ValueError("Refusing sync bundle that claims to include source code")
        expected_sha = bundle.get("bundle_sha256")
        unsigned = {k: v for k, v in bundle.items() if k != "bundle_sha256"}
        if not isinstance(expected_sha, str) or _canonical_sha256(unsigned) != expected_sha:
            raise ValueError("Sync bundle SHA-256 verification failed")
        imported = 0
        for raw_plan in bundle.get("plans") or []:
            plan = IntentPlan.from_dict(raw_plan)
            self.declare_plan(
                plan_id=plan.plan_id,
                agent_id=plan.agent_id,
                stage_id=plan.stage_id,
                machine_id=plan.machine_id,
                summary=plan.summary,
                targets=plan.targets,
                declared_at=plan.declared_at,
                ttl_sec=plan.ttl_sec,
                status=plan.status,
            )
            imported += 1
        return {"imported": imported, "bundle_sha256": expected_sha}


def _extract_python_symbol_hashes(source: str) -> dict[str, str]:
    """Return canonical AST-dump SHA-256 hashes for top-level functions, classes, and methods."""
    tree = ast.parse(source)
    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out[node.name] = hashlib.sha256(ast.dump(node).encode("utf-8")).hexdigest()
        elif isinstance(node, ast.ClassDef):
            out[node.name] = hashlib.sha256(ast.dump(node).encode("utf-8")).hexdigest()
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out[f"{node.name}.{child.name}"] = hashlib.sha256(ast.dump(child).encode("utf-8")).hexdigest()
    return out


def _is_covered(declared: Sequence[SymbolTarget], file_path: str, symbol_name: str) -> bool:
    norm_file = _normalize_path(file_path)
    for t in declared:
        if t.op not in WRITE_OPS or t.file_path != norm_file:
            continue
        if t.symbol_name == "*" or t.symbol_name == symbol_name:
            return True
        if "." in symbol_name and t.symbol_name == symbol_name.split(".", 1)[0]:
            return True
    return False


def _git_show_file(root: Path, base_ref: str, rel_path: str) -> str | None:
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "show", f"{base_ref}:{rel_path}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def _git_changed_files(root: Path, base_ref: str) -> list[str]:
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "diff", "--name-only", base_ref],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if r.returncode != 0:
        return []
    return [_normalize_path(line) for line in r.stdout.splitlines() if line.strip()]


def verify_declared_scope(
    ledger: IntentLedger,
    agent_id: str,
    root_dir: str | Path,
    *,
    base_files_map: Mapping[str, str] | None = None,
    base_ref: str = "HEAD",
    now: float | None = None,
) -> dict[str, Any]:
    """Verify actual Python AST edits match an agent's declared IntentPlan scope.

    Closes the pre-edit plan-declaration blind spot by flagging every modified or added
    symbol not covered by the agent's active write targets.
    """
    root = Path(root_dir).resolve()
    declared: list[SymbolTarget] = []
    for p in ledger.list_plans(active_only=True, now=now):
        if p.agent_id == agent_id:
            declared.extend(p.targets)

    changed_files: list[str]
    if base_files_map is not None:
        disk_py = {
            _normalize_path(str(fp.relative_to(root)))
            for fp in root.rglob("*.py")
            if ".git" not in fp.parts and "__pycache__" not in fp.parts
        }
        changed_files = sorted(disk_py | {_normalize_path(k) for k in base_files_map.keys()})
    else:
        changed_files = _git_changed_files(root, base_ref)

    undeclared: list[dict[str, str]] = []
    checked_symbols = 0

    for rel in changed_files:
        if not rel.endswith(".py"):
            continue
        if base_files_map is not None:
            before_src = base_files_map.get(rel)
        else:
            before_src = _git_show_file(root, base_ref, rel)
        cur_path = root / rel
        after_src = cur_path.read_text(encoding="utf-8", errors="replace") if cur_path.is_file() else None
        if before_src == after_src:
            continue

        before_syms = _extract_python_symbol_hashes(before_src) if before_src is not None else {}
        after_syms = _extract_python_symbol_hashes(after_src) if after_src is not None else {}
        # Check top-level defs and methods; ignore enclosing class when only a method changed?
        # Flag any added, deleted, or modified symbol not covered by class or exact symbol declaration.
        all_names = sorted(set(before_syms.keys()) | set(after_syms.keys()))
        for sym in all_names:
            if before_syms.get(sym) == after_syms.get(sym):
                continue
            # Avoid duplicate report on outer class when inner method already captures the delta
            if "." not in sym and any(
                s.startswith(sym + ".") and before_syms.get(s) != after_syms.get(s)
                for s in all_names
            ):
                continue
            checked_symbols += 1
            if not _is_covered(declared, rel, sym):
                change_kind = (
                    "added" if sym not in before_syms
                    else "deleted" if sym not in after_syms
                    else "modified"
                )
                undeclared.append(
                    {
                        "kind": "undeclared_edit",
                        "severity": "HIGH",
                        "file_path": rel,
                        "symbol_name": sym,
                        "change": change_kind,
                    }
                )

    return {
        "agent_id": agent_id,
        "ok": len(undeclared) == 0,
        "declared_targets": [asdict(t) for t in declared],
        "checked_symbols": checked_symbols,
        "undeclared_edits": undeclared,
    }
