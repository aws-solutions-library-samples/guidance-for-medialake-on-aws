"""Integration authorization consumer — shows "reconnect" on the connectors that need it.

Triggered by an SQS queue that a rule on the central bus feeds (a buffered subscription,
so an event the function cannot process is retried and then dead-lettered, not lost):

* ``IntegrationAuthorizationLost`` (``media-lake.integrations``): the integration's
  provider refused its refresh token, or its new tokens could not be stored. Every
  connector of the tenant whose settings name that integration gets
  ``authorization = {state: lost, integration_id, at}``.
* ``CredentialRotated`` with reason ``oauth_sign_in``: the user signed in again.
  The marker is removed from every connector that carries it for that integration.

Each change is also published as ``ConnectorHealthChanged`` (the connector health
path), so a listener sees the connector's state move. The connector's ``status`` is
left alone: its worker keeps running on the access token until it expires. Nothing
secret is read or written.

A loss is also announced once as ``IntegrationReconnectRequired`` (``media-lake.connectors``),
carrying the connectors that use the integration, because this worker is the one place that
knows them. The notifications service turns it into a notice to the tenant's administrators.
The event's id derives from the loss event's id, so a redelivery of the same loss publishes
the same notice, which the notifications service delivers once.
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Key

from shared_utilities.events import publish_detail

try:  # pragma: no cover - runtime path (domain layer unpacks at root)
    from domain.integration_authorization import (
        SOURCE,
        AuthorizationChange,
        marker,
        parse_event,
        references_integration,
    )
    from domain.keys import tenant_gsi1pk
except ImportError:  # pragma: no cover - test path (backend/src root)
    from connectors.domain.integration_authorization import (
        SOURCE,
        AuthorizationChange,
        marker,
        parse_event,
        references_integration,
    )
    from connectors.domain.keys import tenant_gsi1pk

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_dynamodb = boto3.resource("dynamodb")


def _table() -> Any:
    return _dynamodb.Table(os.environ["CONNECTORS_TABLE"])


def _event_bus() -> str:
    return os.environ.get("EVENT_BUS_NAME", "")


@tracer.capture_method
def _tenant_connectors(tenant_id: str) -> list[dict[str, Any]]:
    """The tenant's live connector records (GSI1 projects every attribute)."""
    table = _table()
    items: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {
        "IndexName": "GSI1",
        "KeyConditionExpression": Key("GSI1PK").eq(tenant_gsi1pk(tenant_id)),
        "Limit": 100,  # a page; the loop below reads them all
    }
    while True:
        page = table.query(**kwargs)
        items.extend(
            i
            for i in page.get("Items", [])
            if i.get("SK") == "INFO" and i.get("status") != "deleted"
        )
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _write_lost(item: dict[str, Any], change: AuthorizationChange) -> bool:
    """Mark ``item``; ``False`` when a newer marker is already there."""
    try:
        _table().update_item(
            Key={"PK": item["PK"], "SK": "INFO"},
            UpdateExpression="SET #a = :marker",
            ConditionExpression=(
                "attribute_exists(PK) AND #s <> :deleted AND "
                "(attribute_not_exists(#a) OR #a.#at <= :at)"
            ),
            ExpressionAttributeNames={"#a": "authorization", "#s": "status", "#at": "at"},
            ExpressionAttributeValues={
                ":marker": marker(change),
                ":deleted": "deleted",
                ":at": change.at,
            },
        )
        return True
    except _table().meta.client.exceptions.ConditionalCheckFailedException:
        return False


def _write_restored(item: dict[str, Any], change: AuthorizationChange) -> bool:
    """Clear ``item``'s marker for this integration; ``False`` when it is not there."""
    try:
        _table().update_item(
            Key={"PK": item["PK"], "SK": "INFO"},
            UpdateExpression="REMOVE #a",
            ConditionExpression="#a.integration_id = :iid AND #a.#at <= :at",
            ExpressionAttributeNames={"#a": "authorization", "#at": "at"},
            ExpressionAttributeValues={":iid": change.integration_id, ":at": change.at},
        )
        return True
    except _table().meta.client.exceptions.ConditionalCheckFailedException:
        return False


