"""Canonical OpenSearch schemas for the Playback surfaces — single source of truth.

Playback state and event index mappings. Like ``search_mappings.py``
this module is **dependency-free** (stdlib only) so BOTH consumers load it:

- **Backend runtime**: the stream dispatcher (state projection), the event
  projection writer, and the Playback query surfaces.
- **CDK synth** (``infra/constants/_services/opensearch.py`` loads this file
  by path): the SearchPlatform provisioner registers the same templates, ISM
  policy, and alias pairs at deploy time.

Both mappings are ``dynamic: strict`` by design — an unknown field is a WRITE
FAILURE, never a silent dynamic mapping. Producers therefore build documents
through ``domain/playback_events.build_event_document`` (events) and the
dispatcher's registered projection fields (state), and this module is the one
place a new field is added (mapping + producer + reader move together).

Lifecycle: the event stream is an ISM-managed rollover stream —
rollover at 30 GiB / 7 days, hot/searchable 30 days, warm +60 days, deleted
after 90 days. The S3 journal (dedicated bucket) is the authoritative
longer-term archive; the state index mirrors the DynamoDB hot window through
archiver-controlled deletion. Readers must tolerate state-without-events and
events-without-state when the windows drift.
"""

from __future__ import annotations

from typing import Any

# ---------------------------------------------------------------------------
# Names (index targets)
# ---------------------------------------------------------------------------

STATE_INDEX = "ml-pipeline-execution-state-v1"
STATE_WRITE_ALIAS = "ml-pipeline-execution-state-write"
STATE_READ_ALIAS = "ml-pipeline-execution-state-read"
STATE_TEMPLATE = "ml-pipeline-execution-state-v1"
STATE_PATTERN = "ml-pipeline-execution-state*"

EVENTS_STREAM = "ml-pipeline-execution-events"
EVENTS_WRITE_ALIAS = "ml-pipeline-execution-events-write"
EVENTS_READ_ALIAS = "ml-pipeline-execution-events-read"
EVENTS_INITIAL_INDEX = "ml-pipeline-execution-events-000001"
EVENTS_TEMPLATE = "ml-pipeline-execution-events-v1"
EVENTS_ISM_POLICY = "ml-pipeline-execution-events-v1"
EVENTS_PATTERN = "ml-pipeline-execution-events-*"

#: S3 journal object layout. The journal lives in its OWN bucket with
#: an independent lifecycle — never the runtime-data bucket (whose 90-day
#: object expiry would silently eat the authoritative archive).
JOURNAL_EVENTS_PREFIX = "playback-events/"
JOURNAL_MANIFESTS_PREFIX = "playback-event-manifests/"

# ---------------------------------------------------------------------------
# State document mapping
# ---------------------------------------------------------------------------

