"""Stdlib-only sound and complete static implication prover for handoff contracts."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from typing import Any

from .model import BOOL_FACTS, INT_FACTS, Atom, BoolAtom, ContractError, ContractSpec, IntAtom


def _min_hi(a: int | None, b: int | None) -> int | None:
    if a is None:
        return b
    if b is None:
        return a
    return a if a < b else b


@dataclass
class _Interval:
    lo: int
    hi: int | None  # None denotes unbounded above (+infinity)

    def intersect(self, lo: int, hi: int | None) -> None:
        if lo > self.lo:
            self.lo = lo
        self.hi = _min_hi(self.hi, hi)

    def empty(self) -> bool:
        return self.hi is not None and self.lo > self.hi


def _apply_int_constraint(iv: _Interval, op: str, value: int, *, negate: bool) -> None:
    if not negate:
        if op == "==":
            iv.intersect(value, value)
        elif op == ">=":
            iv.intersect(value, None)
        elif op == "<=":
            iv.intersect(0, value)
        elif op == ">":
            iv.intersect(value + 1, None)
        elif op == "<":
            iv.intersect(0, value - 1)
    else:
        if op == ">=":
            iv.intersect(0, value - 1)
        elif op == "<=":
            iv.intersect(value + 1, None)
        elif op == ">":
            iv.intersect(0, value)
        elif op == "<":
            iv.intersect(value, None)
        else:
            raise ContractError("Negation of `==` must be split into `<` and `>` branches.")


def _solve_conjunction_witness(
    positive_atoms: tuple[Atom, ...],
    negated_atom: Atom | None = None,
) -> dict[str, bool | int] | None:
    """Return a concrete witness satisfying D ∧ positive_atoms ∧ (¬negated_atom if provided), else None."""
    # Handle ¬(x == v) as two disjoint branches: (x < v) OR (x > v)
    if isinstance(negated_atom, IntAtom) and negated_atom.op == "==":
        branch_lt = _solve_conjunction_witness(
            positive_atoms + (IntAtom(negated_atom.fact, "<", negated_atom.value, negated_atom.line),),
            None,
        )
        if branch_lt is not None:
            return branch_lt
        return _solve_conjunction_witness(
            positive_atoms + (IntAtom(negated_atom.fact, ">", negated_atom.value, negated_atom.line),),
            None,
        )

    # Fixed boolean requirements from positive_atoms and negated_atom
    req_bool: dict[str, bool] = {}
    for atom in positive_atoms:
        if isinstance(atom, BoolAtom):
            prev = req_bool.get(atom.fact)
            if prev is not None and prev is not True:
                return None
            req_bool[atom.fact] = True
    if isinstance(negated_atom, BoolAtom):
        prev = req_bool.get(negated_atom.fact)
        if prev is not None and prev is not False:
            return None
        req_bool[negated_atom.fact] = False

    # Base integer intervals from domain D + atoms
    base_ivs: dict[str, _Interval] = {
        k: _Interval(lo, hi) for k, (lo, hi) in INT_FACTS.items()
    }
    for atom in positive_atoms:
        if isinstance(atom, IntAtom):
            _apply_int_constraint(base_ivs[atom.fact], atom.op, atom.value, negate=False)
    if isinstance(negated_atom, IntAtom):
        _apply_int_constraint(base_ivs[negated_atom.fact], negated_atom.op, negated_atom.value, negate=True)

    if any(iv.empty() for iv in base_ivs.values()):
        return None

    # Enumerate valid boolean assignments (at most 2^5 = 32 combinations; deterministic order prefers False)
    choices = [([req_bool[f]] if f in req_bool else [False, True]) for f in BOOL_FACTS]
    for combo in product(*choices):
        bvals = dict(zip(BOOL_FACTS, combo, strict=True))
        # Domain implication: tests_passed => stage_ok ∧ grader_ok ∧ protected_files_intact
        if bvals["tests_passed"] and not (
            bvals["stage_ok"] and bvals["grader_ok"] and bvals["protected_files_intact"]
        ):
            continue

        ivs = {k: _Interval(v.lo, v.hi) for k, v in base_ivs.items()}

        # Domain implication: pins_verified => matched_pins >= 1
        if bvals["pins_verified"]:
            ivs["matched_pins"].intersect(1, None)

        # Domain relation between passed_tests and total_tests
        if bvals["tests_passed"]:
            ivs["total_tests"].intersect(1, None)
            lo = max(ivs["passed_tests"].lo, ivs["total_tests"].lo)
            hi = _min_hi(ivs["passed_tests"].hi, ivs["total_tests"].hi)
            ivs["passed_tests"].intersect(lo, hi)
            ivs["total_tests"].intersect(lo, hi)
        else:
            # Always passed_tests <= total_tests
            ivs["passed_tests"].intersect(0, ivs["total_tests"].hi)
            ivs["total_tests"].intersect(ivs["passed_tests"].lo, None)

        if any(iv.empty() for iv in ivs.values()):
            continue

        # Construct concrete minimal witness
        if bvals["tests_passed"]:
            p_val = ivs["passed_tests"].lo
            t_val = p_val
        else:
            p_val = ivs["passed_tests"].lo
            t_val = max(ivs["total_tests"].lo, p_val)
            if ivs["total_tests"].hi is not None and t_val > ivs["total_tests"].hi:
                continue

        witness: dict[str, bool | int] = dict(bvals)
        witness["passed_tests"] = p_val
        witness["total_tests"] = t_val
        witness["handoff_doc_score"] = ivs["handoff_doc_score"].lo
        witness["matched_pins"] = ivs["matched_pins"].lo
        return witness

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
