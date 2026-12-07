"""Canonical OpenSearch schema for the models index — single source of truth.

This module is intentionally **dependency-free** (stdlib only, no AWS/OpenSearch
imports) so BOTH consumers can load it:

- **Backend runtime** (``models_search_indexer/handler.py``): document shaping
  shares the same field vocabulary this mapping declares.
- **CDK synth** (``infra/constants/_services/opensearch.py`` loads this file by
  path with ``importlib``): the SearchPlatform provisioner registers the same
  template and creates the same index at deploy time.

Without an explicit mapping the ``models-0001`` index was dynamic-mapped, which
made ``id`` an analyzed ``text`` field — the search client's ``id: asc``
tie-break sort then 400s on every query, so the API silently fell back to an
unfiltered DynamoDB list and "search" never actually searched.

Schema rules:
- IDs, facets, statuses, modalities → ``keyword`` (exact term filters + sorts).
- Human-searchable prose (``name``, ``description``) → ``text`` (+ ``.keyword``
  sub-field on ``name`` for exact sort).
- Timestamps → ``date`` (writers produce ISO 8601 strings).
- ``DYNAMIC_TEMPLATES`` maps any future, not-yet-mapped string field to
  ``keyword`` — a backstop so a forgotten field degrades to "exact-match only",
  never to "term filters silently match nothing".

The index holds TWO document shapes discriminated by ``entity_type``:
``alias`` (curated named references) and ``provider_model`` (raw synced
catalog). Queries MUST filter on ``entity_type`` so the shapes never bleed
into each other's result lists.

"""

from __future__ import annotations

from typing import Any

INDEX_MODELS = "models-0001"
TEMPLATE_MODELS = "models-template"

# Backstop for fields added to documents before they're added to `properties`:
# strings become keyword (term-filterable), never analyzed text.
DYNAMIC_TEMPLATES: list[dict[str, Any]] = [
    {
        "strings_as_keyword": {
            "match_mapping_type": "string",
            "mapping": {"type": "keyword"},
        }
    }
]

MODELS_MAPPING: dict[str, Any] = {
    "mappings": {
        "dynamic_templates": DYNAMIC_TEMPLATES,
        "properties": {
            # ── Shared discriminator + identity ────────────────────────
            "tenant_id": {"type": "keyword"},
            "entity_type": {"type": "keyword"},  # 'alias' | 'provider_model'
            "id": {"type": "keyword"},
            "name": {
                "type": "text",
                "fields": {"keyword": {"type": "keyword", "ignore_above": 256}},
            },
            "description": {"type": "text"},
            "status": {"type": "keyword"},
            "capabilities": {"type": "keyword"},
            "tags": {"type": "keyword"},
            "created_by": {"type": "keyword"},
            "created_at": {"type": "date"},
            "updated_at": {"type": "date"},
            "version": {"type": "integer"},
            # ── Alias-specific ─────────────────────────────────────────
            "enabled": {"type": "boolean"},
            "route_count": {"type": "integer"},
            "is_default": {"type": "boolean"},
            # ── Provider-model-specific ────────────────────────────────
            "provider_id": {"type": "keyword"},
            "provider_model_id": {"type": "keyword"},
            "provider_name": {"type": "keyword"},
            "region": {"type": "keyword"},
            # Lowercased at index time so bedrock's "TEXT" and fal's "text"
            # land on one facet value.
            "input_modalities": {"type": "keyword"},
            "output_modalities": {"type": "keyword"},
            "inference_types": {"type": "keyword"},
            "streaming": {"type": "boolean"},
            # Filterable so a tenant that disallows training-eligible models can be
            # shown a catalog matching what its policy will actually permit.
            "trains_on_input": {"type": "boolean"},
            # Why the integration cannot invoke the model; absent/null when it can.
            "unsupported_reason": {"type": "keyword"},
            # Provider entitlement: 'enabled' | 'request_access'. The indexer always
            # writes one ('enabled' when the row carries none).
            "access": {"type": "keyword"},
            # Provider-published details (AudioShake). Facets and display values,
            # never searched as prose, so keyword; the two numbers are fractional
            # (0.1 credits per minute) and only ever compared, so float.
            "category": {"type": "keyword"},
            "credits_per_minute": {"type": "float"},
            "max_duration_seconds": {"type": "float"},
            "output_formats": {"type": "keyword"},
            "supported_languages": {"type": "keyword"},
            # Hugging Face row spec (runtime-models-huggingface 2.2/2.7).
            "hf_repo": {"type": "keyword"},
            "hf_downstream": {"type": "keyword"},
            "hf_mapped_id": {"type": "keyword"},
            "hf_task": {"type": "keyword"},
            "hf_trust": {"type": "keyword"},
            "hf_license": {"type": "keyword"},
            "last_synced_at": {"type": "date"},
        },
    },
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 0,
    },
}


def index_template_body(index_name: str, mapping: dict[str, Any]) -> dict[str, Any]:
    """Composable index-template body for the index's explicit mapping.

    Applied on ANY index creation matching the pattern — including OpenSearch
    auto-create from a plain document write, which would otherwise dynamic-map
    every field.
    """
    return {
        "index_patterns": [index_name, f"{index_name}-*"],
        "template": {
            "mappings": mapping["mappings"],
            "settings": mapping["settings"],
        },
        "priority": 100,
    }
