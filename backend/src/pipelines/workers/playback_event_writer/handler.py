"""Playback Event Journal Writer + Projection Writer.

Sole consumer of the canonical-event queue. Journal-first, strictly serial:

    canonical-event queue
        → journal (immutable S3 batch + manifest, COMMITTED first)
        → direct post-commit handoff
        → projection (create-only bulk to the event stream write alias)

The two stages run in one invocation because the handoff is the low-lag route
and in-process sequencing makes journal-first a code-order guarantee rather
than a distributed protocol: a projection failure after a committed journal
raises → SQS redelivers → a NEW journal batch is written (cross-batch
duplicate event IDs are expected and accounted) and projection retries
converge via deterministic IDs + ``op_type=create``. S3 notifications and
manifest scans are recovery/catch-up routes only — never a timeline-order
source.

Journal layout::

    playback-events/
      tenant_id={t}/event_date=YYYY-MM-DD/source={source}/shard={NN}/batch-{sortable}.ndjson.gz
    playback-event-manifests/
      tenant_id={t}/event_date=YYYY-MM-DD/manifest-{sortable}.json

Manifest accounting is explicit: ``received_event_count`` (raw pre-dedup),
``distinct_event_id_count`` (unique inside the batch), the event ids, and the
touched executions — reconciliation compares distinct identities, never line
counts.
"""

from __future__ import annotations

import gzip
import json
import os
import time
import uuid
from collections import defaultdict
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra.playback_mappings import (
    EVENTS_WRITE_ALIAS,
    JOURNAL_EVENTS_PREFIX,
    JOURNAL_MANIFESTS_PREFIX,
)

from shared_utilities import background_middleware
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_JOURNAL_BUCKET = os.environ.get("PLAYBACK_JOURNAL_BUCKET", "")
#: Fixed single shard for now — the layout carries the level so adding
#: shards later is a writer change, not a migration.
_SHARD = "00"

_s3_client = None
_os_client = None


def _get_s3():
    global _s3_client  # noqa: PLW0603
    if _s3_client is None:
        import boto3

        _s3_client = boto3.client("s3")
    return _s3_client


def _get_os_client():
    global _os_client  # noqa: PLW0603
    if _os_client is None:
        from opensearch_client import get_client

        _os_client = get_client()
    return _os_client


def _sortable_id() -> str:
    """Time-ordered unique object-name component (ULID-spirited)."""
    return f"{int(time.time() * 1000):013d}-{uuid.uuid4().hex[:10]}"