def _publish_health(item: dict[str, Any], change: AuthorizationChange) -> None:
    """Same shape the alarm worker publishes for ``ConnectorHealthChanged``."""
    connector_id = str(item.get("connector_id") or "")
    publish_detail(
        "media-lake.connectors",
        "ConnectorHealthChanged",
        {
            "connectorId": connector_id,
            "tenantId": change.tenant_id,
            "previousState": "OK" if change.lost else "RECONNECT",
            "newState": "RECONNECT" if change.lost else "OK",
            "newStatus": item.get("status", "active"),
            "alarmName": "",
            "reason": (
                f"integration {change.integration_id} needs a new sign-in"
                if change.lost
                else f"integration {change.integration_id} signed in again"
            ),
        },
        tenant_id=change.tenant_id,
        event_bus_name=_event_bus() or None,
    )


#: Connectors named on one reconnect notice; ``connector_count`` carries the true number.
MAX_NOTICE_CONNECTORS = 50


def _publish_reconnect_required(change: AuthorizationChange, using: list[dict[str, Any]]) -> None:
    """Announce the loss once, with the connectors that use the integration.

    Contract: ``contracts/events/integration-reconnect-required.schema.json``. Raises when
    the bus rejects it, so the queue retries the record: the marking above is conditional
    and the event id is stable, so the retry cannot double anything.
    """
    ordered = sorted(
        (
            {"connector_id": str(i.get("connector_id") or ""), "name": str(i.get("name") or "")}
            for i in using
        ),
        key=lambda c: (c["name"].lower(), c["connector_id"]),
    )
    detail: dict[str, Any] = {
        "tenant_id": change.tenant_id,
        "integration_id": change.integration_id,
        "reason": change.reason,
        "occurred_at": change.at,
        "connector_count": len(ordered),
        "connectors": ordered[:MAX_NOTICE_CONNECTORS],
    }
    for key in ("integration_name", "provider", "account_login"):
        if getattr(change, key):
            detail[key] = getattr(change, key)
    if change.event_id:
        detail["event_id"] = f"reconnect:{change.event_id}"
    published = publish_detail(
        "media-lake.connectors",
        "IntegrationReconnectRequired",
        detail,
        tenant_id=change.tenant_id,
        event_bus_name=_event_bus() or None,
    )
    if published is None and _event_bus():
        raise RuntimeError("IntegrationReconnectRequired was not accepted by the bus")


@tracer.capture_method
def apply(change: AuthorizationChange) -> dict[str, int]:
    """Apply one change to the tenant's connectors; returns what happened."""
    changed = 0
    connectors = _tenant_connectors(change.tenant_id)
    using: list[dict[str, Any]] = []
    for item in connectors:
        if change.lost and not references_integration(item.get("config"), change.integration_id):
            continue
        if change.lost:
            using.append(item)
        if not change.lost and (item.get("authorization") or {}).get("integration_id") != (
            change.integration_id
        ):
            continue
        write = _write_lost if change.lost else _write_restored
        if write(item, change):
            changed += 1
            _publish_health(item, change)
            logger.info(
                "Connector authorization state changed",
                extra={
                    "connector_id": item.get("connector_id"),
                    "integration_id": change.integration_id,
                    "lost": change.lost,
                },
            )
    if change.lost:
        _publish_reconnect_required(change, using)
    return {"connectors": len(connectors), "changed": changed}


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    failures: list[dict[str, str]] = []
    changed = 0
    for record in event.get("Records", []):
        try:
            change = parse_event(json.loads(record.get("body") or "{}"))
            if change is None:
                logger.info("Ignoring an event that is not an authorization change")
                continue
            changed += apply(change)["changed"]
        except Exception:  # noqa: BLE001 - retried, then dead-lettered
            logger.exception(
                "Authorization change failed", extra={"message_id": record.get("messageId")}
            )
            failures.append({"itemIdentifier": record.get("messageId", "")})
    metrics.add_metric(name="ConnectorAuthorizationChanges", unit=MetricUnit.Count, value=changed)
    return {"batchItemFailures": failures}


__all__ = ["SOURCE", "apply", "handler"]
