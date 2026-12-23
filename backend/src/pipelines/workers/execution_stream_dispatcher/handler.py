"""Execution Stream Dispatcher — state projection + stream-derived events.

One of exactly two consumers on the executions-table DynamoDB Stream (the
other is the archiver, which owns REMOVE). Per batch this worker:

1. **Coalesces** stream records by ``tenant_id + execution_id``.
2. **Recomputes** each affected current-state document ONCE from the
   canonical EXEC row (a fresh read — never the possibly-stale stream image)
   and writes it to the state WRITE alias, patching only dispatcher-owned
   fields so reconciler-written ``playback`` coverage survives recomputes.
3. **Derives** the runtime-originated canonical events it owns from
   image diffs — ``execution.created`` / ``execution.re_run_started`` /
   ``workflow.child_started`` / ``workflow.child_completed`` /
   ``workflow.event_chain_observed`` / ``artifact.produced`` / ``step.reused``
   — and enqueues them onto the canonical-event queue (journal-first
   pipeline; the journal writer is the sole queue consumer).
4. **Ignores REMOVE** (failed archival must not make state invisible)
   and reconciler-only MODIFYs (feedback prevention).

There is NO legacy compatibility branch, reindex action, or parity window —
the legacy ``ml-pipeline-executions`` indexer is deleted in the same change
that introduces this worker. A drifted state index is healed by
blue/green alias cutover, not an in-place drop.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer
from domain.playback_state import (
    build_state_document,
    derive_stream_events,
    is_execution_row_key,
    resolve_root,
)
from infra.playback_mappings import STATE_WRITE_ALIAS

from shared_utilities import background_middleware
from shared_utilities.sqs_send import PLATFORM_TENANT, send_message_batch
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_deserializer = TypeDeserializer()

_EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")
_EVENTS_QUEUE_URL = os.environ.get("PLAYBACK_EVENTS_QUEUE_URL", "")

_ddb_table = None
_sqs_client = None
_os_client = None


def _get_table():
    global _ddb_table  # noqa: PLW0603
    if _ddb_table is None:
        import boto3

        _ddb_table = boto3.resource("dynamodb").Table(_EXECUTIONS_TABLE)
    return _ddb_table


def _get_sqs():
    global _sqs_client  # noqa: PLW0603
    if _sqs_client is None:
        import boto3

        _sqs_client = boto3.client("sqs")
    return _sqs_client


def _get_os_client():
    global _os_client  # noqa: PLW0603
    if _os_client is None:
        from opensearch_client import get_client

        _os_client = get_client()
    return _os_client


def _deserialize(image: dict[str, Any] | None) -> dict[str, Any]:
    if not image:
        return {}
    return {k: _deserializer.deserialize(v) for k, v in image.items()}


def _sk_of(record: dict[str, Any]) -> str:
    sk = record.get("dynamodb", {}).get("Keys", {}).get("SK", {})
    return sk.get("S", "") if isinstance(sk, dict) else str(sk)


def _approx_ts_iso(record: dict[str, Any]) -> str:
    """Stream-approximate record time as ISO — the DEFENSIVE fallback."""
    from datetime import UTC, datetime

    seconds = record.get("dynamodb", {}).get("ApproximateCreationDateTime")
    if not seconds:
        return utc_iso()
    return datetime.fromtimestamp(float(seconds), tz=UTC).isoformat().replace("+00:00", "Z")


def _is_execution_row(sk: str) -> bool:
    # Not "EXEC# without #STEP#": that also matched the model-cost ledger rows
    # (EXEC#{id}#MODELCOST#{invocation}) and projected state for them.
    return is_execution_row_key(sk)


# ---------------------------------------------------------------------------
# State projection
# ---------------------------------------------------------------------------


def _fetch_execution(tenant_id: str, execution_id: str) -> dict[str, Any] | None:
    resp = _get_table().get_item(Key={"PK": f"TENANT#{tenant_id}", "SK": f"EXEC#{execution_id}"})
    return resp.get("Item")


def project_state(tenant_id: str, execution_id: str, os_client: Any) -> bool:
    """Recompute + write the state document for one execution.

    Reads the CANONICAL row (not the stream image — coalescing means the
    image may be stale for this key). Missing row = deleted/expired → skip;
    the archiver owns state-document deletion.

    The write is an update with ``doc`` (dispatcher-owned fields) plus a
    full-document ``upsert``: on first projection the document is born with
    ``playback.coverage=none``; on every later recompute the reconciler-owned
    ``playback`` object is untouched because it is absent from ``doc``.
    """
    item = _fetch_execution(tenant_id, execution_id)
    if item is None:
        return False

    parent_cache: dict[str, dict[str, Any] | None] = {}

    def _get_parent(exec_id: str) -> dict[str, Any] | None:
        if exec_id not in parent_cache:
            parent_cache[exec_id] = _fetch_execution(tenant_id, exec_id)
        return parent_cache[exec_id]

    root_id, root_status = resolve_root(item, _get_parent)
    if root_status == "degraded":
        # Missing parent / cycle / depth breach is an operational alarm,
        # not a silent default.
        metrics.add_metric(name="PlaybackRootResolutionDegraded", unit="Count", value=1)
        logger.warning(
            "Root resolution degraded",
            extra={"execution_id": execution_id, "tenant_id": tenant_id},
        )

    doc = build_state_document(
        item,
        root_execution_id=root_id,
        root_resolution_status=root_status,
        projected_at=utc_iso(),
        projection_revision=int(time.time() * 1000),
    )
    upsert = dict(doc)
    upsert["playback"] = {"coverage": "none"}
    os_client.update(
        index=STATE_WRITE_ALIAS,
        id=execution_id,
        body={"doc": doc, "upsert": upsert},
    )
    return True


# ---------------------------------------------------------------------------
# Batch processing
# ---------------------------------------------------------------------------


def _send_events(events: list[dict[str, Any]]) -> None:
    """Enqueue canonical events in SQS batches of 10 (partial-failure loud)."""
    if not events or not _EVENTS_QUEUE_URL:
        if events:
            logger.error(
                "PLAYBACK_EVENTS_QUEUE_URL not configured; dropping derived events",
                extra={"count": len(events)},
            )
        return
    sqs = _get_sqs()
    # Each message is stamped with its own event's tenant, so the batches are per tenant.
    by_tenant: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        by_tenant.setdefault(event.get("tenant_id") or PLATFORM_TENANT, []).append(event)
    for tenant_id, tenant_events in by_tenant.items():
        responses = send_message_batch(
            _EVENTS_QUEUE_URL,
            [{"body": json.dumps(event, default=str)} for event in tenant_events],
            tenant_id=tenant_id,
            client=sqs,
        )
        failed = [entry for resp in responses for entry in resp.get("Failed") or []]
        if failed:
            # Raise so the whole stream batch retries — deterministic event
            # ids make the re-derived duplicates converge downstream.
            raise RuntimeError(f"Failed to enqueue {len(failed)} canonical events")


def process_batch(records: list[dict[str, Any]], os_client: Any) -> dict[str, Any]:
    """Coalesce + project + derive for one stream batch (testable core)."""
    derived: list[dict[str, Any]] = []
    imprecise_total = 0
    state_keys: dict[tuple[str, str], None] = {}  # insertion-ordered set

    for record in records:
        sk = _sk_of(record)
        if not sk.startswith("EXEC#"):
            continue
        event_name = record.get("eventName", "")
        if event_name == "REMOVE":
            continue  # The archiver owns REMOVE
        data = record.get("dynamodb", {})
        new = _deserialize(data.get("NewImage"))
        old = _deserialize(data.get("OldImage"))
        if not new:
            continue

        events, imprecise = derive_stream_events(
            event_name,
            sk,
            old,
            new,
            stream_event_id=str(record.get("eventID", "")),
            approx_ts=_approx_ts_iso(record),
        )
        derived.extend(events)
        imprecise_total += imprecise

        if _is_execution_row(sk):
            tenant_id = str(new.get("tenant_id", ""))
            execution_id = str(new.get("execution_id", ""))
            if tenant_id and execution_id:
                state_keys[(tenant_id, execution_id)] = None

    projected = 0
    for tenant_id, execution_id in state_keys:
        if project_state(tenant_id, execution_id, os_client):
            projected += 1

    _send_events(derived)

    if imprecise_total:
        # Stream-approximate time on a NEW execution is an alarmed
        # defect — every writer stamps precise moments day one.
        metrics.add_metric(
            name="PlaybackApproxTimestampFallback", unit="Count", value=imprecise_total
        )
        logger.warning(
            "Derived events fell back to stream-approximate time",
            extra={"count": imprecise_total},
        )

    return {"projected": projected, "events": len(derived)}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """DynamoDB Streams entry point."""
    records = event.get("Records", [])
    if not records:
        return {"projected": 0, "events": 0}
    result = process_batch(records, _get_os_client())
    logger.info("Dispatched execution stream batch", extra=result)
    return result
