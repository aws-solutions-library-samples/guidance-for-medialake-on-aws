"""Playback state projection + stream-derived event rules.

Pure domain module — no AWS imports, no I/O. The Execution Stream Dispatcher
(``workers/execution_stream_dispatcher``) applies these rules to DynamoDB
Stream images; keeping them pure is what makes the classifier fixtures
(trigger INSERT, processor INSERT, test-action INSERT, trigger→processor
MODIFY race, test lifecycle updates) direct unit tests.

Three responsibilities:

* **INSERT classification** — whose fact a row birth is.
* **State document assembly** — one current-state document per execution,
  including the projection-only ``queued`` status and root
  resolution.
* **Image-diff event derivation** — the runtime-originated canonical events
  the dispatcher owns: ``execution.created``, ``execution.re_run_started``,
  ``workflow.child_started/child_completed``, ``workflow.event_chain_observed``,
  ``artifact.produced``, ``step.reused``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from domain.error_classes import classify_error_type
from domain.models import derive_cause_resolution
from domain.playback_events import (
    artifact_fact_discriminator,
    build_event_document,
    status_category_for,
)

__all__ = [
    "CALCULATION_VERSION",
    "RECONCILER_OWNED_FIELDS",
    "build_state_document",
    "changed_fields",
    "classify_insert_origin",
    "derive_stream_events",
    "is_reconciler_only_change",
    "projection_status",
    "resolve_root",
]

#: Bump when a projection calculation rule changes (state docs carry it so a
#: reader can tell which rule set produced a document).
CALCULATION_VERSION = 1

#: Registry of row attributes owned by the reconciler/projection side.
#: A MODIFY whose changed fields are ALL in this set is projection feedback,
#: not a domain fact: the dispatcher skips it entirely (no recompute, no
#: events), which is what prevents the reconciler→stream→dispatcher loop.
RECONCILER_OWNED_FIELDS = frozenset(
    {
        "playback_coverage",
        "playback_verified_at",
        "playback_verified_through_at",
        "playback_missing_event_count",
        "playback_missing_sources",
        "playback_payload_inspection",
        "coverage_check_enqueued_at",
    }
)

#: Terminal domain statuses (used for child_completed derivation).
_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "timed_out", "aborted", "cached"})

_STREAM_SOURCE = "dynamodb_stream"


# ---------------------------------------------------------------------------
# INSERT classification
# ---------------------------------------------------------------------------


def classify_insert_origin(item: dict[str, Any]) -> str:
    """Classify whose fact an EXEC-row INSERT is.

    Order matters: the deploy test action writes rows that LOOK
    processor-shaped (they carry status), so the test check runs first.
    A combined-shape INSERT (identity + status, non-test) is classified as
    processor-shaped — a defensive branch that is unreachable under current
    writers (the real race is INSERT then MODIFY).
    """
    if (
        item.get("is_test")
        or item.get("test_input_source")
        or str(item.get("execution_id", "")).startswith("test_")
    ):
        return "deploy_test_action"
    if item.get("status"):
        return "execution_event_processor"
    return "trigger_worker"


def changed_fields(old: dict[str, Any], new: dict[str, Any]) -> set[str]:
    """Attribute names whose values differ between two row images."""
    keys = set(old) | set(new)
    return {k for k in keys if old.get(k) != new.get(k)}


def is_reconciler_only_change(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """True when a MODIFY touched only reconciler-registered fields."""
    diff = changed_fields(old, new)
    return bool(diff) and diff <= RECONCILER_OWNED_FIELDS


# ---------------------------------------------------------------------------
# State document
# ---------------------------------------------------------------------------


def projection_status(item: dict[str, Any]) -> str:
    """Projection-level status for an EXEC row.

    ``queued`` is projection-only: the trigger-stamped row exists but no
    runtime/domain status has been observed yet. Every other value is the
    domain status verbatim (the projection vocabulary is a superset).
    """
    raw = str(item.get("status") or "").strip()
    return raw if raw else "queued"


def resolve_root(
    item: dict[str, Any],
    get_execution: Callable[[str], dict[str, Any] | None],
    *,
    max_depth: int = 10,
) -> tuple[str, str]:
    """Resolve ``(root_execution_id, root_resolution_status)``.

    Rules — exactly two status values:

    1. No ``parent_execution_id``: root = self, ``resolved``.
    2. Resolvable parent/root chain (bounded depth): inherited root,
       ``resolved``.
    3. Missing parent, cycle, or depth breach: root = self, ``degraded``
       (the caller alarms).
    """
    execution_id = str(item.get("execution_id", ""))
    parent_id = item.get("parent_execution_id")
    if not parent_id:
        return execution_id, "resolved"

    seen = {execution_id}
    current_id = str(parent_id)
    for _ in range(max_depth):
        if current_id in seen:  # cycle
            return execution_id, "degraded"
        seen.add(current_id)
        parent = get_execution(current_id)
        if parent is None:  # missing/inaccessible parent
            return execution_id, "degraded"
        # A parent that already resolved its root short-circuits the walk.
        parent_root = parent.get("root_execution_id")
        parent_parent = parent.get("parent_execution_id")
        if not parent_parent:
            return current_id, "resolved"
        if parent_root and parent_root not in seen:
            return str(parent_root), "resolved"
        current_id = str(parent_parent)
    return execution_id, "degraded"  # depth breach


def build_state_document(
    item: dict[str, Any],
    *,
    root_execution_id: str,
    root_resolution_status: str,
    projected_at: str,
    projection_revision: int,
) -> dict[str, Any]:
    """Assemble the current-state document for one EXEC row.

    Strict-mapped: only registered fields, omitted when absent (never
    null-padded). The reconciler-owned ``playback`` object is deliberately
    NOT included — the writer patches dispatcher-owned fields only, so a
    reconciler-written coverage verdict is never clobbered by a recompute.
    """
    status = projection_status(item)
    error_category, _classified = classify_error_type(item.get("error_type"))

    doc: dict[str, Any] = {
        "tenant_id": item.get("tenant_id", ""),
        "execution_id": item.get("execution_id", ""),
        "pipeline_id": item.get("pipeline_id", ""),
        # Always present, so every run lands in a group of the pipeline filter: a row
        # that does not carry one yet is its own pipeline's.
        "pipeline_lineage_id": item.get("pipeline_lineage_id") or item.get("pipeline_id", ""),
        "status": status,
        "status_category": status_category_for(status),
        "is_test": bool(item.get("is_test", False)),
        "definition_source": "draft" if item.get("draft_id") else "published",
        "root_execution_id": root_execution_id,
        "root_resolution_status": root_resolution_status,
        "projection_revision": int(projection_revision),
        "calculation_version": CALCULATION_VERSION,
        "projected_at": projected_at,
    }
    optional: dict[str, Any] = {
        "pipeline_name": item.get("pipeline_name"),
        "pipeline_version": item.get("pipeline_version"),
        "sfn_version_arn": item.get("sfn_version_arn"),
        "sfn_alias_arn": item.get("sfn_alias_arn"),
        "draft_id": item.get("draft_id"),
        "error_category": error_category,
        "error_type": item.get("error_type"),
        "error_message": item.get("error_message"),
        "failed_state_name": item.get("failed_state_name"),
        "correlation_id": item.get("correlation_id"),
        # Cause edge. cause_resolution is ALWAYS present: a historical row with
        # no cause vocabulary projects as "none", so a view never has to infer it.
        "correlation_quality": item.get("correlation_quality"),
        "trigger_event_id": item.get("trigger_event_id"),
        "trigger_detail_type": item.get("trigger_detail_type"),
        "cause_node_run_id": item.get("cause_node_run_id"),
        "cause_execution_id": item.get("cause_execution_id"),
        "cause_resolution": derive_cause_resolution(
            item.get("cause_execution_id"), item.get("trigger_event_id")
        ),
        "trigger_depth": item.get("trigger_depth"),
        "parent_execution_id": item.get("parent_execution_id"),
        "parent_pipeline_id": item.get("parent_pipeline_id"),
        "re_driven_from": item.get("re_driven_from"),
        "run_group_id": item.get("run_group_id"),
        "fan_out_group_id": item.get("fan_out_group_id"),
        "subject_name": item.get("subject_name"),
        "initiated_by": item.get("initiated_by"),
        "trigger_recorded_at": item.get("trigger_recorded_at"),
        "start_time": item.get("start_time") or None,
        "end_time": item.get("end_time"),
        "duration_seconds": item.get("duration_seconds"),
        "trigger_source": item.get("trigger_source"),
        "environment_slug": item.get("environment_slug"),
        "environment_id": item.get("environment_id"),
        "involved_assets": list(item.get("involved_assets") or []) or None,
    }
    for key, value in optional.items():
        if value is not None:
            doc[key] = value
    if doc.get("pipeline_version") is not None:
        doc["pipeline_version"] = int(doc["pipeline_version"])
    if doc.get("duration_seconds") is not None:
        doc["duration_seconds"] = int(doc["duration_seconds"])
    if doc.get("trigger_depth") is not None:
        doc["trigger_depth"] = int(doc["trigger_depth"])
    return doc


# ---------------------------------------------------------------------------
# Stream-derived canonical events
# ---------------------------------------------------------------------------


def _timestamp(
    item: dict[str, Any], field: str, source: str, approx_ts: str
) -> tuple[str, str, bool]:
    """Pick the precise moment when the row carries it, else stream-approximate.

    Returns ``(timestamp, timestamp_source, precise)``. ``precise=False`` is a
    defect signal for a NEW execution — the caller alarms on it.
    """
    value = item.get(field)
    if value:
        return str(value), source, True
    return approx_ts, "dynamodb_stream_approximate", False


def derive_stream_events(
    event_name: str,
    sk: str,
    old: dict[str, Any],
    new: dict[str, Any],
    *,
    stream_event_id: str,
    approx_ts: str,
) -> tuple[list[dict[str, Any]], int]:
    """Derive the dispatcher-owned canonical events from one stream record.

    Returns ``(events, imprecise_count)`` — ``imprecise_count`` is how many
    events fell back to stream-approximate time (alarmed). REMOVE
    records yield nothing (the archiver owns REMOVE); reconciler-only
    MODIFYs yield nothing.
    """
    if event_name == "REMOVE" or not new:
        return [], 0
    if event_name == "MODIFY" and is_reconciler_only_change(old, new):
        return [], 0

    is_step_row = "#STEP#" in sk
    if is_step_row:
        return _derive_step_row_events(
            event_name, old, new, stream_event_id=stream_event_id, approx_ts=approx_ts
        )
    if not is_execution_row_key(sk):
        # Another sub-row of the execution (the model-cost ledger,
        # EXEC#{id}#MODELCOST#{invocation}) is not an execution. Read as one, an
        # INSERT without a status was classified as a trigger row and fell back
        # to stream-approximate time.
        return [], 0
    return _derive_execution_row_events(
        event_name, old, new, stream_event_id=stream_event_id, approx_ts=approx_ts
    )


def is_execution_row_key(sk: str) -> bool:
    """``EXEC#{execution_id}`` exactly: the execution row, not one of its sub-rows."""
    return sk.startswith("EXEC#") and "#" not in sk[len("EXEC#") :]


