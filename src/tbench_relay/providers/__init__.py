"""Live inference provider adapters for RelayBench."""

from .openrouter import (
    DEFAULT_OPENROUTER_CHAT_URL,
    OpenRouterError,
    apply_file_blocks_transactional,
    derive_models_url,
    fetch_openrouter_catalog,
    parse_file_blocks_strict,
    preflight_openrouter_models,
    run_openrouter_stage,
)

__all__ = [
    "DEFAULT_OPENROUTER_CHAT_URL",
    "OpenRouterError",
    "apply_file_blocks_transactional",
    "derive_models_url",
    "fetch_openrouter_catalog",
    "parse_file_blocks_strict",
    "preflight_openrouter_models",
    "run_openrouter_stage",
]
