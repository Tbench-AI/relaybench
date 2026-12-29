"""Executable handoff contracts for Tbench RelayBench."""

from .evidence import extract_pins_facts, extract_run_facts, load_evidence_bundle
from .model import (
    BOOL_FACTS,
    CONTRACT_SCHEMA_VERSION,
    INT_FACTS,
    BoolAtom,
    ContractError,
    ContractSpec,
    IntAtom,
    RelAtom,
)
from .parser import parse_contract, parse_contract_file
from .runtime import verify_contract_runtime
from .static import check_contract_static

__all__ = [
    "BOOL_FACTS",
    "CONTRACT_SCHEMA_VERSION",
    "INT_FACTS",
    "BoolAtom",
    "ContractError",
    "ContractSpec",
    "IntAtom",
    "RelAtom",
    "check_contract_static",
    "extract_pins_facts",
    "extract_run_facts",
    "load_evidence_bundle",
    "parse_contract",
    "parse_contract_file",
    "verify_contract_runtime",
]
