"""Typed AST and fact domain for RelayBench handoff contracts."""

from __future__ import annotations

from dataclasses import dataclass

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
}

PINS_FACTS: frozenset[str] = frozenset({"pins_verified", "matched_pins"})
COMPARISON_OPS: frozenset[str] = frozenset({"==", ">=", "<=", ">", "<"})


class ContractError(ValueError):
    """Raised when a contract file or evidence payload is syntactically or structurally invalid."""


@dataclass(frozen=True)
class BoolAtom:
    fact: str
    line: int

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

    def format_expr(self) -> str:
        return f"{self.fact} {self.op} {self.value}"

    def evaluate(self, facts: dict[str, bool | int]) -> bool:
        val = facts[self.fact]
        if type(val) is not int:
            raise ContractError(f"Expected integer fact for `{self.fact}`, got {type(val).__name__}.")
        if self.op == "==":
            return val == self.value
        if self.op == ">=":
            return val >= self.value
        if self.op == "<=":
            return val <= self.value
        if self.op == ">":
            return val > self.value
        if self.op == "<":
            return val < self.value
        raise ContractError(f"Unsupported comparison operator `{self.op}`.")


Atom = BoolAtom | IntAtom


@dataclass(frozen=True)
class ContractSpec:
    name: str
    sender: str
    receiver: str
    ensures: tuple[Atom, ...]
    requires: tuple[Atom, ...]
    source: str = "<memory>"

    def referenced_facts(self) -> set[str]:
        return {a.fact for a in self.ensures} | {a.fact for a in self.requires}

    def uses_pins_facts(self) -> bool:
        return bool(self.referenced_facts() & PINS_FACTS)