def parse_batch(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Parse SQS records into canonical event documents.

    A record that is not a canonical event (no ``event_id``/``tenant_id``) is
    dropped LOUDLY — the queue contract is producer-side validated
    (``build_event_document``), so an unparseable message is a producer bug,
    not a normal condition.
    """
    events: list[dict[str, Any]] = []
    for record in records:
        try:
            event = json.loads(record.get("body", ""))
        except (json.JSONDecodeError, TypeError):
            logger.error("Unparseable canonical-event message; dropping")
            metrics.add_metric(name="PlaybackEventUnparseable", unit="Count", value=1)
            continue
        if not isinstance(event, dict) or not event.get("event_id") or not event.get("tenant_id"):
            logger.error(
                "Message is not a canonical event; dropping",
                extra={"keys": sorted(event) if isinstance(event, dict) else type(event).__name__},
            )
            metrics.add_metric(name="PlaybackEventUnparseable", unit="Count", value=1)
            continue
        events.append(event)
    return events


def _event_date(event: dict[str, Any]) -> str:
    return str(event.get("@timestamp", ""))[:10] or utc_iso()[:10]


def journal_batch(
    events: list[dict[str, Any]], *, bucket: str, s3_client: Any
) -> list[dict[str, Any]]:
    """Commit immutable journal objects + manifests for one delivery batch.

    Groups by ``(tenant_id, event_date, source)`` per the journal layout. Raises
    on ANY S3 failure — the projection stage must never run for an
    unjournaled batch (journal-first rule).

    Returns the manifests written (for logging/observability).
    """
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        groups[
            (str(event["tenant_id"]), _event_date(event), str(event.get("source", "unknown")))
        ].append(event)

    manifests: list[dict[str, Any]] = []
    for (tenant_id, event_date, source), group in groups.items():
        batch_id = _sortable_id()
        object_key = (
            f"{JOURNAL_EVENTS_PREFIX}tenant_id={tenant_id}/event_date={event_date}/"
            f"source={source}/shard={_SHARD}/batch-{batch_id}.ndjson.gz"
        )
        ndjson = "\n".join(json.dumps(e, default=str) for e in group) + "\n"
        s3_client.put_object(
            Bucket=bucket,
            Key=object_key,
            Body=gzip.compress(ndjson.encode("utf-8")),
            ContentType="application/x-ndjson",
            ContentEncoding="gzip",
        )

        event_ids = [str(e["event_id"]) for e in group]
        manifest = {
            "manifest_version": 1,
            "tenant_id": tenant_id,
            "event_date": event_date,
            "source": source,
            "shard": _SHARD,
            "object_key": object_key,
            # Explicit accounting — reconciliation compares distinct
            # identities, never line counts.
            "received_event_count": len(group),
            "distinct_event_id_count": len(set(event_ids)),
            "event_ids": sorted(set(event_ids)),
            "executions": sorted({str(e.get("execution_id", "")) for e in group}),
            "written_at": utc_iso(),
        }
        manifest_key = (
            f"{JOURNAL_MANIFESTS_PREFIX}tenant_id={tenant_id}/event_date={event_date}/"
            f"manifest-{batch_id}.json"
        )
        s3_client.put_object(
            Bucket=bucket,
            Key=manifest_key,
            Body=json.dumps(manifest, default=str).encode("utf-8"),
            ContentType="application/json",
        )
        manifests.append(manifest)
    return manifests


def project_batch(events: list[dict[str, Any]], os_client: Any) -> dict[str, int]:
    """Create-only bulk projection to the event stream write alias.

    Delegates to the shared :mod:`infra.event_projection` implementation —
    the journal replay tool MUST project identically, so there is
    exactly one copy of the convergence rule. A duplicate delivery is a 409
    counted here as the integrity metric; any other item error raises
    so SQS redelivers the batch.
    """
    from infra.event_projection import project_events_create_only  # noqa: PLC0415

    result = project_events_create_only(
        events, os_client, target_alias=EVENTS_WRITE_ALIAS, raise_on_hard_failure=True
    )
    if result["duplicates"]:
        metrics.add_metric(name="PlaybackEventDuplicate", unit="Count", value=result["duplicates"])
    return {"created": result["created"], "duplicates": result["duplicates"]}


def _record_path_latency(events: list[dict[str, Any]]) -> None:
    """Emit the source-fact → projected latency for this batch.

    Measured at the moment projection completed (this function runs right
    after the create-only bulk), against each event's recorded ``@timestamp``
    (the source-fact moment). CloudWatch computes the p95/p99 the latency
    objectives are stated in — the emitter publishes raw observations, one
    value per event, never a pre-aggregated guess.
    """
    from datetime import datetime  # noqa: PLC0415

    now_ms = time.time() * 1000
    for event in events:
        raw = str(event.get("@timestamp", ""))
        try:
            moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        lag_ms = now_ms - moment.timestamp() * 1000
        if lag_ms >= 0:
            metrics.add_metric(name="PlaybackEventVisibleLagMs", unit="Milliseconds", value=lag_ms)


def process_records(
    records: list[dict[str, Any]], *, bucket: str, s3_client: Any, os_client: Any
) -> dict[str, Any]:
    """Journal-first pipeline for one SQS delivery (testable core)."""
    events = parse_batch(records)
    if not events:
        return {"journaled": 0, "created": 0, "duplicates": 0}

    manifests = journal_batch(events, bucket=bucket, s3_client=s3_client)
    projection = project_batch(events, os_client)
    _record_path_latency(events)
    return {
        "journaled": sum(m["received_event_count"] for m in manifests),
        "batches": len(manifests),
        **projection,
    }


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS entry point — journal then project one canonical-event batch."""
    if not _JOURNAL_BUCKET:
        raise RuntimeError("PLAYBACK_JOURNAL_BUCKET is not configured")
    result = process_records(
        event.get("Records", []),
        bucket=_JOURNAL_BUCKET,
        s3_client=_get_s3(),
        os_client=_get_os_client(),
    )
    # Nested payload: ``extra=result`` collides with reserved LogRecord
    # attributes ("created") and raises KeyError, failing the whole batch
    # AFTER it was journaled + projected — every delivery then redrives to
    # the DLQ. Found live on the first deployed map run.
    logger.info("Playback events journaled + projected", extra={"writer": result})
    return result
