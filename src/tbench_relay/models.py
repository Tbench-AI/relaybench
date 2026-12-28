"""Single-source-of-truth honest model identity registry for RelayBench.

Design invariant:
    ZERO cross-version silent aliases. A requested model ID resolves strictly to its
    exact model version (with explicit reviewed same-model punctuation normalization
    for OpenRouter's dotted Anthropic IDs, e.g. `claude-sonnet-4-6` -> `claude-sonnet-4.6`).
    Every evaluated leg records requested, resolved, and provider-returned model IDs
    alongside `identity_verified`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ModelSpec:
    model_id: str
    display_name: str
    lab_family: str
    weight_class: str  # open_weights | proprietary | unknown
    license_tier: str
    capability_tier: str  # frontier | specialist | fast
    input_usd_per_1m: float
    output_usd_per_1m: float
    status: str = "active"  # active | unserved
    pricing_known: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "display_name": self.display_name,
            "lab_family": self.lab_family,
            "weight_class": self.weight_class,
            "license_tier": self.license_tier,
            "capability_tier": self.capability_tier,
            "input_usd_per_1m": self.input_usd_per_1m,
            "output_usd_per_1m": self.output_usd_per_1m,
            "status": self.status,
            "pricing_known": self.pricing_known,
        }


# Explicit, reviewed same-model punctuation normalization ONLY (never cross-version!).
SAME_MODEL_NORMALIZATION: dict[str, str] = {
    "anthropic/claude-opus-4-6": "anthropic/claude-opus-4.6",
    "anthropic/claude-sonnet-4-6": "anthropic/claude-sonnet-4.6",
    "anthropic/claude-haiku-4-5": "anthropic/claude-haiku-4.5",
}


MODEL_REGISTRY: tuple[ModelSpec, ...] = (
    ModelSpec("anthropic/claude-opus-4.6", "Claude Opus 4.6", "Anthropic", "proprietary", "Commercial", "frontier", 5.0, 25.0, "active"),
    ModelSpec("anthropic/claude-sonnet-4.6", "Claude Sonnet 4.6", "Anthropic", "proprietary", "Commercial", "frontier", 3.0, 15.0, "active"),
    ModelSpec("anthropic/claude-haiku-4.5", "Claude Haiku 4.5", "Anthropic", "proprietary", "Commercial", "fast", 1.0, 5.0, "active"),
    ModelSpec("openai/gpt-5.4", "GPT-5.4", "OpenAI", "proprietary", "Commercial", "frontier", 2.5, 15.0, "active"),
    ModelSpec("openai/gpt-5.4-mini", "GPT-5.4 Mini", "OpenAI", "proprietary", "Commercial", "fast", 0.75, 4.5, "active"),
    ModelSpec("deepseek/deepseek-v3.2", "DeepSeek V3.2", "DeepSeek", "open_weights", "MIT", "frontier", 0.27, 1.1, "active"),
    ModelSpec("deepseek/deepseek-r1", "DeepSeek R1", "DeepSeek", "open_weights", "MIT", "frontier", 0.55, 2.19, "active"),
    ModelSpec("qwen/qwen3-coder", "Qwen3-Coder", "Qwen", "open_weights", "Apache-2.0", "specialist", 0.30, 1.2, "active"),
    ModelSpec("meta-llama/llama-4-maverick", "Llama 4 Maverick", "Meta", "open_weights", "Llama-4", "specialist", 0.20, 0.8, "active"),
    # Historical / commercial-distinction entries retained with explicit status="unserved"
    ModelSpec("mistralai/devstral-medium", "Devstral Medium", "Mistral", "proprietary", "Commercial", "specialist", 0.40, 2.0, "unserved"),
    ModelSpec("google/gemini-2.5-pro", "Gemini 2.5 Pro", "Google", "proprietary", "Commercial", "frontier", 1.25, 10.0, "unserved"),
    ModelSpec("google/gemini-2.5-flash", "Gemini 2.5 Flash", "Google", "proprietary", "Commercial", "fast", 0.15, 0.6, "unserved"),
    ModelSpec("moonshotai/kimi-k2", "Kimi K2", "Moonshot", "open_weights", "Modified-MIT", "frontier", 0.60, 2.5, "unserved"),
    ModelSpec("z-ai/glm-4.5", "GLM-4.5", "Zhipu", "open_weights", "MIT", "specialist", 0.45, 1.8, "unserved"),
)

_BY_ID: dict[str, ModelSpec] = {m.model_id: m for m in MODEL_REGISTRY}
_BY_NAME: dict[str, ModelSpec] = {m.display_name.lower(): m for m in MODEL_REGISTRY}


def active_models(*, open_weights_only: bool = False) -> list[ModelSpec]:
    """Return currently active canonical models (excluding unserved/historical entries)."""
    return [
        m
        for m in MODEL_REGISTRY
        if m.status == "active" and (not open_weights_only or m.weight_class == "open_weights")
    ]


def normalize_same_model_id(model_id: str) -> str:
    """Apply explicit reviewed same-model punctuation normalization (zero cross-version mapping)."""
    cleaned = (model_id or "").strip()
    return SAME_MODEL_NORMALIZATION.get(cleaned, cleaned)


@dataclass(frozen=True, slots=True)
class LegModelIdentity:
    requested_model: str
    resolved_model: str
    returned_model: str | None
    driver: str
    identity_verified: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_model": self.requested_model,
            "resolved_model": self.resolved_model,
            "returned_model": self.returned_model,
            "driver": self.driver,
            "identity_verified": self.identity_verified,
        }


def resolve_model(model_ref: str, *, allow_unregistered_provider_slug: bool = False) -> ModelSpec:
    """Resolve an exact canonical model ID or display name. Never silently maps across versions."""
    cleaned = (model_ref or "").strip()
    if not cleaned:
        raise ValueError("Model reference cannot be empty.")
    normalized = normalize_same_model_id(cleaned)
    if normalized in _BY_ID:
        return _BY_ID[normalized]
    if cleaned.lower() in _BY_NAME:
        return _BY_NAME[cleaned.lower()]
    if allow_unregistered_provider_slug and "/" in normalized and len(normalized.split("/")) == 2:
        lab = normalized.split("/", 1)[0]
        return ModelSpec(
            model_id=normalized,
            display_name=normalized,
            lab_family=lab,
            weight_class="unknown",
            license_tier="Unknown",
            capability_tier="specialist",
            input_usd_per_1m=1.0,
            output_usd_per_1m=4.0,
            status="active",
            pricing_known=False,
        )
    raise ValueError(
        f"Unknown model {cleaned!r}. Cross-version silent aliasing is forbidden; "
        "use an exact canonical `provider/model` ID from `relaybench models`."
    )


def opaque_model_spec(model: str) -> ModelSpec:
    """Represent a harness- or server-native ID without catalog aliasing or pricing."""
    if not model.strip():
        raise ValueError("Expected an exact model ID.")
    return ModelSpec(
        model_id=model, display_name=model, lab_family="unknown", weight_class="unknown",
        license_tier="Unknown", capability_tier="specialist", input_usd_per_1m=0,
        output_usd_per_1m=0, pricing_known=False,
    )


def verify_leg_identity(
    *,
    requested_model: str,
    resolved_model: str,
    returned_model: str | None,
    driver: str,
    exact_model_id: bool = False,
) -> LegModelIdentity:
    """Confirm that the provider's returned model matches the resolved canonical model."""
    if driver == "openai-compat" or exact_model_id:
        return LegModelIdentity(
            requested_model, resolved_model, returned_model, driver,
            bool(returned_model and requested_model == resolved_model == returned_model),
        )
    canonical_resolved = normalize_same_model_id(resolved_model)
    if driver in {"oracle", "nop"}:
        # Calibration drivers do not invoke a live LLM provider; identity_verified stays False.
        return LegModelIdentity(
            requested_model=requested_model,
            resolved_model=canonical_resolved,
            returned_model=None,
            driver=driver,
            identity_verified=False,
        )
    ret = (returned_model or "").strip() or None
    verified = bool(ret and normalize_same_model_id(ret) == canonical_resolved)
    return LegModelIdentity(
        requested_model=requested_model,
        resolved_model=canonical_resolved,
        returned_model=ret,
        driver=driver,
        identity_verified=verified,
    )


def classify_chain(model_refs: Sequence[str]) -> dict[str, Any]:
    """Classify a model chain by canonical identities, lab diversity, and weight profile."""
    specs = [resolve_model(ref, allow_unregistered_provider_slug=True) for ref in model_refs]
    return classify_specs(specs)


def classify_specs(specs: Sequence[ModelSpec]) -> dict[str, Any]:
    """Classify already resolved models without reinterpreting server-local IDs."""
    canonical_ids = [s.model_id for s in specs]
    labs = sorted({s.lab_family for s in specs})
    weights = {s.weight_class for s in specs}
    if weights == {"open_weights"}:
        weight_profile = "all_open_weights"
    elif weights == {"proprietary"}:
        weight_profile = "all_proprietary"
    elif "open_weights" in weights and "proprietary" in weights:
        weight_profile = "hybrid"
    else:
        weight_profile = "mixed_unknown"
    return {
        "canonical_chain": canonical_ids,
        "unique_models": len(set(canonical_ids)),
        "unique_labs": len(labs),
        "labs": labs,
        "is_cross_model": len(set(canonical_ids)) > 1,
        "is_cross_lab": len(labs) > 1,
        "weight_profile": weight_profile,
    }
