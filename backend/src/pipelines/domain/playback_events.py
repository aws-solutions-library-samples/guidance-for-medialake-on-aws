"""Playback canonical-event contracts.

Pure domain module — no AWS imports, no I/O. Single source of truth for:

* the canonical event vocabulary (event types, producers, fact origins,
  timestamp provenance),
* collision-safe deterministic event identity (per producer),
* the projection-level status/category taxonomies, and
* strict envelope assembly for every canonical event document.

Every producer (SFN history ingest, EventBridge lifecycle processor, the
DynamoDB stream dispatcher) builds documents through this module so identity,
ordering, and provenance can never diverge per producer. The OpenSearch
mappings are ``dynamic: strict``; :func:`build_event_document` therefore
rejects unknown fields at build time — a producer bug surfaces in tests, not
as a bulk-indexing rejection in production.
"""

from __future__ import annotations

import hashlib
from typing import Any, Final

from domain.canonical_json import canonical_json

__all__ = [
    "ALL_EVENT_TYPES",
    "DISPATCHER_EVENT_TYPES",
    "ERROR_CATEGORIES",
    "EVENT_PRODUCERS",
    "EVENT_SCHEMA_ID",
    "EVENT_SCHEMA_VERSION",
    "FACT_ORIGINS",
    "PROCESSOR_EVENT_TYPES",
    "PROJECTION_STATUSES",
    "SFN_INGEST_EVENT_TYPES",
    "STATUS_CATEGORIES",
    "TIMESTAMP_SOURCES",
    "artifact_fact_discriminator",
    "build_event_document",
    "compute_event_id",
    "status_category_for",
]

# ---------------------------------------------------------------------------
# Schema identity
# ---------------------------------------------------------------------------

EVENT_SCHEMA_ID: Final[str] = "ml.pipeline-execution-event"
EVENT_SCHEMA_VERSION: Final[int] = 1

# ---------------------------------------------------------------------------
# Event-type registry (ownership table). Grouped per canonical producer
# so a producer can assert it only ever emits families it owns.
# ---------------------------------------------------------------------------

#: Owned by ``execution_event_processor`` (EventBridge SFN status events).
PROCESSOR_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "execution.started",
        "execution.completed",
        "execution.failed",
        "execution.timed_out",
        "execution.aborted",
    }
)

#: Owned by ``sfn_events_ingest`` (SFN vended history).
SFN_INGEST_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "execution.redrive_started",
        "step.started",
        "step.completed",
        "step.failed",
        "step.skipped",
        "map.chunk.started",
        "map.chunk.completed",
        "map.chunk.failed",
    }
)

#: Owned by the DynamoDB stream dispatcher (stream-derived runtime facts).
DISPATCHER_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "execution.created",
        "execution.re_run_started",
        "step.reused",
        "artifact.produced",
        "workflow.child_started",
        "workflow.child_completed",
        "workflow.event_chain_observed",
    }
)

ALL_EVENT_TYPES: Final[frozenset[str]] = (
    PROCESSOR_EVENT_TYPES | SFN_INGEST_EVENT_TYPES | DISPATCHER_EVENT_TYPES
)

# ---------------------------------------------------------------------------
# Provenance vocabularies
# ---------------------------------------------------------------------------

#: WHO wrote the event document (the Lambda that produced it).
EVENT_PRODUCERS: Final[frozenset[str]] = frozenset(
    {
        "sfn_events_ingest",
        "execution_event_processor",
        "dynamodb_stream_dispatcher",
        # Fallback owner for execution.redrive_started when SFN vended history
        # does not deliver ExecutionRedriven in a deployed environment.
        "resume_route",
    }
)

#: WHOSE fact it is (the system that originated the underlying observation).
#: Distinct from ``event_producer``: the dispatcher produces documents for
#: facts that originated in the trigger worker or node middleware.
FACT_ORIGINS: Final[frozenset[str]] = frozenset(
    {
        "sfn_history",
        "workflow_eventbridge",
        "trigger_worker",
        "execution_event_processor",
        "node_middleware",
        "deploy_test_action",
        "resume_route",
        "stream_dispatcher",
    }
)

