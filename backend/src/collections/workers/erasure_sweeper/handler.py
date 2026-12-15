"""Erasure sweeper — erases a deleted tenant's Collections data and acknowledges it.

Triggered by ``TenantDeletionRequested`` through its SQS queue. The sweep itself is
``domain/erasure.py``: it deletes collections (with their items, rules and grant rows), types and
favorites, then the tenant's documents in both OpenSearch indexes and the tenant's folder in the Display
bucket, in phases checkpointed in one
row under the tenant's erasure key, and publishes ``TenantDataErased{domain: "collections",
erasure_contract_version}``, which Audit's verifier waits for (``EXPECTED_ERASURE_DOMAINS``).

A request that runs out of time fails its record: the queue redelivers it and the sweep resumes
from the checkpoint. A request that finished is harmless to repeat (it finds nothing and
acknowledges again). The Auth projection table is Auth's: this worker does not touch it.

Metrics: ``TenantErasuresCompleted``, ``TenantErasuresFailed``, ``ErasedCollections``,
``ErasedItems``, ``ErasedIndexDocuments``, ``ErasedDisplayObjects``.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from domain.erasure import DEFAULT_CONTRACT_VERSION, ErasureReport, TenantErasure

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: Stop starting work when this little time is left; the record then retries and resumes.
SAFETY_MARGIN_MS = 60_000

_cache: dict[str, Any] = {}


class MalformedRequestError(ValueError):
    """The record is not a ``TenantDeletionRequested`` with a tenant id."""


def build_erasure(tenant_id: str, should_stop) -> TenantErasure:
    """The tenant's sweeper over the real adapters. Tests replace this."""
    from infra.erasure_store import (
        DisplayArtEraser,
        EventBridgeErasureAck,
        OpenSearchTenantIndexes,
        TableErasureStore,
    )

    if "dynamodb" not in _cache:
        import boto3
        from opensearch_client import get_client

        _cache["dynamodb"] = boto3.resource("dynamodb")
        _cache["opensearch"] = get_client()
    return TenantErasure(
        store=TableErasureStore(
            os.environ["COLLECTIONS_TABLE_NAME"], tenant_id, dynamodb=_cache["dynamodb"]
        ),
        indexes=OpenSearchTenantIndexes(
            _cache["opensearch"],
            tenant_id,
            os.environ["OPENSEARCH_COLLECTION_INDEX"],
            os.environ["OPENSEARCH_COLLECTION_ITEMS_INDEX"],
        ),
        display_art=DisplayArtEraser(os.environ.get("DISPLAY_BUCKET", ""), tenant_id),
        ack=EventBridgeErasureAck(tenant_id),
        should_stop=should_stop,
    )


erasure_factory = build_erasure


def _request(record: dict[str, Any]) -> tuple[str, str]:
    envelope = json.loads(record["body"])
    detail = envelope.get("detail") if isinstance(envelope, dict) else None
    detail_type = str((envelope or {}).get("detail-type") or "")
    if detail_type != "TenantDeletionRequested" or not isinstance(detail, dict):
        raise MalformedRequestError(f"not a TenantDeletionRequested: {detail_type!r}")
    tenant_id = str(detail.get("tenant_id") or "").strip()
    if not tenant_id:
        raise MalformedRequestError("TenantDeletionRequested has no tenant_id")
    return tenant_id, str(detail.get("erasure_contract_version") or DEFAULT_CONTRACT_VERSION)


@logger.inject_lambda_context
@tracer.capture_lambda_handler(capture_response=False)
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Erase the tenants of a batch. Returns ``batchItemFailures``."""

    def should_stop() -> bool:
        remaining = getattr(context, "get_remaining_time_in_millis", None)
        return bool(remaining and remaining() < SAFETY_MARGIN_MS)

    failures: list[dict[str, str]] = []
    completed = 0
    totals: dict[str, int] = {}
    for record in event.get("Records", []):
        message_id = record.get("messageId")
        try:
            tenant_id, version = _request(record)
            report: ErasureReport = erasure_factory(tenant_id, should_stop).run(
                contract_version=version
            )
        except Exception:  # noqa: BLE001 - the record retries and resumes, then reaches the DLQ
            logger.exception("Tenant erasure did not finish", extra={"message_id": message_id})
            if message_id:
                failures.append({"itemIdentifier": message_id})
            continue
        completed += 1
        logger.info(
            "Tenant erased",
            extra={"tenant_id": tenant_id, "resumed_from": report.resumed_from, **report.counts},
        )
        for name, n in report.counts.items():
            totals[name] = totals.get(name, 0) + n

    metrics.add_metric(name="TenantErasuresCompleted", unit=MetricUnit.Count, value=completed)
    metrics.add_metric(name="TenantErasuresFailed", unit=MetricUnit.Count, value=len(failures))
    for name, metric in (
        ("collections", "ErasedCollections"),
        ("items", "ErasedItems"),
        ("index_documents", "ErasedIndexDocuments"),
        ("display_objects", "ErasedDisplayObjects"),
    ):
        metrics.add_metric(name=metric, unit=MetricUnit.Count, value=totals.get(name, 0))
    return {"batchItemFailures": failures}
