"""Activate a provisioning tenant once its content indexes exist (design 7.5).

``POST /tenants`` writes the tenant as ``provisioning``. The indexes service reconciles the
tenant's ``assets``, ``entities`` and ``vectors`` indexes and announces each run with
``ContentIndexReconciled``. This worker records one step per family on the tenant row and,
when all three are recorded, moves the tenant to ``active`` and publishes
``TenantActivated``. Both writes are conditional, so concurrent announcements converge and
the event is published once. Later announcements (every sweep sends one) are no-ops.

Events arrive through a queue (``BufferedSubscription``). A record that fails is reported
in ``batchItemFailures`` and redelivered, then dead-lettered.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import TenantActivated
from domain.models import TenantStatus
from infra.repository import TenantRepository

from shared_utilities import background_middleware
from shared_utilities.events import publish_event
from shared_utilities.exceptions import MediaLakeError

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: One step per content index family. A tenant is active when all three are done.
STEP_BY_FAMILY: dict[str, str] = {
    "assets": "assets-index",
    "entities": "entities-index",
    "vectors": "vectors-index",
}
STEPS: frozenset[str] = frozenset(STEP_BY_FAMILY.values())

_repository: TenantRepository | None = None


def _repo() -> TenantRepository:
    global _repository
    if _repository is None:
        name = os.environ.get("TENANTS_TABLE_NAME", "")
        if not name:
            raise RuntimeError("TENANTS_TABLE_NAME is not configured")
        _repository = TenantRepository(name)
    return _repository


def process(event: dict[str, Any], *, repository: Any | None = None) -> str:
    """Record one announcement; returns what happened. Raises on any failure."""
    repo = repository or _repo()
    detail = event.get("detail") or {}
    tenant_id = str(detail.get("tenant_id") or "")
    step = STEP_BY_FAMILY.get(str(detail.get("family") or ""))
    if not tenant_id or step is None:
        logger.warning("Ignoring an announcement without a tenant or family", extra=detail)
        return "ignored"
    if str(detail.get("state") or "") != "active":
        return "not-active"

    tenant = repo.record_provisioning_step(tenant_id, step)
    if tenant is None:
        return "no-tenant"
    if tenant.status is not TenantStatus.PROVISIONING:
        return "already-settled"
    if not STEPS <= set(tenant.provisioning_done):
        return "waiting"
    if not repo.activate_if_provisioned(tenant_id, STEPS):
        return "already-settled"
    # Published after the conditional write won, so it goes out once. A failed publish
    # raises and the record is retried; the retry finds the tenant active and stops, so
    # the failure is logged loudly rather than silently re-sent.
    if publish_event(TenantActivated(tenant_id=tenant_id, provisioning_done=sorted(STEPS))) is None:
        raise MediaLakeError(
            f"TenantActivated for {tenant_id} was not published.",
            error_code="TENANT_ACTIVATED_NOT_PUBLISHED",
            status_code=500,
        )
    logger.info("Activated a provisioned tenant", extra={"tenant_id": tenant_id})
    return "activated"


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS batch of EventBridge envelopes -> ``batchItemFailures`` for the ones that failed."""
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            envelope = json.loads(record.get("body") or "")
        except (TypeError, ValueError):
            logger.error("Dropping a record that is not an event", extra={"message_id": message_id})
            continue
        try:
            process(envelope)
        except Exception:  # noqa: BLE001 - reported for redelivery, then the DLQ
            logger.exception("Activation failed; will retry", extra={"message_id": message_id})
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}
