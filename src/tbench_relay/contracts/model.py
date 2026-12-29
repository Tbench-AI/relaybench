"""Typed AST and fact domain for RelayBench handoff contracts."""

from __future__ import annotations

import operator
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

CONTRACT_SCHEMA_VERSION = "relay.contract/0.1"

BOOL_FACTS: tuple[str, ...] = (
    "tests_passed",
    "stage_ok",
    "grader_ok",
    "protected_files_intact",
    "pins_verified",
)

INT_FACTS: dict[str, tuple[int, int | None]] = {
    "passed_tests": (0, None),
    "total_tests": (0, None),
    "handoff_doc_score": (0, 100),
    "matched_pins": (0, None),
    "elapsed_sec": (0, None),
    "max_elapsed_sec": (0, None),
    "handoff_bytes": (0, None),
    "cost_millicents": (0, None),
    "total_tokens": (0, None),
    "score_bps": (0, 10_000),
    "stage_index": (0, None),
    "prev_stage_index": (0, None),
    "prev_passed_tests": (0, None),
    "prev_total_tests": (0, None),
    "prev_handoff_doc_score": (0, 100),
    "prev_score_bps": (0, 10_000),
}

ORDERED_INT_FACTS: tuple[tuple[str, str], ...] = (
    ("passed_tests", "total_tests"),
    ("prev_passed_tests", "prev_total_tests"),
)

PREV_STAGE_FACTS: frozenset[str] = frozenset(name for name in INT_FACTS if name.startswith("prev_"))
PINS_FACTS: frozenset[str] = frozenset({"pins_verified", "matched_pins"})
_COMPARATORS: dict[str, Callable[[Any, Any], Any]] = {
    "==": operator.eq,
    ">=": operator.ge,
    "<=": operator.le,
    ">": operator.gt,
    "<": operator.lt,
}
COMPARISON_OPS: frozenset[str] = frozenset(_COMPARATORS)


class ContractError(ValueError):
    """Raised when a contract file or evidence payload is syntactically or structurally invalid."""


def compare(op: str, left: Any, right: Any) -> Any:
    """Apply a contract comparison operator to integers or symbolic integer expressions."""
    comparator = _COMPARATORS.get(op)
    if comparator is None:
        raise ContractError(f"Unsupported comparison operator `{op}`.")
    return comparator(left, right)


def _int_fact(facts: dict[str, bool | int], name: str) -> int:
    val = facts[name]
    if type(val) is not int:
        raise ContractError(f"Expected integer fact for `{name}`, got {type(val).__name__}.")
    return val


@dataclass(frozen=True)
class BoolAtom:
    fact: str
    line: int

    @property
    def facts(self) -> tuple[str, ...]:
        return (self.fact,)

    def format_expr(self) -> str:
        return self.fact

    def evaluate(self, facts: dict[str, bool | int]) -> bool:
        val = facts[self.fact]
        if type(val) is not bool:
            raise ContractError(f"Expected boolean fact for `{self.fact}`, got {type(val).__name__}.")
        return val


@dataclass(frozen=True)
class IntAtom:
    fact: str
    op: str
    value: int
    line: int

    @property
    def facts(self) -> tuple[str, ...]:
        return (self.fact,)

    def format_expr(self) -> str:
        return f"{self.fact} {self.op} {self.value}"

    def evaluate(self, facts: dict[str, bool | int]) -> bool:
        return bool(compare(self.op, _int_fact(facts, self.fact), self.value))


@dataclass(frozen=True)
class RelAtom:
    """Integer difference constraint `lhs <op> rhs + offset`."""

    lhs: str
    op: str
    rhs: str
    offset: int = 0
    line: int = 0

    @property
    def fact(self) -> str:
        return self.lhs

    @property
    def facts(self) -> tuple[str, ...]:
        return (self.lhs, self.rhs)

    def format_expr(self) -> str:
        expr = f"{self.lhs} {self.op} {self.rhs}"
        if self.offset:
            expr += f" {'+' if self.offset > 0 else '-'} {abs(self.offset)}"
        return expr

    def evaluate(self, facts: dict[str, bool | int]) -> bool:
        return bool(compare(self.op, _int_fact(facts, self.lhs), _int_fact(facts, self.rhs) + self.offset))


Atom = BoolAtom | IntAtom | RelAtom


@dataclass(frozen=True)
class ContractSpec:
    name: str
    sender: str
    receiver: str
    ensures: tuple[Atom, ...]
    requires: tuple[Atom, ...]
    source: str = "<memory>"

    def referenced_facts(self) -> set[str]:
        return {fact for atom in self.ensures + self.requires for fact in atom.facts}

    def uses_pins_facts(self) -> bool:
        return bool(self.referenced_facts() & PINS_FACTS)
