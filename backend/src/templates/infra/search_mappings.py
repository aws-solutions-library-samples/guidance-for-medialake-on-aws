"""Canonical OpenSearch schema for the ``ml-templates`` index — single source of truth.

This module is intentionally **dependency-free** (stdlib only, no AWS/OpenSearch
imports) so BOTH consumers can load it:

- **Backend runtime** (``infra.search_gateway``): index creation in
  ``ensure_index``, the drift check, and the ``{"action": "reproject"}``
  drop-and-rebuild in the projector.
- **CDK synth** (``infra/constants/_services/opensearch.py`` loads this file by
  path with ``importlib``): the SearchPlatform provisioner registers the same
  template and creates/converges the same index at deploy time.

One definition means the deploy-time schema and the runtime schema can never
drift apart. The failure this prevents: the
provisioner created ``ml-templates`` from a bare ``{"name": ...}`` entry —
dynamic-mapped — the first browse doc text-mapped ``doc_type``/``category``/
``required_integrations``, every facet aggregation 400ed, and the catalog served
its degraded DynamoDB fallback permanently. ``ensure_index`` could not repair it:
the index existed, so it returned early, and a mapping is immutable in place.
The same sequence had already burned pipelines and models — see their
``search_mappings`` modules, which this mirrors.

Schema rules (why ``dynamic`` is ``"false"``, not a keyword backstop):

Every field the catalog compilers aggregate, filter or sort on must be
``keyword`` (or ``date``) — under dynamic mapping a string lands as ``text`` and
the first real catalog query dies with ``search_phase_execution_exception``
("text fields are not optimised for ... aggregations and sorting"). ``dynamic:
"false"`` keeps an unmapped new doc field render-able (it stays in ``_source``)
while making "searchable" a deliberate, single-file change — the same closed-set
rule the facet axes follow.

Degraded listing is for outages, not permanence.
"""

from __future__ import annotations

from typing import Any

INDEX_TEMPLATES = "ml-templates"

TEMPLATE_TEMPLATES = f"{INDEX_TEMPLATES}-template"

_KEYWORD = {"type": "keyword"}

#: The explicit index body — dynamic mapping is OFF (see module docstring).
TEMPLATES_MAPPING: dict[str, Any] = {
    "settings": {"index": {"number_of_shards": 1, "number_of_replicas": 1}},
    "mappings": {
        "dynamic": "false",
        "properties": {
            # Identity + governance + facet axes — exact-match semantics.
            "doc_type": _KEYWORD,
            "package_id": _KEYWORD,
            "standalone_resource_id": _KEYWORD,
            "template_id": _KEYWORD,
            "tenant_id": _KEYWORD,
            "scope": _KEYWORD,
            "origin": _KEYWORD,
            "kind": _KEYWORD,
            "resource_kind": _KEYWORD,
            "resource_kinds": _KEYWORD,
            "domain": _KEYWORD,
            "category": _KEYWORD,
            # Tags are short user-authored tokens matched whole (facet + filter);
            # prose search is served by name/description/search_text.
            "tags": _KEYWORD,
            "publication_state": _KEYWORD,
            "availability_state": _KEYWORD,
            "tenant_availability_mode": _KEYWORD,
            "allow_tenant_ids": _KEYWORD,
            "deny_tenant_ids": _KEYWORD,
            "required_integrations": _KEYWORD,
            "required_variables": _KEYWORD,
            "allowed_regions": _KEYWORD,
            "latest_release_version": _KEYWORD,
            "current_version": _KEYWORD,
            # The `version` column sort's shadow field: zero-padded numeric
            # segments (`00001.00010.00000`) so keyword ordering agrees with
            # SemVer ordering — a raw version keyword puts 1.10.0 before 1.9.0.
            # Stamped by `browse_docs.version_sort_key` on every doc type.
            "version_sort": _KEYWORD,
            # Free text, with the keyword subfield the name sort reads.
            "name": {
                "type": "text",
                "fields": {"keyword": {"type": "keyword", "ignore_above": 256}},
            },
            "description": {"type": "text"},
            "search_text": {"type": "text"},
            # The `recent` sort's field (docs may not carry it yet; the sort
            # clause declares `unmapped_type` for exactly that reason).
            "released_at": {"type": "date"},
            # Render-only payload — stored, never indexed.
            "resource_counts": {"type": "object", "enabled": False},
        },
    },
}


def index_template_body(index_name: str, mapping: dict[str, Any]) -> dict[str, Any]:
    """Composable index-template body for the index's explicit mapping.

    Applied on ANY index creation matching the pattern — including OpenSearch
    auto-create from a plain document write (e.g. a warm projector container
    writing right after a reprojection's drop), which would otherwise
    dynamic-map every field.
    """
    return {
        "index_patterns": [index_name, f"{index_name}-*"],
        "template": {
            "mappings": mapping["mappings"],
            "settings": mapping["settings"],
        },
        "priority": 100,
    }
