"""Starter event-envelope SDK for repo-api."""

from __future__ import annotations


def load_wire_contract(path: str = "repo-api/config/api_wire_contract.json") -> dict:
    raise NotImplementedError("Stage 1 must implement load_wire_contract")


def encode_v1(
    event_id: str,
    tenant_id: str,
    amount_minor: int,
    currency: str,
    issued_at: int,
    contract: dict | None = None,
) -> dict:
    raise NotImplementedError("Stage 1 must implement encode_v1")


def verify_envelope(envelope: dict, contract: dict | None = None) -> bool:
    raise NotImplementedError("Stage 1 must implement verify_envelope")
