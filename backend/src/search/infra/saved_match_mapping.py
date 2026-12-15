"""The mapping and the name of the saved-match percolator index. Pure: no OpenSearch calls.

Split from ``saved_match_index`` because this module reads the content-index baselines and the
tenant id grammar, and the module that calls OpenSearch must not look like a caller of a content
index family (``tests/guardrails/test_content_index_guard.py``): the percolator index is Search's
own and is not one.

``saved-matches_{tenant}`` holds one document per saved match. Its mapping is the union of the
``asset`` kind of the assets baseline and the ``entity`` kind of the entities baseline plus the
percolator fields, with the same analysis settings. A stored query must name fields the index
maps, and a percolated document must use the same names and types, so the union lets one index
hold rules for both targets. Block metadata that Schema derives per tenant is not in the
baselines and not in the rule catalog, so no rule needs it.
"""

from __future__ import annotations

import hashlib
import json
from functools import cache
from typing import Any

from infra.content_kinds import (
    PROJECTION_ASSET,
    PROJECTION_ENTITY,
    baseline_properties,
    baseline_settings,
)

from shared_utilities.content_indexes import assert_tenant

__all__ = [
    "INDEX_PREFIX",
    "PERCOLATOR_FIELDS",
    "index_body",
    "index_name",
    "mapping_signature",
]

INDEX_PREFIX = "saved-matches_"

#: The fields Search adds to the union mapping. ``query`` is the percolator field.
PERCOLATOR_FIELDS: dict[str, dict[str, Any]] = {
    "query": {"type": "percolator"},
    "saved_match_id": {"type": "keyword"},
    "owner_ref": {"type": "keyword"},
    "saved_match_target": {"type": "keyword"},
    "saved_match_version": {"type": "long"},
    "registration_hash": {"type": "keyword"},
    "registered_at": {"type": "date"},
}


def index_name(tenant_id: str) -> str:
    """``saved-matches_{tenant}``, such as ``saved-matches_tnt_3f9c2a71b0d84e6a``."""
    return f"{INDEX_PREFIX}{assert_tenant(tenant_id)}"


def _merge(into: dict[str, Any], other: dict[str, Any], path: str) -> None:
    """Merge ``other``'s properties into ``into``; two different types for one path is an error."""
    for name, mapping in other.items():
        where = f"{path}{name}"
        if name not in into:
            into[name] = json.loads(json.dumps(mapping))
            continue
        current = into[name]
        if "properties" in current and "properties" in mapping:
            rest = {k: v for k, v in current.items() if k != "properties"}
            if rest != {k: v for k, v in mapping.items() if k != "properties"}:
                raise ValueError(f"The assets and entities baselines map {where!r} differently")
            _merge(current["properties"], mapping["properties"], f"{where}.")
        elif current != mapping:
            raise ValueError(f"The assets and entities baselines map {where!r} differently")


@cache
def _union_properties() -> dict[str, Any]:
    union: dict[str, Any] = {}
    for projection in (PROJECTION_ASSET, PROJECTION_ENTITY):
        _merge(union, baseline_properties(projection), "")
    clash = sorted(set(union) & set(PERCOLATOR_FIELDS))
    if clash:
        raise ValueError(f"Percolator fields clash with baseline fields: {clash}")
    return union


@cache
def _analysis() -> dict[str, Any]:
    asset = baseline_settings(PROJECTION_ASSET).get("analysis")
    entity = baseline_settings(PROJECTION_ENTITY).get("analysis")
    if asset != entity:
        raise ValueError("The assets and entities baselines declare different analysis settings")
    return asset or {}


def index_body() -> dict[str, Any]:
    """The create body: the shared analysis, and the union mapping plus the percolator fields."""
    return {
        "settings": {
            "number_of_shards": 1,
            "number_of_replicas": 1,
            "analysis": json.loads(json.dumps(_analysis())),
        },
        "mappings": {
            "dynamic": False,
            "properties": {**json.loads(json.dumps(_union_properties())), **PERCOLATOR_FIELDS},
        },
    }


@cache
def mapping_signature() -> str:
    """A hash of everything a stored query depends on besides the rule: mapping and analysis."""
    body = json.dumps(index_body(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()[:16]