#: Timestamp provenance. ``dynamodb_stream_approximate`` is a defensive
#: fallback only — its use for a new execution is an alarmed defect, never a
#: designed path (every writer stamps precise timestamps day one).
TIMESTAMP_SOURCES: Final[frozenset[str]] = frozenset(
    {
        "sfn_history",
        "workflow_eventbridge",
        "middleware_recorded",
        "trigger_recorded",
        "dynamodb_stream_approximate",
    }
)

# ---------------------------------------------------------------------------
# Projection taxonomies
# ---------------------------------------------------------------------------

#: Projection-level execution status. ``queued`` is projection-only — valid
#: before a runtime/domain ExecutionStatus exists (the trigger-stamped row
#: before the RUNNING observation). The core domain enum is NOT modified.
PROJECTION_STATUSES: Final[frozenset[str]] = frozenset(
    {"queued", "running", "succeeded", "failed", "timed_out", "aborted", "cached"}
)

STATUS_CATEGORIES: Final[frozenset[str]] = frozenset(
    {"queued", "active", "terminal_success", "terminal_failure", "terminal_neutral"}
)

_STATUS_TO_CATEGORY: Final[dict[str, str]] = {
    "queued": "queued",
    "running": "active",
    "succeeded": "terminal_success",
    "cached": "terminal_success",
    "failed": "terminal_failure",
    "timed_out": "terminal_failure",
    "aborted": "terminal_neutral",
}

#: One platform-wide error vocabulary: the existing contract error classes
#: verbatim (``domain/error_classes.py``). ``None`` (absent) means no error —
#: there is no ``none`` value and no second projection-only taxonomy.
ERROR_CATEGORIES: Final[frozenset[str]] = frozenset(
    {"throttled", "transient", "permanent", "timeout", "contract", "credential", "stopped"}
)


def status_category_for(status: str) -> str:
    """Map a projection-level status to its ``status_category``.

    Raises ``ValueError`` for an unknown status: the taxonomy is closed, and a
    silent default would hide a producer emitting outside the contract.
    """
    try:
        return _STATUS_TO_CATEGORY[status]
    except KeyError:
        raise ValueError(f"Unknown projection status: {status!r}") from None


# ---------------------------------------------------------------------------
# Canonical event identity
# ---------------------------------------------------------------------------

_IDENTITY_SEPARATOR: Final[str] = "\x1f"  # unit separator — cannot appear in ids


def compute_event_id(
    *,
    tenant_id: str,
    execution_id: str,
    redrive_epoch: int,
    source: str,
    source_identity: str,
    event_type: str,
    fact_discriminator: str = "",
) -> str:
    """Deterministic, collision-safe canonical event id.

    ``source_identity`` is the per-producer canonical source id (SFN ``id``,
    EventBridge event ``id``, or DynamoDB Stream ``eventID``) — never a loosely
    defined generic. ``fact_discriminator`` disambiguates multiple canonical
    events derived from one source event (one MODIFY appending two produced
    refs yields two distinct ``artifact.produced`` ids). Components are joined
    with a separator that cannot appear in any component, so concatenation
    ambiguity (``"a"+"bc"`` vs ``"ab"+"c"``) cannot produce a collision.
    """
    if not tenant_id or not execution_id or not source or not source_identity:
        raise ValueError("event identity requires tenant, execution, source, source_identity")
    if event_type not in ALL_EVENT_TYPES:
        raise ValueError(f"Unknown event_type: {event_type!r}")
    material = _IDENTITY_SEPARATOR.join(
        (
            tenant_id,
            execution_id,
            str(int(redrive_epoch)),
            source,
            source_identity,
            event_type,
            fact_discriminator,
        )
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def artifact_fact_discriminator(ref: dict[str, Any]) -> str:
    """Stable produced-artifact identity for ``artifact.produced``.

    ``asset_id + representation_id + version_id + node_run_id`` when all four are
    present; otherwise a canonical hash of the normalized produced-asset
    reference. **Array position is not identity** — this is what keeps two
    refs appended by one MODIFY collision-free and a re-delivered stream
    record idempotent.
    """
    asset_id = str(ref.get("asset_id") or "")
    representation_id = str(ref.get("representation_id") or "")
    version_id = str(ref.get("version_id") or "")
    node_run_id = str(ref.get("node_run_id") or "")
    if asset_id and representation_id and version_id and node_run_id:
        return _IDENTITY_SEPARATOR.join((asset_id, representation_id, version_id, node_run_id))
    # Normalize: drop empty values so cosmetic null-vs-absent differences in
    # the stored ref do not mint two identities for one artifact.
    normalized = {k: v for k, v in sorted(ref.items()) if v not in (None, "", [], {})}
    digest = hashlib.sha256(canonical_json(normalized).encode("utf-8")).hexdigest()
    return f"ref:{digest}"


# ---------------------------------------------------------------------------
# Envelope assembly (event document contract)
# ---------------------------------------------------------------------------

#: Every field the strict mapping accepts, by contract group. ``details`` is
#: the ONLY approved flattened extension area; payload refs are stored but
#: non-indexed. Fields absent for an event family are omitted, never nulled.
_REQUIRED_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "schema_id",
        "schema_version",
        "event_id",
        "event_type",
        "tenant_id",
        "execution_id",
        "event_producer",
        "fact_origin",
        "source",
        "source_identity",
        "timestamp_source",
        "@timestamp",
        "redrive_epoch",
    }
)