def _base_kwargs(item: dict[str, Any], stream_event_id: str) -> dict[str, Any]:
    return {
        "tenant_id": str(item.get("tenant_id", "")),
        "execution_id": str(item.get("execution_id", "")),
        "redrive_epoch": 0,
        "event_producer": "dynamodb_stream_dispatcher",
        "source": _STREAM_SOURCE,
        "source_identity": stream_event_id,
    }


def _execution_context(item: dict[str, Any]) -> dict[str, Any]:
    """Shared execution-context fields every dispatcher event carries."""
    ctx = {
        "pipeline_id": item.get("pipeline_id"),
        "pipeline_version": (
            int(item["pipeline_version"]) if item.get("pipeline_version") is not None else None
        ),
        "correlation_id": item.get("correlation_id"),
        "run_group_id": item.get("run_group_id"),
        "source_record_type": "EXECUTION",
    }
    return ctx


def _derive_execution_row_events(
    event_name: str,
    old: dict[str, Any],
    new: dict[str, Any],
    *,
    stream_event_id: str,
    approx_ts: str,
) -> tuple[list[dict[str, Any]], int]:
    events: list[dict[str, Any]] = []
    imprecise = 0
    base = _base_kwargs(new, stream_event_id)
    ctx = _execution_context(new)

    if event_name == "INSERT":
        origin = classify_insert_origin(new)
        ts_field, ts_source = (
            ("trigger_recorded_at", "trigger_recorded")
            if origin == "trigger_worker"
            else ("start_time", "workflow_eventbridge")
        )
        ts, source, precise = _timestamp(new, ts_field, ts_source, approx_ts)
        imprecise += 0 if precise else 1
        events.append(
            build_event_document(
                event_type="execution.created",
                fact_origin=origin,
                timestamp=ts,
                timestamp_source=source,
                fact_discriminator="created",
                **base,
                **ctx,
            )
        )
        if new.get("re_driven_from"):
            events.append(
                build_event_document(
                    event_type="execution.re_run_started",
                    fact_origin=origin,
                    timestamp=ts,
                    timestamp_source=source,
                    fact_discriminator="re_run_started",
                    re_driven_from=str(new["re_driven_from"]),
                    **base,
                    **ctx,
                )
            )

    # Parent linkage becoming visible (INSERT carrying it, or the trigger
    # stamp racing in on a MODIFY) → child_started, exactly once: only when
    # the linkage is NEW in this image.
    if new.get("parent_execution_id") and not old.get("parent_execution_id"):
        ts, source, precise = _timestamp(new, "trigger_recorded_at", "trigger_recorded", approx_ts)
        imprecise += 0 if precise else 1
        events.append(
            build_event_document(
                event_type="workflow.child_started",
                fact_origin="trigger_worker",
                timestamp=ts,
                timestamp_source=source,
                fact_discriminator=f"parent={new['parent_execution_id']}",
                parent_execution_id=str(new["parent_execution_id"]),
                child_execution_id=str(new.get("execution_id", "")),
                **base,
                **ctx,
            )
        )

    # Correlation evidence becoming visible → event_chain_observed (G9:
    # derived ONLY from the persisted field, never reconstructed in flight).
    if new.get("correlation_id") and not old.get("correlation_id"):
        ts, source, precise = _timestamp(new, "trigger_recorded_at", "trigger_recorded", approx_ts)
        imprecise += 0 if precise else 1
        chain = f"correlation={new['correlation_id']}|parent={new.get('parent_execution_id') or ''}"
        events.append(
            build_event_document(
                event_type="workflow.event_chain_observed",
                fact_origin="trigger_worker",
                timestamp=ts,
                timestamp_source=source,
                fact_discriminator=chain,
                parent_execution_id=(
                    str(new["parent_execution_id"]) if new.get("parent_execution_id") else None
                ),
                **base,
                **ctx,
            )
        )

    # Child terminalization: a row WITH parent linkage transitioning into a
    # terminal status → child_completed (sole canonical producer).
    old_status = str(old.get("status") or "")
    new_status = str(new.get("status") or "")
    if (
        new.get("parent_execution_id")
        and new_status in _TERMINAL_STATUSES
        and old_status not in _TERMINAL_STATUSES
    ):
        ts, source, precise = _timestamp(new, "end_time", "workflow_eventbridge", approx_ts)
        imprecise += 0 if precise else 1
        events.append(
            build_event_document(
                event_type="workflow.child_completed",
                fact_origin="execution_event_processor",
                timestamp=ts,
                timestamp_source=source,
                fact_discriminator=f"parent={new['parent_execution_id']}",
                parent_execution_id=str(new["parent_execution_id"]),
                child_execution_id=str(new.get("execution_id", "")),
                status=new_status,
                **base,
                **ctx,
            )
        )

    # Newly-appended produced refs → one artifact.produced per NEW artifact
    # identity. Identity-keyed: array position is not identity, so one
    # MODIFY appending two refs yields two distinct events, and a re-delivered
    # image re-derives the same ids (idempotent downstream).
    old_ids = {artifact_fact_discriminator(r) for r in old.get("produced_assets") or []}
    for ref in new.get("produced_assets") or []:
        disc = artifact_fact_discriminator(ref)
        if disc in old_ids:
            continue
        ts, source, precise = _timestamp(ref, "produced_at", "workflow_eventbridge", approx_ts)
        imprecise += 0 if precise else 1
        events.append(
            build_event_document(
                event_type="artifact.produced",
                fact_origin="node_middleware",
                timestamp=ts,
                timestamp_source=source,
                fact_discriminator=disc,
                asset_id=str(ref.get("asset_id") or "") or None,
                representation_id=(
                    str(ref["representation_id"]) if ref.get("representation_id") else None
                ),
                node_run_id=str(ref["node_run_id"]) if ref.get("node_run_id") else None,
                step_name=str(ref["step_name"]) if ref.get("step_name") else None,
                **base,
                **ctx,
            )
        )

    return events, imprecise


