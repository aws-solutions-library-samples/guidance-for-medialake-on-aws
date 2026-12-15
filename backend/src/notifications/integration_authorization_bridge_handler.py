"""Integration authorization → tenant-admin notification bridge.

Translates ``IntegrationReconnectRequired`` (``media-lake.connectors``) into one
notification per tenant administrator, delivered in process like every other bridge.
The connectors worker publishes it once per ``IntegrationAuthorizationLost``, after it
has marked the connectors that use the integration, and puts those connectors on the
event. The integration's OAuth sign-in can no longer be renewed, so those connectors
stop working once the access token they hold expires. An administrator has to sign in
again.

* **Recipients.** The tenant's administrators: the active members who hold ``*:*`` by
  role, team or direct grant. They are read from the Permissions service
  (``GET /permissions/tenant-admins``, signed as ``NotificationsService``), not from its
  tables. A failed lookup raises, so the queue retries the record; an answer of no
  administrators notifies nobody and says so in a metric.
* **Content.** Names the integration and lists the connectors (up to
  :data:`MAX_NAMED_CONNECTORS`, then a count), and links to the integrations page, where
  the sign-in is redone.
* **One notice per loss.** The producer publishes the loss once, when it marks the
  authorization lost, and the integration then leaves the refresh schedule: further
  refresh attempts publish nothing. The notice's ``event_id`` derives from the loss
  event's id, so a redelivery is the same notice and the idempotent write in
  :mod:`delivery` makes it a no-op. A sign-in followed by a new loss is a new event and
  notifies again.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from shared_utilities.api_helpers import to_snake_case_dict
from shared_utilities.directory import list_tenant_admin_ids

from bridge_common import (
    BridgePublishError,
    SourceEvent,
    publish_notification_request,
    require_bus_name,
    run_batch,
)
from models import NotificationPriority, NotificationType

logger = Logger()
tracer = Tracer()
metrics = Metrics()

DETAIL_TYPE = "IntegrationReconnectRequired"

#: Where the sign-in is redone (Workflows › Library › Integrations).
RECONNECT_PATH = "/workflows/integrations"


def _reconnect_url(integration_id: str) -> str:
    """The integrations page opened on this integration's detail, where Connect is."""
    return f"{RECONNECT_PATH}?integration={quote(integration_id, safe='')}"


#: Connector names written into the body before it says "and N more".
MAX_NAMED_CONNECTORS = 5

#: Administrators notified for one loss. A tenant with more is cut off, in sorted order,
#: with a metric rather than a silent drop.
MAX_ADMIN_RECIPIENTS = 50

#: Injection seam for the administrator lookup; patched in tests.
_list_tenant_admin_ids = list_tenant_admin_ids

#: Source principal for the signed Permissions read.
_SOURCE_SERVICE = "NotificationsService"


def _integration_label(detail: dict[str, Any]) -> str:
    return str(detail.get("integration_name") or detail.get("integration_id") or "An integration")


def _connector_names(detail: dict[str, Any]) -> tuple[list[str], int]:
    """The connector names the event lists, and how many connectors use the integration."""
    names: list[str] = []
    for entry in detail.get("connectors") or []:
        if isinstance(entry, dict):
            name = str(entry.get("name") or entry.get("connector_id") or "").strip()
            if name:
                names.append(name)
    count = detail.get("connector_count")
    return names, count if isinstance(count, int) and count >= len(names) else len(names)


def _copy(detail: dict[str, Any], connectors: list[str], total: int) -> tuple[str, str]:
    """Title and body: the integration, the account, the connectors, what to do."""
    label = _integration_label(detail)
    provider = str(detail.get("provider") or "").strip()
    account = str(detail.get("account_login") or "").strip()
    subject = f"The {provider.title()} integration {label}" if provider else f"Integration {label}"
    if account:
        subject += f" (signed in as {account})"

    if total == 0:
        uses = "No connector uses it right now."
    else:
        shown = connectors[:MAX_NAMED_CONNECTORS]
        more = total - len(shown)
        listed = ", ".join(shown) + (f" and {more} more" if more > 0 else "")
        noun = "connector" if total == 1 else "connectors"
        uses = (
            f"It is used by {total} {noun}: {listed}. "
            "They stop working once the current access token expires."
        )
    return (
        f"Sign-in lost for {label}",
        f"{subject} can no longer renew its sign-in. {uses} Reconnect it to restore access.",
    )


