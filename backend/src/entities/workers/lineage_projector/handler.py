"""Lineage Projector Lambda handler.

Consumes the contract-library lineage event families from SQS (via
EventBridge) and projects them into the Neptune run-graph as
idempotent openCypher MERGE statements:

- ``NodeRunStarted`` / ``NodeRunCompleted``  (source: media-lake.pipelines)
- ``AssetMetadataUpdated``                    (source: media-lake.assets)
- ``EntityMetadataUpdated``                   (source: media-lake.entities)
- ``MetadataAliasUpdated``                    (scope owners — alias moves)
- ``RepresentationRegistered``                (source: media-lake.assets)

Idempotency discipline:

- Vertex ids are deterministic functions of the run ids carried on the event
  (``domain.lineage_ids``), so re-delivery MERGEs onto the same vertex — a
  no-op, never a duplicate.
- Every referenced vertex is get-or-created as a stub, so events tolerate
  any arrival order (``Completed``-before-``Started`` included).
- No synchronous read-backs to source services: events are self-contained.

Registered in ``contracts/consumers.json`` as the entities projector; CI
change-control runs the contracts conformance suite whenever a schema under
``contracts/events/`` changes.

Returns ``batchItemFailures`` for partial batch retry; exhausted retries
land in the projector DLQ whose depth is alarmed (a watched queue),
alongside projector lag (oldest-message age on the source queue).
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from neptune_client import NeptuneClient

try:
    # Lambda runtime: the handler's directory is the import root.
    from projector import (
        project_alias_updated,
        project_embedding_set_ready,
        project_entity_created,
        project_execution_completed,
        project_execution_failed,
        project_execution_started,
        project_metadata_updated,
        project_model_invoked,
        project_node_run_completed,
        project_node_run_started,
        project_representation_registered,
    )
except ModuleNotFoundError:  # tests import as a package (backend/src/entities on path)
    from workers.lineage_projector.projector import (
        project_alias_updated,
        project_embedding_set_ready,
        project_entity_created,
        project_execution_completed,
        project_execution_failed,
        project_execution_started,
        project_metadata_updated,
        project_model_invoked,
        project_node_run_completed,
        project_node_run_started,
        project_representation_registered,
    )

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# Slow-query threshold for the projector's MERGE traffic.
SLOW_QUERY_TRAVERSAL_MS = 200

# Lineage event families this projector consumes. Must stay in sync with
# contracts/consumers.json (entities-projector) and the EventBridge rule in
# infra (EntityServiceStack LineageProjectorRule).
LINEAGE_EVENT_TYPES: list[str] = [
    "NodeRunStarted",
    "NodeRunCompleted",
    "AssetMetadataUpdated",
    "EntityMetadataUpdated",
    "MetadataAliasUpdated",
    "RepresentationRegistered",
    "ModelInvoked",
    "EmbeddingSetReady",
    "EntityCreated",
    # The pipelines service's run lifecycle: the only events naming a triggered
    # run's subject assets (PipelineRun -PROCESSED-> Asset) and its terminal status.
    "ExecutionStarted",
    "ExecutionCompleted",
    "ExecutionFailed",
]

# detail-type → pure derivation function (event detail → list of openCypher).
EVENT_PROJECTORS = {
    "NodeRunStarted": project_node_run_started,
    "NodeRunCompleted": project_node_run_completed,
    "AssetMetadataUpdated": project_metadata_updated,
    "EntityMetadataUpdated": project_metadata_updated,
    "MetadataAliasUpdated": project_alias_updated,
    "RepresentationRegistered": project_representation_registered,
    # The Models service's own record of a call; converges with writers' contributions
    # on the ModelInvocation vertex keyed on the invocation id.
    "ModelInvoked": project_model_invoked,
    # A vector set, the provenance-bearing unit of vectors.
    "EmbeddingSetReady": project_embedding_set_ready,
    # An entity a run created: its stamp (CONTRIBUTED_BY the calls that named it).
    "EntityCreated": project_entity_created,
    "ExecutionStarted": project_execution_started,
    "ExecutionCompleted": project_execution_completed,
    "ExecutionFailed": project_execution_failed,
}

# Neptune client — built lazily from NEPTUNE_ENDPOINT (the writer endpoint).
_neptune_client: NeptuneClient | None = None


def _get_neptune_client() -> NeptuneClient:
    """Return a module-level NeptuneClient, creating it on first call."""
    global _neptune_client  # noqa: PLW0603
    if _neptune_client is None:
        _neptune_client = NeptuneClient.from_env()
    return _neptune_client


async def _execute_all_and_close(client: NeptuneClient, queries: list[str], tenant_id: str) -> None:
    """Execute the statements sequentially, then close the HTTP transport.

    The handler calls :func:`asyncio.run` once per record; an
    ``httpx.AsyncClient`` binds its transport to the loop it is first used
    on, so the transport is closed each time to let the lazy ``_client``
    property rebuild it on the next loop (same trade-off as the
    GraphSyncWorker — correctness over connection reuse).
    """
    try:
        for query in queries:
            await client.execute_query(query, tenant_id=tenant_id)
    finally:
        await client.close()


def _run_queries(queries: list[str], tenant_id: str) -> None:
    """Execute openCypher statements synchronously, logging slow batches."""
    if not queries:
        return
    client = _get_neptune_client()
    start_ns = time.perf_counter_ns()
    try:
        asyncio.run(_execute_all_and_close(client, queries, tenant_id))
    finally:
        duration_ms = (time.perf_counter_ns() - start_ns) / 1_000_000
        if duration_ms > SLOW_QUERY_TRAVERSAL_MS * max(len(queries), 1):
            logger.warning(
                "Slow lineage projection batch",
                extra={
                    "duration_ms": duration_ms,
                    "query_count": len(queries),
                    "tenant_id": tenant_id,
                },
            )


def _validate_event_envelope(body: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """Validate the EventBridge envelope and extract required fields."""
    detail_type = body.get("detail-type")
    if not detail_type:
        raise ValueError("Missing required field 'detail-type' in event envelope")

    detail = body.get("detail")
    if not isinstance(detail, dict):
        raise ValueError("Missing or invalid 'detail' field in event envelope")

    tenant_id = detail.get("tenant_id")
    if not tenant_id:
        raise ValueError("Missing required field 'tenant_id' in event detail")

    return detail_type, detail, tenant_id


def _emit_projector_lag(body: dict[str, Any]) -> None:
    """Emit the projector-lag metric (event emission → projection) in ms.

    Uses the EventBridge envelope ``time`` field; missing/unparseable
    timestamps are skipped rather than failing the record.
    """
    event_time = body.get("time")
    if not event_time:
        return
    try:
        from datetime import UTC, datetime

        emitted = datetime.fromisoformat(str(event_time).replace("Z", "+00:00"))
        lag_ms = max((datetime.now(UTC) - emitted).total_seconds() * 1000, 0)
    except (ValueError, TypeError):
        return
    metrics.add_metric(name="ProjectorLag", unit=MetricUnit.Milliseconds, value=lag_ms)


@tracer.capture_method
def _process_record(record: dict[str, Any]) -> None:
    """Project one SQS record containing a lineage event envelope."""
    start_ns = time.perf_counter_ns()
    try:
        body = json.loads(record.get("body", ""))
        detail_type, detail, tenant_id = _validate_event_envelope(body)

        projector = EVENT_PROJECTORS.get(detail_type)
        if projector is None:
            raise ValueError(
                f"Unsupported lineage event type '{detail_type}'. "
                f"Supported types: {LINEAGE_EVENT_TYPES}"
            )

        logger.info(
            "Projecting lineage event",
            extra={
                "detail_type": detail_type,
                "tenant_id": tenant_id,
                "event_id": body.get("id", "unknown"),
            },
        )

        queries = projector(detail)
        _run_queries(queries, tenant_id)
        _emit_projector_lag(body)
    finally:
        duration_ms = (time.perf_counter_ns() - start_ns) / 1_000_000
        metrics.add_metric(
            name="ProcessingDuration", unit=MetricUnit.Milliseconds, value=duration_ms
        )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS batch handler for lineage projection events.

    Returns batchItemFailures for partial retry on individual message
    failures; successfully processed messages are deleted automatically.
    """
    records = event.get("Records", [])
    batch_item_failures: list[dict[str, str]] = []
    processed_count = 0

    for record in records:
        message_id = record.get("messageId", "")
        try:
            _process_record(record)
            processed_count += 1
        except json.JSONDecodeError as e:
            logger.error(
                "Malformed JSON in SQS record body",
                extra={
                    "message_id": message_id,
                    "error": str(e),
                    "body_preview": record.get("body", "")[:200],
                },
            )
            batch_item_failures.append({"itemIdentifier": message_id})
        except ValueError as e:
            logger.error(
                "Invalid lineage event structure",
                extra={
                    "message_id": message_id,
                    "error": str(e),
                    "body_preview": record.get("body", "")[:200],
                },
            )
            batch_item_failures.append({"itemIdentifier": message_id})
        except Exception as e:
            logger.exception(
                "Unexpected error projecting lineage event",
                extra={"message_id": message_id, "error": str(e)},
            )
            batch_item_failures.append({"itemIdentifier": message_id})

    metrics.add_metric(name="EventsProcessed", unit=MetricUnit.Count, value=processed_count)
    metrics.add_metric(name="EventsFailed", unit=MetricUnit.Count, value=len(batch_item_failures))

    logger.info(
        "Lineage projection batch complete",
        extra={
            "total_records": len(records),
            "processed": processed_count,
            "failures": len(batch_item_failures),
        },
    )

    return {"batchItemFailures": batch_item_failures}
