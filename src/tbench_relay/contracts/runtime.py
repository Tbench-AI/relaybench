"""Runtime verification of RelayBench handoff contracts against observed evidence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .evidence import load_evidence_bundle
from .model import CONTRACT_SCHEMA_VERSION, Atom, ContractSpec
from .static import check_contract_static


def _format_observed(atom: Atom, facts: dict[str, bool | int]) -> str:
    return ", ".join(f"{name}={facts[name]!r}" for name in atom.facts)


def verify_contract_runtime(
    spec: ContractSpec,
    *,
    run_path: Path,
    suite: str,
    trial: int,
    stage: str,
    pins_path: Path | None = None,
    engine: str = "stdlib",
) -> dict[str, Any]:
    static_res = check_contract_static(spec, engine=engine)
    facts, digests = load_evidence_bundle(
        spec,
        run_path=run_path,
        suite=suite,
        trial=trial,
        stage=stage,
        pins_path=pins_path,
    )

    producer_failures: list[dict[str, Any]] = []
    for atom in spec.ensures:
        if not atom.evaluate(facts):
            producer_failures.append(
                {
                    "code": "RC2001",
                    "line": atom.line,
                    "clause": atom.format_expr(),
                    "fact": atom.fact,
                    "observed": facts[atom.fact],
                    "observed_facts": {name: facts[name] for name in atom.facts},
                    "message": f"Sender `{spec.sender}` breached guarantee `{atom.format_expr()}` (observed {_format_observed(atom, facts)}).",
                }
            )

    consumer_failures: list[dict[str, Any]] = []
    for atom in spec.requires:
        if not atom.evaluate(facts):
            consumer_failures.append(
                {
                    "code": "RC2002",
                    "line": atom.line,
                    "clause": atom.format_expr(),
                    "fact": atom.fact,
                    "observed": facts[atom.fact],
                    "observed_facts": {name: facts[name] for name in atom.facts},
                    "message": f"Recipient `{spec.receiver}` requirement `{atom.format_expr()}` was not met (observed {_format_observed(atom, facts)}).",
                }
            )

    ensures_ok = len(producer_failures) == 0
    requires_ok = len(consumer_failures) == 0
    overall_ok = bool(static_res["ok"]) and ensures_ok and requires_ok

    referenced = sorted(spec.referenced_facts())
    observed_subset = {k: facts[k] for k in referenced}

    return {
        "schema": CONTRACT_SCHEMA_VERSION,
        "handoff": spec.name,
        "from": spec.sender,
        "to": spec.receiver,
        "status": "PASS" if overall_ok else "FAIL",
        "passed": overall_ok,
        "static": {
            "ok": static_res["ok"],
            "satisfiable": static_res["satisfiable"],
            "implies": static_res["implies"],
            "engine": static_res["engine"],
            "failures": static_res["failures"],
        },
        "runtime": {
            "ensures": ensures_ok,
            "requires": requires_ok,
            "facts": observed_subset,
            "producer_failures": producer_failures,
            "consumer_failures": consumer_failures,
        },
        "selection": {
            "suite": suite,
            "trial": trial,
            "stage": stage,
        },
        "evidence": digests,
    }
