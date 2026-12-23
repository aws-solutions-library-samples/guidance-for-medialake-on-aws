"""Token Refresh Scheduler — EventBridge scheduled Lambda.

Queues the integrations whose OAuth token is due for renewal. Due means: the token
expires within ``TOKEN_REFRESH_LEAD_SECONDS``, the lead the refresh worker also uses.
It reads the sparse refresh-schedule index (GSI4), which holds only integrations that
are signed in and have a refresh token, so it never scans the table. A message is
only a pointer (tenant and integration ids); the worker re-reads the record, takes
its lock and does nothing when the token is not due, so a duplicate message is
harmless.
"""

import json
import os
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Key
from domain.oauth_providers import (
    REFRESH_SCHEDULE_PK,
    SCHEDULE_TIME_FORMAT,
    TOKEN_REFRESH_LEAD_SECONDS,
)

from shared_utilities import background_middleware
from shared_utilities.sqs_send import send_message_batch

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_table = boto3.resource("dynamodb").Table(os.environ["INTEGRATIONS_TABLE_NAME"])
_sqs = boto3.client("sqs")
_queue_url = os.environ["TOKEN_REFRESH_QUEUE_URL"]

_PK_PREFIX = "TENANT#"
_PK_MARKER = "#INTEGRATION#"


def _due_items(cutoff: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {
        "IndexName": "GSI4",
        "KeyConditionExpression": Key("GSI4PK").eq(REFRESH_SCHEDULE_PK) & Key("GSI4SK").lte(cutoff),
        "ProjectionExpression": "PK",
    }
    while True:
        page = _table.query(**kwargs)
        items.extend(page.get("Items", []))
        last = page.get("LastEvaluatedKey")
        if not last:
            return items
        kwargs["ExclusiveStartKey"] = last


def _ids(pk: str) -> tuple[str, str] | None:
    """``TENANT#<t>#INTEGRATION#<i>`` as ``(t, i)``."""
    if not pk.startswith(_PK_PREFIX) or _PK_MARKER not in pk:
        return None
    tenant_id, integration_id = pk[len(_PK_PREFIX) :].split(_PK_MARKER, 1)
    return (tenant_id, integration_id) if tenant_id and integration_id else None


def _send(tenant_id: str, messages: list[dict[str, Any]]) -> int:
    """Send one tenant's messages ten at a time; returns how many entries failed."""
    failed = 0
    for resp in send_message_batch(_queue_url, messages, tenant_id=tenant_id, client=_sqs):
        for entry in resp.get("Failed") or []:
            logger.error("Could not queue a token refresh", extra={"entry_id": entry.get("Id")})
            failed += 1
    return failed


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, int]:  # noqa: ARG001
    cutoff = (datetime.now(UTC) + timedelta(seconds=TOKEN_REFRESH_LEAD_SECONDS)).strftime(
        SCHEDULE_TIME_FORMAT
    )
    by_tenant: dict[str, list[dict[str, Any]]] = {}
    total = 0
    for item in _due_items(cutoff):
        ids = _ids(str(item.get("PK", "")))
        if ids is None:
            logger.warning("Unrecognised key in the refresh schedule")
            continue
        by_tenant.setdefault(ids[0], []).append(
            {"body": json.dumps({"tenant_id": ids[0], "integration_id": ids[1]})}
        )
        total += 1

    failed = sum(_send(tenant_id, messages) for tenant_id, messages in by_tenant.items())

    queued = total - failed
    metrics.add_metric(name="TokenRefreshQueued", unit=MetricUnit.Count, value=queued)
    metrics.add_metric(name="TokenRefreshQueueFailed", unit=MetricUnit.Count, value=failed)
    logger.info("Token refresh schedule read", extra={"queued": queued, "failed": failed})
    return {"queued": queued, "failed": failed}
