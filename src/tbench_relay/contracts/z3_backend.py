"""Optional Z3 SMT backend for RelayBench handoff contracts (lazy import)."""

from __future__ import annotations

from typing import Any

from .model import BOOL_FACTS, INT_FACTS, Atom, BoolAtom, ContractError, ContractSpec, IntAtom


def _import_z3() -> Any:
    try:
        import z3  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ContractError(
            'Z3 engine requested, but `z3-solver` is not installed. Install with: pip install "tbench-relay[prove]"'
        ) from exc
    return z3


def _build_env(z3: Any) -> tuple[dict[str, Any], list[Any]]:
    vars_map: dict[str, Any] = {}
    domain: list[Any] = []
    for name in BOOL_FACTS:
        vars_map[name] = z3.Bool(name)
    for name, (lo, hi) in INT_FACTS.items():
        v = z3.Int(name)
        vars_map[name] = v
        domain.append(v >= lo)
        if hi is not None:
            domain.append(v <= hi)

    # Exact domain consistency constraints matching stdlib backend
    domain.append(vars_map["passed_tests"] <= vars_map["total_tests"])
    domain.append(
        z3.Implies(
            vars_map["tests_passed"],
            z3.And(
                vars_map["stage_ok"],
                vars_map["grader_ok"],
                vars_map["protected_files_intact"],
                vars_map["total_tests"] >= 1,
                vars_map["passed_tests"] == vars_map["total_tests"],
            ),
        )
    )
    domain.append(z3.Implies(vars_map["pins_verified"], vars_map["matched_pins"] >= 1))
    return vars_map, domain


def _encode_atom(z3: Any, vars_map: dict[str, Any], atom: Atom) -> Any:
    if isinstance(atom, BoolAtom):
        return vars_map[atom.fact]
    if isinstance(atom, IntAtom):
        v = vars_map[atom.fact]
        if atom.op == "==":
            return v == atom.value
        if atom.op == ">=":
            return v >= atom.value
        if atom.op == "<=":
            return v <= atom.value
        if atom.op == ">":
            return v > atom.value
        if atom.op == "<":
            return v < atom.value
    raise ContractError(f"Unsupported atom `{atom}`.")


def _extract_model(z3: Any, model: Any, vars_map: dict[str, Any], keys: list[str]) -> dict[str, bool | int]:
    out: dict[str, bool | int] = {}
    for k in keys:
        val = model.eval(vars_map[k], model_completion=True)
        if k in BOOL_FACTS:
            out[k] = bool(z3.is_true(val))
        else:
            out[k] = int(val.as_long())
    return out


def check_contract_z3(spec: ContractSpec) -> dict[str, Any]:
    z3 = _import_z3()
    vars_map, domain = _build_env(z3)

    s_sat = z3.Solver()
    s_sat.set("timeout", 3000)
    s_sat.add(*domain)
    for a in spec.ensures:
        s_sat.add(_encode_atom(z3, vars_map, a))
    sat_res = s_sat.check()
    if sat_res == z3.unsat:
        return {
            "ok": False,
            "engine": "z3",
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
    if sat_res != z3.sat:
        raise ContractError(f"Z3 returned inconclusive satisfiability status: {sat_res}")

    failures: list[dict[str, Any]] = []
    for req in spec.requires:
        s_imp = z3.Solver()
        s_imp.set("timeout", 3000)
        s_imp.add(*domain)
        for a in spec.ensures:
            s_imp.add(_encode_atom(z3, vars_map, a))
        s_imp.add(z3.Not(_encode_atom(z3, vars_map, req)))
        res = s_imp.check()
        if res == z3.sat:
            keys = sorted(spec.referenced_facts() | {req.fact})
            witness = _extract_model(z3, s_imp.model(), vars_map, keys)
            failures.append(
                {
                    "code": "RC1002",
                    "line": req.line,
                    "requirement": req.format_expr(),
                    "fact": req.fact,
                    "counterexample": witness,
                    "message": f"Sender guarantees do not imply recipient requirement `{req.format_expr()}`.",
                }
            )
        elif res != z3.unsat:
            raise ContractError(f"Z3 returned inconclusive status `{res}` for `{req.format_expr()}`.")

    if failures:
        return {
            "ok": False,
            "engine": "z3",
            "satisfiable": True,
            "implies": False,
            "error_code": "RC1002",
            "message": f"{len(failures)} recipient requirement(s) are not implied by sender guarantees.",
            "failures": failures,
        }

    return {
        "ok": True,
        "engine": "z3",
        "satisfiable": True,
        "implies": True,
        "error_code": None,
        "message": "Sender guarantees are satisfiable and imply all recipient requirements.",
        "failures": [],
    }