def _derive_step_row_events(
    event_name: str,  # noqa: ARG001 — reuse can surface on INSERT or MODIFY
    old: dict[str, Any],
    new: dict[str, Any],
    *,
    stream_event_id: str,
    approx_ts: str,
) -> tuple[list[dict[str, Any]], int]:
    """Step-row facts the dispatcher owns: ONLY step.reused.

    Lifecycle facts on step rows belong to sfn_events_ingest (a direct
    producer, because the advance guard can reject a non-advancing observation
    before any stream record exists).
    """
    if not new.get("reused") or old.get("reused"):
        return [], 0

    base = _base_kwargs(new, stream_event_id)
    # Step rows are keyed by redrive epoch — the event identity
    # must carry it so a redriven attempt's reuse is a distinct fact.
    base["redrive_epoch"] = int(new.get("attempt", 0) or 0)
    ts, source, precise = _timestamp(new, "reused_at", "middleware_recorded", approx_ts)
    reuse_source = new.get("reused_from_execution_id") or new.get(
        "reused_from_step_manifest_uri", ""
    )
    node_run_id = str(new.get("node_run_id") or "")
    event = build_event_document(
        event_type="step.reused",
        fact_origin="node_middleware",
        timestamp=ts,
        timestamp_source=source,
        fact_discriminator=f"{node_run_id}|reused_from={reuse_source}",
        step_name=str(new.get("step_name") or "") or None,
        node_run_id=node_run_id or None,
        attempt=int(new.get("attempt", 0) or 0),
        reused_from_execution_id=(
            str(new["reused_from_execution_id"]) if new.get("reused_from_execution_id") else None
        ),
        source_record_type="STEP_EXECUTION",
        **base,
    )
    return [event], 0 if precise else 1
