"""Me erasure worker: deletes a person's preferences when they leave.

The Me table holds only what a person chose (settings, favorites, recent assets,
search history, saved searches). This EventBridge worker removes it when the
person or their access goes away:

* ``media-lake.tenants`` / ``TenantDeletionRequested``: every
  ``TENANT#{t}#USER#*`` partition of the deleted tenant, found by key prefix (so
  members removed before the deletion are included), then a ``TenantDataErased``
  ack (``domain=me``) for the erasure verification.
* ``media-lake.tenants`` / ``MemberRemoved``: that member's
  ``TENANT#{t}#USER#{u}`` partition. Rejoining starts with fresh preferences.
* ``media-lake.users`` / ``UserDeleted``: the user's partition in that tenant and,
  when the identity itself was deleted (``identity_deleted``, default true), the
  person's own ``USER#{u}`` settings.

Events arrive through a queue (``BufferedSubscription``: rule → queue → this
Lambda), so nothing is lost if the function fails. A record that fails is
reported in ``batchItemFailures`` and redelivered, then dead-lettered; no erasure
is acknowledged with data left behind. Deleting is idempotent, so redelivery is
safe. A record that can never succeed (not JSON) is logged and dropped.
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Attr, Key
from domain.events import TenantDataErased

from shared_utilities import background_middleware, tenant_erasure
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

DEFAULT_TENANT_ID = "default"


def _table() -> Any:
    name = os.environ.get("ME_TABLE_NAME", "")
    if not name:
        # Fail loud so the retry + DLQ engage.
        raise RuntimeError("ME_TABLE_NAME not configured — cannot erase preferences")
    return boto3.resource("dynamodb").Table(name)


def _delete(table: Any, items: list[dict[str, Any]]) -> int:
    if items:
        with table.batch_writer() as batch:
            for item in items:
                batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
    return len(items)


def delete_partition(table: Any, pk: str) -> int:
    """Delete every item under ``pk``. Returns how many."""
    deleted = 0
    params: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(pk),
        "ProjectionExpression": "PK, SK",
        "ConsistentRead": True,
    }
    while True:
        response = table.query(**params)
        deleted += _delete(table, response.get("Items", []))
        if not response.get("LastEvaluatedKey"):
            return deleted
        params["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def erase_tenant(table: Any, tenant_id: str) -> int:
    """Delete every ``TENANT#{tenant_id}#USER#*`` partition. Returns how many items.

    A scan scoped by partition-key prefix: the Me table has no tenant index, and a
    tenant deletion is rare, so a full read beats a write-path index on every row.
    """
    prefix = f"TENANT#{tenant_id}#USER#"
    deleted = 0
    params: dict[str, Any] = {
        "FilterExpression": Attr("PK").begins_with(prefix),
        "ProjectionExpression": "PK, SK",
        "ConsistentRead": True,
    }
    while True:
        response = table.scan(**params)
        deleted += _delete(table, response.get("Items", []))
        if not response.get("LastEvaluatedKey"):
            return deleted
        params["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def _count(name: str, value: int = 1) -> None:
    metrics.add_metric(name=name, unit=MetricUnit.Count, value=value)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS batch of EventBridge envelopes → ``batchItemFailures`` for the ones that failed."""
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            envelope = json.loads(record.get("body") or "")
        except (TypeError, ValueError):
            logger.error("Dropping a record that is not an event", extra={"message_id": message_id})
            _count("MalformedRecordsDropped")
            continue
        try:
            process(envelope)
        except Exception:  # noqa: BLE001 — reported for redelivery, then the DLQ
            logger.exception("Erasure failed; will retry", extra={"message_id": message_id})
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}


def process(event: dict[str, Any]) -> None:
    """Erase what one EventBridge event says to erase. Raises on any failure."""
    detail_type = event.get("detail-type", "")
    detail = event.get("detail") or {}
    tenant_id = str(detail.get("tenant_id") or "")
    user_id = str(detail.get("user_id") or "")

    if detail_type == "TenantDeletionRequested":
        if not tenant_id or tenant_id == DEFAULT_TENANT_ID:
            logger.warning(
                "Not erasing preferences for this tenant", extra={"tenant_id": tenant_id}
            )
            return
        deleted = erase_tenant(_table(), tenant_id)
        logger.info(
            "Erased preferences for deleted tenant",
            extra={"tenant_id": tenant_id, "records_deleted": deleted},
        )
        _count("TenantPreferencesErased", deleted)
        tenant_erasure.publish_ack(
            TenantDataErased(
                tenant_id=tenant_id,
                records_deleted=deleted,
                erasure_contract_version=str(detail.get("erasure_contract_version", "1")),
            ),
            publish=publish_event,
        )
        return

    if detail_type not in ("MemberRemoved", "UserDeleted"):
        logger.warning("Ignoring unexpected event", extra={"detail_type": detail_type})
        return
    if not user_id:
        logger.warning(
            "Event carries no user_id; nothing to erase", extra={"detail_type": detail_type}
        )
        return

    table = _table()
    deleted = delete_partition(table, f"TENANT#{tenant_id}#USER#{user_id}") if tenant_id else 0
    if detail_type == "UserDeleted" and detail.get("identity_deleted", True) is not False:
        deleted += delete_partition(table, f"USER#{user_id}")
    logger.info(
        "Erased a person's preferences",
        extra={"detail_type": detail_type, "tenant_id": tenant_id, "records_deleted": deleted},
    )
    _count("PreferencesErased", deleted)
