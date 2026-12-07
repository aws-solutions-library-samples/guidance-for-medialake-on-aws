"""Delete a purged entity's Activity documents.

Triggered by ``EntityPurged`` from the purge saga, which runs outside the VPC and
holds no OpenSearch access; this function shares the relay's role, which writes
the Activity index. Idempotent: a repeat deletes nothing. A failure raises, so
EventBridge retries and then dead-letters the event.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra import activity_index

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    detail = event.get("detail") if isinstance(event.get("detail"), dict) else {}
    tenant_id = str(detail.get("tenant_id") or "")
    entity_id = str(detail.get("entity_id") or "")
    if event.get("detail-type") != "EntityPurged" or not (tenant_id and entity_id):
        raise ValueError("expected an EntityPurged event with tenant_id and entity_id")
    deleted = activity_index.delete_entity_documents(tenant_id, entity_id)
    metrics.add_metric(name="ActivityDocumentsPurged", unit=MetricUnit.Count, value=deleted)
    logger.info("purged Activity documents", extra={"entity_id": entity_id, "deleted": deleted})
    return {"entityId": entity_id, "deleted": deleted}
