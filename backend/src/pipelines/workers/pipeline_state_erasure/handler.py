"""Pipeline state erasure — the state store's subscriber to the tenant cascade delete.

When a tenant deletion is approved, the tenants domain publishes
``media-lake.tenants`` / ``TenantDeletionRequested``. This EventBridge-triggered
worker erases the tenant's part of the pipeline state store (pipeline): every trigger and state row of every pipeline the tenant ever had, and every
overflow object under ``pipeline-state/{tenant}/`` in the runtime-data bucket.
It then acks ``TenantDataErased`` with domain ``pipeline-state``.

Pipeline ids come from one read-only ``Query`` of the tenant's partition of the
pipelines table: live pipeline rows (``PIPELINE#{id}…``) and the name-history rows
a deleted pipeline leaves behind (``TOMBSTONE#pipeline#{id}``,
``NAMEREV#pipeline#{id}#…``), so deleted pipelines are erased too. The pipelines
table itself is not erased here, and the ack never claims it is.

``PipelineStateRepository.erase_tenant`` then deletes each pipeline's trigger
partition and all 16 possible state shards and its overflow prefix, and finishes
with a tenant-filtered leftover ``Scan`` and a listing of the tenant prefix: the
completeness check for rows of a pipeline id no read found.

Failure: an incomplete erasure raises, so the EventBridge target retries and its
dead-letter queue keeps a poison event. The ack is published only after every
delete finished, so the audit verifier reports a missing ack rather than a false
"erased". On this path a run still executing can rewrite a state row after the
pass; such a row expires by its TTL ("If this spec lands first").

The ``default`` tenant is never erased.
"""

from __future__ import annotations

import os
import time
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Key
from domain.events import PipelineStateTenantErased

from shared_utilities import background_middleware, tenant_erasure
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

__all__ = ["handler", "tenant_pipeline_ids"]

#: The default tenant cannot be deleted (guard); never erase it even if a
#: malformed event names it.
DEFAULT_TENANT_ID = "default"

#: Seconds kept back from the Lambda timeout for the ack and the error report.
_DEADLINE_MARGIN_SECONDS = 20

#: Sort-key families of the pipelines table that carry a pipeline id. Versions,
#: drafts and aliases are ``PIPELINE#{id}#…``; a deleted pipeline keeps its
#: ``TOMBSTONE#pipeline#{id}`` and ``NAMEREV#pipeline#{id}#{rev}`` rows.
_ID_PREFIXES: tuple[tuple[str, int], ...] = (
    ("PIPELINE#", 1),
    ("TOMBSTONE#pipeline#", 2),
    ("NAMEREV#pipeline#", 2),
)

_pipelines_table: Any = None
_state_repo: Any = None


def _table() -> Any:
    global _pipelines_table  # noqa: PLW0603
    if _pipelines_table is None:
        import boto3  # noqa: PLC0415

        _pipelines_table = boto3.resource(
            "dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1")
        ).Table(os.environ["PIPELINES_TABLE_NAME"])
    return _pipelines_table


def _repository() -> Any:
    global _state_repo  # noqa: PLW0603
    if _state_repo is None:
        from infra.pipeline_state_repository import PipelineStateRepository  # noqa: PLC0415

        _state_repo = PipelineStateRepository(
            os.environ.get("TRIGGER_STATE_TABLE", ""),
            bucket=os.environ.get("RUNTIME_DATA_BUCKET", ""),
        )
    return _state_repo


def _pipeline_id_of(sk: str) -> str:
    for prefix, index in _ID_PREFIXES:
        if sk.startswith(prefix):
            parts = sk.split("#")
            return parts[index] if len(parts) > index else ""
    return ""


def tenant_pipeline_ids(table: Any, tenant_id: str) -> set[str]:
    """Every pipeline id the tenant's partition of the pipelines table names.

    Deleted pipelines included (tombstones and name-history rows). Pages to the
    end: a short read here would leave a deleted pipeline's rows to the leftover
    scan only.
    """
    ids: set[str] = set()
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(f"TENANT#{tenant_id}"),
        "ProjectionExpression": "SK",
    }
    while True:
        resp = table.query(**kwargs)
        for item in resp.get("Items", []):
            pipeline_id = _pipeline_id_of(str(item.get("SK", "")))
            if pipeline_id:
                ids.add(pipeline_id)
        last = resp.get("LastEvaluatedKey")
        if not last:
            return ids
        kwargs["ExclusiveStartKey"] = last


class PipelineStateErasureIncomplete(RuntimeError):
    """The erasure did not finish; raised so the EventBridge target retries."""


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """EventBridge handler: erase a deleted tenant's pipeline state, then ack."""
    detail = event.get("detail") or {}
    tenant_id = str(detail.get("tenant_id") or "")
    contract_version = str(detail.get("erasure_contract_version") or "1")

    if not tenant_id:
        logger.warning("TenantDeletionRequested without a tenant_id; nothing to erase")
        metrics.add_metric(name="TenantErasureSkipped", unit=MetricUnit.Count, value=1)
        return {"erased": False, "reason": "missing_tenant_id"}
    if tenant_id == DEFAULT_TENANT_ID:
        logger.error("Refusing to erase the default tenant's pipeline state")
        metrics.add_metric(name="TenantErasureRefused", unit=MetricUnit.Count, value=1)
        return {"erased": False, "reason": "default_tenant"}

    pipeline_ids = tenant_pipeline_ids(_table(), tenant_id)
    # Stop short of the Lambda timeout so an unfinished pass is reported (and
    # retried) instead of the invocation being killed mid-batch.
    remaining_ms = int(getattr(_context, "get_remaining_time_in_millis", lambda: 0)() or 0)
    deadline = (
        time.monotonic() + max(1.0, remaining_ms / 1000 - _DEADLINE_MARGIN_SECONDS)
        if remaining_ms
        else None
    )
    result = _repository().erase_tenant(tenant_id, pipeline_ids, deadline=deadline)
    if not result.complete:
        logger.error(
            "Pipeline state erasure incomplete; the event will be retried",
            extra={
                "tenant_id": tenant_id,
                "rows_deleted": result.rows,
                "objects_deleted": result.objects,
                "errors": result.errors[:5],
            },
        )
        metrics.add_metric(name="PipelineStateErasureIncomplete", unit=MetricUnit.Count, value=1)
        raise PipelineStateErasureIncomplete(
            f"pipeline state erasure of tenant {tenant_id} incomplete: {result.errors[:1]}"
        )

    metrics.add_metric(
        name="TenantPipelineStateRowsErased", unit=MetricUnit.Count, value=result.rows
    )
    logger.info(
        "Erased the pipeline state of a deleted tenant",
        extra={
            "tenant_id": tenant_id,
            "pipelines": len(pipeline_ids),
            "rows_deleted": result.rows,
            "objects_deleted": result.objects,
        },
    )
    tenant_erasure.publish_ack(
        PipelineStateTenantErased(
            tenant_id=tenant_id,
            items_deleted=result.rows,
            objects_deleted=result.objects,
            pipelines_erased=len(pipeline_ids),
            erasure_contract_version=contract_version,
        ),
        publish=publish_event,
    )
    return {
        "erased": True,
        "tenant_id": tenant_id,
        "items_deleted": result.rows,
        "objects_deleted": result.objects,
    }
