"""``generated_by`` — prompt/model attribution on a metadata version row."""

from __future__ import annotations

from shared_utilities.generation_attribution import (
    normalize_generated_by as _normalize_generated_by,
)


def test_normalizes_camel_or_snake_and_drops_unknown_keys():
    raw = {
        "promptId": "product-shot-description",
        "prompt_version": "3",
        "providerId": "bedrock",
        "modelId": "anthropic.claude-3-haiku",
        "enforcementMode": "native_structured_output",
        "smuggled": {"x": 1},
        "promptAlias": "",
    }
    assert _normalize_generated_by(raw) == {
        "prompt_id": "product-shot-description",
        "prompt_version": 3,
        "provider_id": "bedrock",
        "model_id": "anthropic.claude-3-haiku",
        "enforcement_mode": "native_structured_output",
    }
