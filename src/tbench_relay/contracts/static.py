"""Stdlib-only sound and complete static implication prover for handoff contracts."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from itertools import product
from typing import Any

from .model import (
    BOOL_FACTS,
    INT_FACTS,
    ORDERED_INT_FACTS,
    Atom,
    BoolAtom,
    ContractError,
    ContractSpec,
    IntAtom,
    RelAtom,
)

_ZERO = ""
_NEGATED_OPS: dict[str, tuple[str, ...]] = {
    "==": ("<", ">"),
    ">=": ("<",),
    "<=": (">",),
    ">": ("<=",),
    "<": (">=",),
}


@dataclass(frozen=True)
class _Difference:
    """Integer constraint `lhs - rhs <= limit`, where `_ZERO` stands for the constant 0."""

    lhs: str
    rhs: str
    limit: int


def _differences(lhs: str, op: str, rhs: str, offset: int) -> tuple[_Difference, ...]:
    if op == "==":
        return _Difference(lhs, rhs, offset), _Difference(rhs, lhs, -offset)
    if op == "<=":
        return (_Difference(lhs, rhs, offset),)
    if op == "<":
        return (_Difference(lhs, rhs, offset - 1),)
    if op == ">=":
        return (_Difference(rhs, lhs, -offset),)
    if op == ">":
        return (_Difference(rhs, lhs, -offset - 1),)
    raise ContractError(f"Unsupported comparison operator `{op}`.")


def _atom_differences(atom: Atom) -> tuple[_Difference, ...]:
    if isinstance(atom, IntAtom):
        return _differences(atom.fact, atom.op, _ZERO, atom.value)
    if isinstance(atom, RelAtom):
        return _differences(atom.lhs, atom.op, atom.rhs, atom.offset)
    return ()


def _domain_differences() -> list[_Difference]:
    out: list[_Difference] = []
    for name, (lo, hi) in INT_FACTS.items():
        out.extend(_differences(name, ">=", _ZERO, lo))
        if hi is not None:
            out.extend(_differences(name, "<=", _ZERO, hi))
    for smaller, larger in ORDERED_INT_FACTS:
        out.extend(_differences(smaller, "<=", larger, 0))
    return out


def _least_solution(constraints: Iterable[_Difference]) -> dict[str, int] | None:
    """Return the componentwise-least integer solution via Bellman-Ford, or None on a contradictory cycle."""
    edges = tuple(constraints)
    values = {_ZERO: 0, **{name: lo for name, (lo, _) in INT_FACTS.items()}}
    for _ in range(len(values)):
        changed = False
        for edge in edges:
            lower_bound = values[edge.lhs] - edge.limit
            if lower_bound > values[edge.rhs]:
                if edge.rhs == _ZERO:
                    return None
                values[edge.rhs] = lower_bound
                changed = True
        if not changed:
            del values[_ZERO]
            return values
    return None


def _solve_conjunction_witness(
    positive_atoms: tuple[Atom, ...],
    negated_atom: Atom | None = None,
) -> dict[str, bool | int] | None:
    """Return a concrete witness satisfying D ∧ positive_atoms ∧ (¬negated_atom if provided), else None."""
    if isinstance(negated_atom, (IntAtom, RelAtom)):
        for op in _NEGATED_OPS[negated_atom.op]:
            witness = _solve_conjunction_witness(positive_atoms + (replace(negated_atom, op=op),))
            if witness is not None:
                return witness
        return None

    required_true = {atom.fact for atom in positive_atoms if isinstance(atom, BoolAtom)}
    required_false = {negated_atom.fact} if negated_atom is not None else set()
    if required_true & required_false:
        return None

    base = _domain_differences()
    for atom in positive_atoms:
        base.extend(_atom_differences(atom))
    if _least_solution(base) is None:
        return None

    # Enumerate valid boolean assignments (at most 2^5 = 32 combinations; deterministic order prefers False)
    choices = [[True] if f in required_true else [False] if f in required_false else [False, True] for f in BOOL_FACTS]
    for combo in product(*choices):
        bvals = dict(zip(BOOL_FACTS, combo, strict=True))
        # Domain implication: tests_passed => stage_ok ∧ grader_ok ∧ protected_files_intact
        if bvals["tests_passed"] and not (
            bvals["stage_ok"] and bvals["grader_ok"] and bvals["protected_files_intact"]
        ):
            continue

        constraints = list(base)
        # Domain implication: pins_verified => matched_pins >= 1
        if bvals["pins_verified"]:
            constraints.extend(_differences("matched_pins", ">=", _ZERO, 1))
        if bvals["tests_passed"]:
            constraints.extend(_differences("total_tests", ">=", _ZERO, 1))
            constraints.extend(_differences("passed_tests", "==", "total_tests", 0))

        solution = _least_solution(constraints)
        if solution is not None:
            return {**bvals, **solution}

    return None


def _check_stdlib(spec: ContractSpec) -> dict[str, Any]:
    sat_witness = _solve_conjunction_witness(spec.ensures, None)
    if sat_witness is None:
        return {
            "ok": False,
            "engine": "stdlib",
            "satisfiable": False,
            "implies": False,
            "error_code": "RC1001",
            "message": "Sender `ensures` clause is contradictory under the RelayBench fact domain.",
            "failures": [
                {
                    "code": "RC1001",
                    "message": "No valid assignment satisfies sender `ensures` guarantees.",
                    "ensures": [a.format_expr() for a in spec.ensures],
                }
            ],
        }

    failures: list[dict[str, Any]] = []
    for req in spec.requires:
        witness = _solve_conjunction_witness(spec.ensures, req)
        if witness is not None:
            relevant_keys = sorted(spec.referenced_facts() | {req.fact})
            compact_witness = {k: witness[k] for k in relevant_keys}
            failures.append(
                {
                    "code": "RC1002",
                    "line": req.line,
                    "requirement": req.format_expr(),
                    "fact": req.fact,
                    "counterexample": compact_witness,
                    "message": f"Sender guarantees do not imply recipient requirement `{req.format_expr()}`.",
                }
            )

    if failures:
        return {
            "ok": False,
            "engine": "stdlib",
            "satisfiable": True,
            "implies": False,
            "error_code": "RC1002",
            "message": f"{len(failures)} recipient requirement(s) are not implied by sender guarantees.",
            "failures": failures,
        }

    return {
        "ok": True,
        "engine": "stdlib",
        "satisfiable": True,
        "implies": True,
        "error_code": None,
        "message": "Sender guarantees are satisfiable and imply all recipient requirements.",
        "failures": [],
    }


def check_contract_static(spec: ContractSpec, *, engine: str = "stdlib") -> dict[str, Any]:
    if engine == "stdlib":
        return _check_stdlib(spec)
    if engine == "z3":
        from .z3_backend import check_contract_z3

        return check_contract_z3(spec)
    raise ContractError(f"Unsupported contract proof engine `{engine}`. Choose `stdlib` or `z3`.")
