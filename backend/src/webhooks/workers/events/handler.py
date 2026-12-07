"""Webhooks events worker — keeps endpoints and deliveries in step with pipelines.

Consumes, via SQS from the central bus:

* ``PipelineDeployed``  → activate this deploy's webhook-trigger endpoints (or pause
  them if the pipeline is deployed disabled); deactivate the pipeline's others.
* ``PipelineToggled``   → pause / resume the pipeline's trigger endpoints.
* ``PipelineDeleted``   → revoke every endpoint targeting the pipeline.
* ``ExecutionStarted``  (``trigger_source`` = webhooks) → delivery ``runStatus=started``.
* ``TriggerRejected``   (``trigger_source`` = webhooks) → delivery ``runStatus=rejected``.

The tenant always comes from the event detail, which the producing domain set from its
own records; every lookup is inside that tenant's partition.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.utilities.typing import LambdaContext

try:  # package import (tests) vs Lambda-flat (runtime)
    from webhooks.domain.management import ManagementService
    from webhooks.domain.models import PlatformWebhookLimits
    from webhooks.infra.aws_adapters import EventBridgePublisher, S3BodyStore, SecretsManagerReader
    from webhooks.infra.repositories import (
        DynamoDeliveryLedger,
        DynamoEndpointStore,
        DynamoSettingsStore,
        TtlCache,
    )
    from webhooks.infra.secret_store import SecretStore
except ImportError:  # pragma: no cover - Lambda runtime
    from domain.management import ManagementService
    from domain.models import PlatformWebhookLimits
    from infra.aws_adapters import EventBridgePublisher, S3BodyStore, SecretsManagerReader
    from infra.repositories import (
        DynamoDeliveryLedger,
        DynamoEndpointStore,
        DynamoSettingsStore,
        TtlCache,
    )
    from infra.secret_store import SecretStore

logger = Logger(service="webhooks-events")

WEBHOOK_TRIGGER_SOURCE = "media-lake.webhooks/WebhookReceived"

_service: ManagementService | None = None
_ledger: DynamoDeliveryLedger | None = None


def _deps() -> tuple[ManagementService, DynamoDeliveryLedger]:
    global _service, _ledger
    if _service is None or _ledger is None:
        table = os.environ["WEBHOOKS_TABLE"]
        _ledger = DynamoDeliveryLedger(table)
        _service = ManagementService(
            endpoints=DynamoEndpointStore(table, cache=TtlCache(0, 0)),
            settings=DynamoSettingsStore(table),
            secret_writer=SecretStore(table_name=table),
            secret_reader=SecretsManagerReader(),
            deliveries=_ledger,
            bodies=S3BodyStore(os.environ.get("WEBHOOKS_BODY_BUCKET", "")),
            publisher=EventBridgePublisher(os.environ.get("EVENT_BUS_NAME", "")),
            platform=PlatformWebhookLimits.model_validate_json(
                os.environ.get("WEBHOOKS_PLATFORM") or "{}"
            ),
        )
    return _service, _ledger


def handle_event(event: dict[str, Any], service: ManagementService, ledger: Any) -> str:
    """Apply one EventBridge event. Returns what was done (for logs/tests)."""
    detail_type = event.get("detail-type", "")
    detail = event.get("detail") or {}
    tenant_id = str(detail.get("tenant_id") or "")
    pipeline_id = str(detail.get("pipeline_id") or "")
    if not tenant_id:
        return "ignored:no_tenant"

    if detail_type == "PipelineDeployed" and pipeline_id:
        changed = service.on_pipeline_deployed(
            tenant_id,
            pipeline_id,
            [str(i) for i in detail.get("webhook_trigger_instance_ids") or []],
            active=bool(detail.get("active", True)),
        )
        return f"deployed:{len(changed)}"
    if detail_type == "PipelineToggled" and pipeline_id:
        changed = service.on_pipeline_toggled(
            tenant_id, pipeline_id, active=bool(detail.get("active"))
        )
        return f"toggled:{len(changed)}"
    if detail_type == "PipelineDeleted" and pipeline_id:
        changed = service.on_pipeline_deleted(tenant_id, pipeline_id)
        return f"deleted:{len(changed)}"

    if detail.get("trigger_source") != WEBHOOK_TRIGGER_SOURCE:
        return "ignored:not_webhook"
    if detail_type == "ExecutionStarted" and detail.get("execution_id"):
        found = ledger.mark_run(
            tenant_id=tenant_id,
            execution_id=str(detail["execution_id"]),
            run_status="started",
            reason="",
        )
        return "run:started" if found else "run:unknown"
    if detail_type == "TriggerRejected" and detail.get("execution_name"):
        found = ledger.mark_run(
            tenant_id=tenant_id,
            execution_id=str(detail["execution_name"]),
            run_status="rejected",
            reason=str(detail.get("reason") or ""),
        )
        return "run:rejected" if found else "run:unknown"
    return "ignored:unhandled"


def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS batch with partial failures: a bad record is retried, then dead-lettered."""
    service, ledger = _deps()
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        try:
            outcome = handle_event(json.loads(record.get("body") or "{}"), service, ledger)
            logger.info("webhooks event", extra={"outcome": outcome})
        except Exception:
            logger.exception("webhooks event failed", extra={"message_id": record.get("messageId")})
            failures.append({"itemIdentifier": record.get("messageId", "")})
    return {"batchItemFailures": failures}