def _process_record(*, source: SourceEvent, bus_name: str) -> dict[str, int]:
    if source.detail_type != DETAIL_TYPE:
        logger.warning(
            "Unhandled connectors event detail-type", extra={"detail_type": source.detail_type}
        )
        return {"recipients": 0, "published": 0}
    detail = to_snake_case_dict(source.detail)
    tenant_id = detail.get("tenant_id") or ""
    integration_id = detail.get("integration_id") or ""
    if not tenant_id or not integration_id:
        logger.warning("Reconnect notice missing tenant_id or integration_id; skipping")
        return {"recipients": 0, "published": 0}

    found = _list_tenant_admin_ids(tenant_id, source_service=_SOURCE_SERVICE)
    if found is None:
        # A failed lookup is not "no administrators": retry the record.
        metrics.add_metric(
            name="IntegrationAuthorizationAdminLookupErrors", unit=MetricUnit.Count, value=1
        )
        raise BridgePublishError("the tenant administrators could not be read")
    admins = sorted(set(found))
    if not admins:
        logger.warning(
            "No active tenant administrator to notify",
            extra={"tenant_id": tenant_id, "integration_id": integration_id},
        )
        metrics.add_metric(name="IntegrationAuthorizationNoAdmins", unit=MetricUnit.Count, value=1)
        return {"recipients": 0, "published": 0}
    if len(admins) > MAX_ADMIN_RECIPIENTS:
        metrics.add_metric(
            name="IntegrationAuthorizationRecipientsCapped", unit=MetricUnit.Count, value=1
        )
        admins = admins[:MAX_ADMIN_RECIPIENTS]

    connectors, total = _connector_names(detail)
    title, body = _copy(detail, connectors, total)

    published = 0
    for admin in admins:
        delivered = publish_notification_request(
            bus_name=bus_name,
            source=source,
            tenant_id=tenant_id,
            recipient_user_id=admin,
            notification_type=NotificationType.INTEGRATION_AUTHORIZATION_LOST,
            # HIGH: a toast, because connectors stop working until someone acts.
            priority=NotificationPriority.HIGH,
            title=title,
            body=body,
            action_url=_reconnect_url(integration_id),
            actions=[
                {
                    "id": "reconnect",
                    "label": "Reconnect",
                    "kind": "navigate",
                    "url": _reconnect_url(integration_id),
                }
            ],
            metadata={
                "integration_id": integration_id,
                "integration_name": detail.get("integration_name") or "",
                "provider": detail.get("provider") or "",
                "reason": detail.get("reason") or "",
                "connector_count": total,
                "detail_type": source.detail_type,
            },
            correlation_id=detail.get("correlation_id"),
            group_key=f"integration-authorization-lost:{integration_id}",
            metrics=metrics,
        )
        if not delivered:
            metrics.add_metric(name="BridgePublishErrors", unit=MetricUnit.Count, value=1)
            raise BridgePublishError("notification delivery was not accepted")
        published += 1

    metrics.add_metric(name="IntegrationAuthorizationLostBridged", unit=MetricUnit.Count, value=1)
    logger.info(
        "Integration authorization loss bridged to tenant administrators",
        extra={
            "tenant_id": tenant_id,
            "integration_id": integration_id,
            "recipients": len(admins),
            "connectors": total,
        },
    )
    return {"recipients": len(admins), "published": published}


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Notify a tenant's administrators that an integration's sign-in was lost."""
    bus_name = require_bus_name(os.environ.get("EVENT_BUS_NAME", ""))
    return run_batch(event, bus_name=bus_name, process=_process_record, metrics=metrics)
