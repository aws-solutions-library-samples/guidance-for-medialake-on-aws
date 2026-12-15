"""The body each per-tenant content index is created with (design 7.6, 7.9).

The baselines are ``contracts/indexes/{family}.baseline.json``: each family's fixed document
mappings, one entry per document kind. This package carries a byte-identical copy under
``baselines/`` because a Lambda bundle cannot reach ``contracts/``; a test holds the two equal.

:func:`index_body` is the whole ``indices.create`` body. The reconciler creates the index in
one call with it before it reads any block mapping, so the index exists and accepts writes
while the schema API is down. Everything under ``metadata.{namespace}`` is applied later
with ``PUT _mapping`` from Schema's generated mappings.

Pure: no AWS imports. The JSON is read once per process.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy
from functools import cache
from pathlib import Path
from typing import Any

from shared_utilities.content_mapping import METADATA, Family, count_mapped_fields
from shared_utilities.tenant_index import AUTO_EXPAND_REPLICAS, PRIMARIES_PER_INDEX

__all__ = [
    "BASELINE_DIR",
    "BASELINE_REVISION",
    "TOTAL_FIELDS_LIMIT",
    "baseline",
    "baseline_field_count",
    "baseline_properties",
    "index_body",
]

BASELINE_DIR = Path(__file__).resolve().parent / "baselines"

#: Recorded on each ``CONTENTINDEX`` row. Bump it with a baseline change that must be
#: applied to live indexes; the deploy handler's fingerprint already re-runs on any edit.
BASELINE_REVISION = 1

#: ``index.mapping.total_fields.limit`` of every family index (design 7.6).
TOTAL_FIELDS_LIMIT = 12000

_KEYWORD: dict[str, Any] = {"type": "keyword"}

#: Settings owned by this module, never by a baseline file: the replica policy, the shard
#: count and the field limit are capacity decisions (design 7.6), so a baseline edit
#: cannot change them by accident.
_OWNED_SETTINGS = {"number_of_replicas", "number_of_shards", "auto_expand_replicas"}


@cache
def baseline(family: Family | str) -> Mapping[str, Any]:
    """The parsed baseline file of ``family``."""
    family = Family(family)
    with (BASELINE_DIR / f"{family.value}.baseline.json").open(encoding="utf-8") as handle:
        document = json.load(handle)
    if document.get("family") != family.value:
        raise ValueError(f"{family.value}.baseline.json declares family {document.get('family')!r}")
    return document


def _merge(target: dict[str, Any], source: Mapping[str, Any]) -> None:
    """Union two ``properties`` blocks. A shared object (``metadata``) merges recursively."""
    for name, value in source.items():
        if name not in target:
            target[name] = deepcopy(value)
        elif isinstance(value, Mapping) and "properties" in value:
            _merge(target[name].setdefault("properties", {}), value["properties"])


def baseline_properties(family: Family | str) -> dict[str, Any]:
    """Every kind's baseline properties in one block, with the fields every document carries.

    The kinds of a family share one physical index, so their properties are unioned.
    ``tenant_id`` is on every document; ``document_kind`` on every assets and entities
    document; ``metadata`` is the root every block path is mapped under.
    """
    family = Family(family)
    properties: dict[str, Any] = {}
    for kind in baseline(family)["kinds"].values():
        _merge(properties, kind["mappings"].get("properties", {}))
    properties.setdefault("tenant_id", dict(_KEYWORD))
    if family is not Family.VECTORS:
        properties.setdefault("document_kind", dict(_KEYWORD))
        properties.setdefault(METADATA, {"type": "object", "dynamic": False, "properties": {}})
    return properties


def _settings(family: Family) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    for kind in baseline(family)["kinds"].values():
        for key, value in (kind.get("settings") or {}).items():
            if key not in _OWNED_SETTINGS:
                settings.setdefault(key, deepcopy(value))
    settings["index.mapping.total_fields.limit"] = TOTAL_FIELDS_LIMIT
    settings["number_of_shards"] = PRIMARIES_PER_INDEX
    settings["auto_expand_replicas"] = AUTO_EXPAND_REPLICAS
    return settings


def index_body(family: Family | str) -> dict[str, Any]:
    """The ``indices.create`` body of ``{family}_{t}_r001``: settings and baseline mappings.

    No aliases: ``content_indexes.create_index`` adds them, and refuses a body that names
    any.
    """
    family = Family(family)
    mappings: dict[str, Any] = {"dynamic": False, "properties": baseline_properties(family)}
    for kind in baseline(family)["kinds"].values():
        templates = kind["mappings"].get("dynamic_templates")
        if templates:
            mappings.setdefault("dynamic_templates", deepcopy(templates))
    return {"settings": _settings(family), "mappings": mappings}


def baseline_field_count(family: Family | str) -> int:
    """The total-fields count of the baseline, as OpenSearch charges it."""
    return count_mapped_fields(baseline_properties(family))