STATE_MAPPING: dict[str, Any] = {
    "mappings": {
        "dynamic": "strict",
        "properties": {
            # Identity
            "tenant_id": {"type": "keyword"},
            "execution_id": {"type": "keyword"},
            "pipeline_id": {"type": "keyword"},
            # What the pipeline is across re-installs; the pipeline filter's axis.
            "pipeline_lineage_id": {"type": "keyword"},
            "pipeline_name": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
            "pipeline_version": {"type": "integer"},
            "sfn_version_arn": {"type": "keyword"},
            "sfn_alias_arn": {"type": "keyword"},
            "definition_source": {"type": "keyword"},  # published | draft
            "draft_id": {"type": "keyword"},
            "is_test": {"type": "boolean"},
            # Status taxonomies (closed sets — domain/playback_events.py)
            "status": {"type": "keyword"},
            "status_category": {"type": "keyword"},
            "error_category": {"type": "keyword"},
            "error_type": {"type": "keyword"},
            "error_message": {"type": "text"},
            "failed_state_name": {"type": "keyword"},
            # Causation
            "correlation_id": {"type": "keyword"},
            # Cause edge (news-persona decomposition, E-1). Correlation says which
            # story a run belongs to; these say what started it. cause_resolution is
            # derived, three-valued, and the ONLY basis on which a view draws an edge.
            "correlation_quality": {"type": "keyword"},
            "trigger_event_id": {"type": "keyword"},
            "trigger_detail_type": {"type": "keyword"},
            "cause_node_run_id": {"type": "keyword"},
            "cause_execution_id": {"type": "keyword"},
            "cause_resolution": {"type": "keyword"},  # resolved | unresolved | none
            "trigger_depth": {"type": "integer"},
            "parent_execution_id": {"type": "keyword"},
            "parent_pipeline_id": {"type": "keyword"},
            "root_execution_id": {"type": "keyword"},
            "root_resolution_status": {"type": "keyword"},  # resolved | degraded
            "re_driven_from": {"type": "keyword"},
            "run_group_id": {"type": "keyword"},
            # The Publish Event per Item step whose announcement started the run.
            "fan_out_group_id": {"type": "keyword"},
            # Name of the file the run worked on. `text` for the free-text search,
            # `.keyword` for the substring match a file name needs ("hap" finds
            # "hap.mov", which the standard analyzer keeps as one token).
            "subject_name": {
                "type": "text",
                "fields": {"keyword": {"type": "keyword", "ignore_above": 1024}},
            },
            "initiated_by": {"type": "keyword"},
            # Timing (precise provenance where available)
            "trigger_recorded_at": {"type": "date"},
            "start_time": {"type": "date"},
            "end_time": {"type": "date"},
            "duration_seconds": {"type": "long"},
            # Operational facets
            "trigger_source": {"type": "keyword"},
            "environment_slug": {"type": "keyword"},
            "environment_id": {"type": "keyword"},
            "involved_assets": {"type": "keyword"},
            # Projection bookkeeping
            "projection_revision": {"type": "long"},
            "calculation_version": {"type": "integer"},
            "projected_at": {"type": "date"},
            # Reconciler-owned coverage — registered from day one so
            # the reconciler's first patch is never a mapping rejection.
            "playback": {
                "properties": {
                    "coverage": {"type": "keyword"},  # complete | partial | none
                    "verified_at": {"type": "date"},
                    "verified_through_at": {"type": "date"},
                    "missing_event_count": {"type": "integer"},
                    "missing_sources": {"type": "keyword"},
                    "payload_inspection": {"type": "keyword"},
                    # Count of non-complete verdicts; the sweep retires a run at the cap.
                    "verify_attempts": {"type": "integer"},
                }
            },
        },
    },
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 1,
        "index.refresh_interval": "1s",
    },
}

# ---------------------------------------------------------------------------
# Event document mapping (grouped by field family)
# ---------------------------------------------------------------------------

