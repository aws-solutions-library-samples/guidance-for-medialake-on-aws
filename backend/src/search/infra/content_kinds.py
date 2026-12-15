"""Where each search channel reads: one document kind of the tenant's content index.

A search profile's channel names what it retrieves with a ``projection`` id, and the id IS
the document kind (``shared_utilities.content_indexes.DocumentKind``). A kind belongs to one
family's per-tenant index:

==========  ==========  =====================
channel id  family      read alias
==========  ==========  =====================
``asset``   assets      ``assets_{t}_read``
``segment`` assets      ``segments_{t}_read``
``entity``  entities    ``entities_{t}_read``
==========  ==========  =====================

Every read goes through ``shared_utilities.content_indexes``, which adds the ``tenant_id``
and ``document_kind`` filters, so an asset channel never sees the segment documents that
share ``assets_{t}``.

The top-level fields each kind maps come from the content-index baselines
(``contracts/indexes/{family}.baseline.json``). This package carries a byte-identical copy
under ``baselines/`` because a Lambda bundle cannot reach ``contracts/``; a test holds them
equal.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from shared_utilities import content_indexes
from shared_utilities.content_indexes import DocumentKind, Family

__all__ = [
    "DOCUMENT_KINDS",
    "PROJECTION_ASSET",
    "PROJECTION_ENTITY",
    "PROJECTION_FOR_KIND",
    "PROJECTION_IDS",
    "PROJECTION_SEGMENT",
    "document_id_of",
    "index_doc_id",
    "kind_of",
    "projected_fields",
    "projection_of_index",
    "read_index",
]

#: Literals, not ``DocumentKind.X.value``: Config cannot import this module and compares the
#: ids as source text (``test_search_profile_routes_contract``). A test pins them to the kinds.
PROJECTION_ASSET = "asset"
PROJECTION_SEGMENT = "segment"
PROJECTION_ENTITY = "entity"

#: Every queryable channel id, in stable order (fusion tie-breaks on it).
PROJECTION_IDS: tuple[str, ...] = (PROJECTION_ASSET, PROJECTION_SEGMENT, PROJECTION_ENTITY)

#: The document kinds the query path can return.
DOCUMENT_KINDS: tuple[str, ...] = (
    DocumentKind.ASSET.value,
    DocumentKind.SEGMENT.value,
    DocumentKind.ENTITY.value,
)

#: Which channel id reads each kind. One-to-one.
PROJECTION_FOR_KIND: dict[str, str] = {
    DocumentKind.ASSET.value: PROJECTION_ASSET,
    DocumentKind.SEGMENT.value: PROJECTION_SEGMENT,
    DocumentKind.ENTITY.value: PROJECTION_ENTITY,
}

_TARGETS: dict[str, tuple[Family, DocumentKind]] = {
    PROJECTION_ASSET: (Family.ASSETS, DocumentKind.ASSET),
    PROJECTION_SEGMENT: (Family.ASSETS, DocumentKind.SEGMENT),
    PROJECTION_ENTITY: (Family.ENTITIES, DocumentKind.ENTITY),
}

_BASELINE_DIR = Path(__file__).resolve().parent / "baselines"


def kind_of(projection: str) -> tuple[Family, DocumentKind]:
    """``(family, kind)`` a channel id reads.

    Raises:
        KeyError: not a channel id.
    """
    return _TARGETS[projection]


def read_index(projection: str, tenant_id: str) -> str:
    """The tenant's read alias for a channel id, such as ``segments_default_read``."""
    family, kind = kind_of(projection)
    return content_indexes.read_alias(family, tenant_id, kind)


def projection_of_index(index: str) -> str | None:
    """The channel id a read alias belongs to, or ``None`` for any other name."""
    parsed = content_indexes.parse_name(index)
    if parsed is None:
        return None
    if parsed.kind is DocumentKind.SEGMENT:
        return PROJECTION_SEGMENT
    return {Family.ASSETS: PROJECTION_ASSET, Family.ENTITIES: PROJECTION_ENTITY}.get(parsed.family)


@cache
def baseline_properties(projection: str) -> dict[str, Any]:
    """The top-level mapping properties of a channel's kind in the baseline (do not mutate)."""
    family, kind = kind_of(projection)
    with (_BASELINE_DIR / f"{family.value}.baseline.json").open(encoding="utf-8") as handle:
        document = json.load(handle)
    mappings = (document["kinds"].get(kind.value) or {}).get("mappings") or {}
    return dict(mappings.get("properties") or {})


@cache
def baseline_settings(projection: str) -> dict[str, Any]:
    """The index settings of a channel's kind in the baseline (do not mutate)."""
    family, kind = kind_of(projection)
    with (_BASELINE_DIR / f"{family.value}.baseline.json").open(encoding="utf-8") as handle:
        document = json.load(handle)
    return dict((document["kinds"].get(kind.value) or {}).get("settings") or {})


@cache
def projected_fields(projection: str) -> frozenset[str]:
    """The top-level fields a channel's kind maps in the baseline."""
    return frozenset(baseline_properties(projection))


def index_doc_id(tenant_id: str, document_id: str) -> str:
    """The OpenSearch ``_id`` of an asset or entity document: ``{tenant_id}:{document_id}``.

    The asset and entity indexers write each document under this id (``_doc_id`` in
    ``assets/workers/index_assets/search_gateway.py`` and
    ``entities/workers/index_entities/search_gateway.py``) and copy it into the body as
    ``doc_id``. Document events and saved-match events carry the bare asset or entity id.
    """
    return f"{tenant_id}:{document_id}"


def document_id_of(tenant_id: str, doc_id: str) -> str:
    """The bare asset or entity id behind an index ``doc_id`` (the inverse of :func:`index_doc_id`).

    A value without the tenant prefix is returned unchanged.
    """
    prefix = f"{tenant_id}:"
    return doc_id[len(prefix) :] if doc_id.startswith(prefix) else doc_id
