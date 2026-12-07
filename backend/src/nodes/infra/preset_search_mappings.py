"""Canonical OpenSearch schema for the node-preset index — single source of truth.

Intentionally **dependency-free** (stdlib only, no AWS/OpenSearch imports) so every
consumer can load it: the runtime gateway, the stream indexer's cold-start
convergence, and the reindex self-heal.

WHY THE INDEX IS CALLED ``nodes-presets``
-----------------------------------------
The nodes FGAC category already grants ``["nodes", "nodes-*"]`` with
``create_index``/``manage``/``write``/``read`` (``infra/stacks/data_plane_stack.py``
— ``OpenSearchCategory(name=CATEGORY_NODES, ...)``). ``nodes-presets`` matches
``nodes-*``, so it needs **no** new category, role, or IAM change. A
``node_presets`` spelling (underscore) would not match and would.

Presets live in their own index rather than as a discriminated doc type inside
``nodes`` so preset mappings and relevance cannot distort node-palette search —
the two are queried by different surfaces with different scoring needs.

WHY ``configuration`` IS NOT INDEXED
------------------------------------
A preset's ``configuration`` is opaque user data keyed by the target node's
manifest field names, so its key space is unbounded and differs per node type.
Indexing it would either explode the mapping (a new field per node's schema) or,
under ``dynamic: strict``, make every write fail. ``enabled: false`` keeps it in
``_source`` — so a search hit can still return the full preset — while indexing
nothing. Nothing searches inside a preset body; callers search its NAME.

TENANCY
-------
``owner_tenant_id`` is set only for ``origin=tenant``; system/platform presets have
none, which is what makes the shared catalog visible to every tenant. The mandatory
read predicate is therefore
``owner_tenant_id = {caller} OR origin IN (system, platform)`` — built centrally in
``preset_search_gateway`` (never per route), because presets are the first entity
whose one query spans a tenant partition AND a shared one.

"""

from __future__ import annotations

from typing import Any

INDEX_PRESETS = "nodes-presets"

TEMPLATE_PRESETS = f"{INDEX_PRESETS}-template"

#: Backstop for fields added to documents before they are added to ``properties``:
#: strings become ``keyword`` (term-filterable), never analyzed ``text``. Forgetting
#: to declare a field degrades to "exact-match only", never to "term filters
#: silently match nothing".
DYNAMIC_TEMPLATES: list[dict[str, Any]] = [
    {
        "strings_as_keyword": {
            "match_mapping_type": "string",
            "mapping": {"type": "keyword", "ignore_above": 1024},
        }
    }
]

PRESETS_MAPPING: dict[str, Any] = {
    "mappings": {
        "dynamic_templates": DYNAMIC_TEMPLATES,
        "properties": {
            # ``{pk}#{sk}`` — the DynamoDB identity, and the document _id. Also the
            # UNIQUE final sort clause: `preset_id` alone is not unique (the same
            # preset id legitimately ships on several node types), so paging on it
            # would duplicate or skip rows at a page boundary.
            "doc_key": {"type": "keyword"},
            # Identity
            "preset_id": {"type": "keyword"},
            "node_id": {"type": "keyword"},
            # Human-searchable, with a keyword sub-field because the library sorts
            # alphabetically by name.
            "name": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
            "description": {"type": "text"},
            "icon": {"type": "keyword"},
            # Scope + visibility
            "origin": {"type": "keyword"},
            "owner_tenant_id": {"type": "keyword"},
            "tags": {"type": "keyword"},
            # Applicability
            "node_version_range": {"type": "keyword"},
            "target_node_version": {"type": "keyword"},
            # Lifecycle
            "partial": {"type": "boolean"},
            "revision": {"type": "integer"},
            "latest_version": {"type": "keyword"},
            "deprecated": {"type": "boolean"},
            "deleted": {"type": "boolean"},
            "deleted_at": {"type": "date"},
            "copied_from": {
                "properties": {
                    "origin": {"type": "keyword"},
                    "preset_id": {"type": "keyword"},
                    "version": {"type": "keyword"},
                }
            },
            # Provenance
            "created_by": {"type": "keyword"},
            "created_at": {"type": "date"},
            "updated_at": {"type": "date"},
            # Opaque user data — stored, never indexed. See the module note.
            "configuration": {"type": "object", "enabled": False},
            # Display text by locale: served, never searched (search is English).
            "translations": {"type": "object", "enabled": False},
        },
    },
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 1,
        "index.refresh_interval": "1s",
    },
}


def index_template_body(index_name: str = INDEX_PRESETS) -> dict[str, Any]:
    """Composable index-template body for the preset mapping.

    Applied on ANY index creation matching the pattern — including OpenSearch
    auto-create from a plain document write (a warm Lambda container writing right
    after the index was deleted), which would otherwise dynamic-map every field.
    """
    return {
        "index_patterns": [index_name, f"{index_name}-*"],
        "template": {
            "mappings": PRESETS_MAPPING["mappings"],
            "settings": PRESETS_MAPPING["settings"],
        },
        "priority": 100,
    }


def preset_doc_key(pk: str, sk: str) -> str:
    """Stable, unique document id for a preset pointer row.

    Built from the DynamoDB keys because that IS the identity: the same
    ``(node_id, preset_id)`` can exist once in the shared ``SYSTEM#NODES``
    partition and once per tenant, so anything narrower would collapse a tenant's
    preset and the system preset it was copied from into one document.

    Derivable identically from a stream record's ``Keys`` and from a table scan, so
    the indexer and the reindex agree without a lookup.
    """
    return f"{pk}#{sk}"
