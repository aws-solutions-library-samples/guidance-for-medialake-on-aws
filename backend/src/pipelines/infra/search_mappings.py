"""Canonical OpenSearch schemas for the pipeline indexes — single source of truth.

This module is intentionally **dependency-free** (stdlib only, no AWS/OpenSearch
imports) so BOTH consumers can load it:

- **Backend runtime** (``infra.search_client`` in the domain layer): index
  creation, ``put_mapping`` convergence, template PUTs, and the
  ``{"action": "reindex"}`` self-heal in the search indexers.
- **CDK synth** (``infra/constants/_services/opensearch.py`` loads this file by
  path with ``importlib``): the SearchPlatform provisioner registers the same
  templates and creates the same indexes at deploy time.

One definition means the deploy-time schema and the runtime schema can never
drift apart. When they do drift, bare provisioner-created indexes are
dynamic-mapped by the first document write, which silently breaks every
bare-field term filter.

Schema rules:
- IDs, slugs, facets, statuses → ``keyword`` (exact term filters + sorts).
- Human-searchable prose → ``text`` (+ ``.keyword`` sub-field only where an
  exact sort on the same field is needed, e.g. ``name``).
- Timestamps → ``date``; ISO 8601 strings are what the writers produce.
- ``DYNAMIC_TEMPLATES`` maps any **future, not-yet-mapped string field** to
  ``keyword`` instead of analyzed ``text`` — a backstop so forgetting to add a
  field here degrades to "exact-match only", never to "term filters silently
  match nothing". Add new full-text fields to ``properties`` explicitly.

"""

from __future__ import annotations

from typing import Any

INDEX_PIPELINES = "ml-pipelines"

TEMPLATE_PIPELINES = f"{INDEX_PIPELINES}-template"

# NOTE: the legacy ml-pipeline-executions index/template/mapping are DELETED
# Execution search reads the Playback state alias;
# state/event schemas live in infra/playback_mappings.py.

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

PIPELINES_MAPPING: dict[str, Any] = {
    "mappings": {
        "dynamic_templates": DYNAMIC_TEMPLATES,
        "properties": {
            "pipeline_id": {"type": "keyword"},
            "tenant_id": {"type": "keyword"},
            "name": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
            # Every display name the pipeline has had (name history), so a search
            # by a past name still finds it after a rename.
            "previous_names": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
            "description": {"type": "text"},
            "status": {"type": "keyword"},
            "active": {"type": "boolean"},
            "created_by": {"type": "keyword"},
            "team_id": {"type": "keyword"},
            "project_id": {"type": "keyword"},
            "owner_id": {"type": "keyword"},
            "tags": {"type": "keyword"},
            "node_count": {"type": "integer"},
            "trigger_count": {"type": "integer"},
            # The trigger node types a pipeline actually contains, e.g.
            # ["connector-ingest-trigger", "schedule-trigger"]. `keyword` handles
            # an array natively (no `nested` needed) and stays term-filterable, so
            # a "show me every scheduled pipeline" filter is a plain term query.
            "trigger_types": {"type": "keyword"},
            # The `nodeType@version` pairs a pipeline pins, e.g.
            # ["transcribe@1.0.0", "summarize@2.1.0"]. Indexed so the pipelines
            # list can answer "does this pipeline have a node update available"
            # from the list document alone — the full `configuration` is far too
            # heavy for a list payload, and one request per row is worse. Same
            # `keyword`-array shape and the same must-degrade-to-empty contract as
            # `trigger_types`.
            "node_versions": {"type": "keyword"},
            # The presets a pipeline's nodes were configured from, as
            # ``presetId@origin`` pairs (preset lineage). Indexed so "which
            # pipelines use this preset?" is a term query on the list index rather
            # than a read of every pipeline's `configuration`. Origin is part of
            # the value because a preset id is unique only within an origin — a
            # tenant copy shares its id with the system preset it came from.
            "uses_presets": {"type": "keyword"},
            "current_version": {"type": "integer"},
            "source_template_id": {"type": "keyword"},
            "created_at": {"type": "date"},
            "updated_at": {"type": "date"},
        },
    },
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 0,
    },
}


def index_template_body(index_name: str, mapping: dict[str, Any]) -> dict[str, Any]:
    """Composable index-template body for an index's explicit mapping.

    Applied on ANY index creation matching the pattern — including OpenSearch
    auto-create from a plain document write (e.g. a warm Lambda container
    writing right after the index was deleted), which would otherwise
    dynamic-map every field.
    """
    return {
        # Match the exact index plus any future suffixed variants. The two
        # pipeline patterns cannot collide ("ml-pipelines*" does not match
        # "ml-pipeline-executions"), so a shared priority is safe.
        "index_patterns": [index_name, f"{index_name}-*"],
        "template": {
            "mappings": mapping["mappings"],
            "settings": mapping["settings"],
        },
        "priority": 100,
    }