_OPTIONAL_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "event_version",
        "previous_source_event_id",
        "source_record_type",
        "timestamp_precision",
        "execution_sequence",
        "pipeline_id",
        "pipeline_version",
        "sfn_version_arn",
        "node_instance_id",
        "node_type",
        "node_version",
        "step_name",
        "node_run_id",
        "attempt",
        "status",
        "duration_ms",
        "error_type",
        "error_category",
        "error_message",
        "parent_execution_id",
        "child_execution_id",
        "root_execution_id",
        "re_driven_from",
        "reused_from_execution_id",
        "run_group_id",
        "correlation_id",
        "map_run_id",
        "map_execution_mode",
        "chunk_id",
        "map_iteration_index",
        "chunk_key",
        "item_count",
        "chunk_count",
        "asset_id",
        "representation_id",
        "asset_version",
        "details",
        "payload_ref",
        "payload_sha256",
    }
)

_ALL_FIELDS: Final[frozenset[str]] = _REQUIRED_FIELDS | _OPTIONAL_FIELDS


def build_event_document(
    *,
    event_type: str,
    tenant_id: str,
    execution_id: str,
    redrive_epoch: int,
    event_producer: str,
    fact_origin: str,
    source: str,
    source_identity: str,
    timestamp: str,
    timestamp_source: str,
    fact_discriminator: str = "",
    **fields: Any,
) -> dict[str, Any]:
    """Assemble one strict canonical event document.

    Computes ``event_id`` from the event identity formula, stamps schema
    identity, and validates every vocabulary field against its closed set.
    Unknown extra fields raise — the OpenSearch mapping is ``dynamic: strict``
    and a document this function would emit must never be a bulk rejection.
    ``None``-valued extras are dropped (omit, never null-pad).
    """
    if event_producer not in EVENT_PRODUCERS:
        raise ValueError(f"Unknown event_producer: {event_producer!r}")
    if fact_origin not in FACT_ORIGINS:
        raise ValueError(f"Unknown fact_origin: {fact_origin!r}")
    if timestamp_source not in TIMESTAMP_SOURCES:
        raise ValueError(f"Unknown timestamp_source: {timestamp_source!r}")
    if not timestamp:
        raise ValueError("timestamp is required")
    unknown = set(fields) - _OPTIONAL_FIELDS
    if unknown:
        raise ValueError(f"Fields outside the strict event contract: {sorted(unknown)}")
    error_category = fields.get("error_category")
    if error_category is not None and error_category not in ERROR_CATEGORIES:
        raise ValueError(f"Unknown error_category: {error_category!r}")

    doc: dict[str, Any] = {
        "schema_id": EVENT_SCHEMA_ID,
        "schema_version": EVENT_SCHEMA_VERSION,
        "event_id": compute_event_id(
            tenant_id=tenant_id,
            execution_id=execution_id,
            redrive_epoch=redrive_epoch,
            source=source,
            source_identity=source_identity,
            event_type=event_type,
            fact_discriminator=fact_discriminator,
        ),
        "event_type": event_type,
        "tenant_id": tenant_id,
        "execution_id": execution_id,
        "redrive_epoch": int(redrive_epoch),
        "event_producer": event_producer,
        "fact_origin": fact_origin,
        "source": source,
        "source_identity": source_identity,
        "timestamp_source": timestamp_source,
        "@timestamp": timestamp,
    }
    for key, value in fields.items():
        if value is not None:
            doc[key] = value
    return doc