EVENTS_MAPPING: dict[str, Any] = {
    "mappings": {
        "dynamic": "strict",
        "properties": {
            # Schema
            "schema_id": {"type": "keyword"},
            "schema_version": {"type": "integer"},
            "event_version": {"type": "integer"},
            # Identity
            "event_id": {"type": "keyword"},
            "event_type": {"type": "keyword"},
            "tenant_id": {"type": "keyword"},
            # Provenance
            "event_producer": {"type": "keyword"},
            "fact_origin": {"type": "keyword"},
            "source": {"type": "keyword"},
            "source_identity": {"type": "keyword"},
            "previous_source_event_id": {"type": "keyword"},
            "source_record_type": {"type": "keyword"},
            "timestamp_source": {"type": "keyword"},
            "timestamp_precision": {"type": "keyword"},
            # Ordering (pinned sort: @timestamp, execution_sequence
            # missing _first, event_id)
            "@timestamp": {"type": "date"},
            "execution_sequence": {"type": "long"},
            "redrive_epoch": {"type": "integer"},
            # Execution / workflow
            "execution_id": {"type": "keyword"},
            "pipeline_id": {"type": "keyword"},
            "pipeline_version": {"type": "integer"},
            "sfn_version_arn": {"type": "keyword"},
            # Node / step
            "node_instance_id": {"type": "keyword"},
            "node_type": {"type": "keyword"},
            "node_version": {"type": "keyword"},
            "step_name": {"type": "keyword"},
            "node_run_id": {"type": "keyword"},
            "attempt": {"type": "integer"},
            "status": {"type": "keyword"},
            "duration_ms": {"type": "long"},
            "error_type": {"type": "keyword"},
            "error_category": {"type": "keyword"},
            "error_message": {"type": "text"},
            # Causation
            "parent_execution_id": {"type": "keyword"},
            "child_execution_id": {"type": "keyword"},
            "root_execution_id": {"type": "keyword"},
            "re_driven_from": {"type": "keyword"},
            "reused_from_execution_id": {"type": "keyword"},
            "run_group_id": {"type": "keyword"},
            "correlation_id": {"type": "keyword"},
            # Map
            "map_run_id": {"type": "keyword"},
            "map_execution_mode": {"type": "keyword"},
            "chunk_id": {"type": "keyword"},
            "map_iteration_index": {"type": "integer"},
            "chunk_key": {"type": "keyword"},
            "item_count": {"type": "integer"},
            "chunk_count": {"type": "integer"},
            # Artifact (artifact.produced)
            "asset_id": {"type": "keyword"},
            "representation_id": {"type": "keyword"},
            "asset_version": {"type": "integer"},
            # Extension — the ONLY approved flattened area (bounded, reviewed).
            # OpenSearch's name for the type is ``flat_object`` (Elasticsearch
            # calls it ``flattened``); using the ES name fails template
            # composition with illegal_argument_exception on a real domain.
            "details": {"type": "flat_object"},
            # References — stored, never indexed.
            "payload_ref": {"type": "keyword", "index": False, "doc_values": False},
            "payload_sha256": {"type": "keyword", "index": False, "doc_values": False},
        },
    },
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 1,
        "index.refresh_interval": "1s",
        "index.plugins.index_state_management.rollover_alias": EVENTS_WRITE_ALIAS,
    },
}

# ---------------------------------------------------------------------------
# ISM policy (defaults)
# ---------------------------------------------------------------------------

EVENTS_ISM_POLICY_BODY: dict[str, Any] = {
    "policy": {
        "description": (
            "Playback event stream lifecycle: rollover at 30GiB/7d; hot 30d; "
            "warm +60d; deleted after 90d (the S3 journal is the authoritative "
            "longer-term archive)."
        ),
        "default_state": "hot",
        "states": [
            {
                "name": "hot",
                "actions": [
                    {
                        "rollover": {
                            "min_primary_shard_size": "30gb",
                            "min_index_age": "7d",
                        }
                    }
                ],
                "transitions": [{"state_name": "warm", "conditions": {"min_index_age": "30d"}}],
            },
            {
                "name": "warm",
                "actions": [
                    {"read_only": {}},
                    {"force_merge": {"max_num_segments": 1}},
                ],
                "transitions": [{"state_name": "delete", "conditions": {"min_index_age": "90d"}}],
            },
            {
                "name": "delete",
                "actions": [{"delete": {}}],
                "transitions": [],
            },
        ],
        "ism_template": [{"index_patterns": [EVENTS_PATTERN], "priority": 100}],
    }
}


def index_template_body(
    patterns: list[str], mapping: dict[str, Any], *, priority: int = 200
) -> dict[str, Any]:
    """Composable index-template body for a strict-mapped Playback target.

    Applied on ANY index creation matching the pattern — including rollover
    creation and auto-create — so a Playback index can never come into being
    dynamic-mapped.
    """
    return {
        "index_patterns": patterns,
        "template": {
            "mappings": mapping["mappings"],
            "settings": mapping["settings"],
        },
        "priority": priority,
    }
