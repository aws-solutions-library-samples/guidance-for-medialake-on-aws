"""Collection grant → Notification bridge.

Translates the Collections service's ``CollectionGranted`` event
(``media-lake.collections``) into ``collection_granted`` notifications for the
people who were just given access. The event carries the collection name and the
single grantee (``grantee.kind`` = ``user`` | ``team``), so no call back to
Collections is needed. Rules:

* a ``user`` grantee gets one notification;
* a ``team`` grantee's members each get one, resolved through the shared
  directory client (``GET /teams/{id}/members``, the same path the comment
  mention bridge uses), sorted and capped at :data:`MAX_TEAM_RECIPIENTS` so a
  redelivered record notifies the same people; a team that cannot be resolved
  notifies nobody (never aborts the record);
* the actor (``granted_by``) is never notified of their own grant;
* a tenant-wide grant emits no event and any other grantee kind is ignored;
* ``CollectionGrantRevoked`` is deliberately NOT consumed: losing access is
  visible where the access was used, and the rule does not match it.

Idempotency: :mod:`delivery` keys the write on the platform ``event_id`` (see
:mod:`bridge_common`) plus the recipient, so a relayed duplicate or a retried
record writes nothing twice. :mod:`delivery` also applies each recipient's
notification preferences. A transient delivery failure fails the source record
so the queue retries it.

Copy is plain English like the other bridges: the notification row stores the
rendered title and body, and the backend has no locale per recipient.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from shared_utilities.api_helpers import to_snake_case_dict
from shared_utilities.directory import list_team_member_ids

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

#: Upper bound on notifications minted for one team grant.
MAX_TEAM_RECIPIENTS = 200


def _recipients(grantee: dict[str, Any], *, tenant_id: str, actor: str) -> list[str]:
    """Distinct recipient user ids for the grantee, never including the actor."""
    kind = grantee.get("kind")
    grantee_id = str(grantee.get("id") or "")
    if not grantee_id:
        return []
    if kind == "user":
        ids = [grantee_id]
    elif kind == "team":
        ids = list_team_member_ids(tenant_id, grantee_id, source_service="NotificationsService")
    else:
        return []
    distinct = sorted({str(i) for i in ids if i and i != actor})
    if len(distinct) > MAX_TEAM_RECIPIENTS:
        logger.warning(
            "Team grant recipients truncated",
            extra={"team_id": grantee_id, "members": len(distinct), "cap": MAX_TEAM_RECIPIENTS},
        )
        metrics.add_metric(
            name="CollectionGrantRecipientsTruncated", unit=MetricUnit.Count, value=1
        )
        distinct = distinct[:MAX_TEAM_RECIPIENTS]
    return distinct


def _process_record(*, source: SourceEvent, bus_name: str) -> int:
    if source.detail_type != "CollectionGranted":
        return 0
    detail = to_snake_case_dict(source.detail)
    tenant_id = detail.get("tenant_id") or ""
    collection_id = detail.get("collection_id") or ""
    grantee = detail.get("grantee")
    if not tenant_id or not collection_id or not isinstance(grantee, dict):
        logger.warning("CollectionGranted missing tenant, collection or grantee; skipping")
        return 0

    actor = str(detail.get("granted_by") or "")
    recipients = _recipients(grantee, tenant_id=tenant_id, actor=actor)
    if not recipients:
        return 0

    name = str(detail.get("collection_name") or "a collection")
    level = str(detail.get("level") or "")
    title = "You were given access to a collection"
    body = f"You now have {level} access to the collection \u201c{name}\u201d."
    if grantee.get("kind") == "team":
        body = f"Your team now has {level} access to the collection \u201c{name}\u201d."
    action_url = f"/collections/{quote(str(collection_id), safe='')}"

    failed = 0
    published = 0
    for recipient in recipients:
        if publish_notification_request(
            bus_name=bus_name,
            source=source,
            tenant_id=tenant_id,
            recipient_user_id=recipient,
            notification_type=NotificationType.COLLECTION_GRANTED,
            priority=NotificationPriority.NORMAL,
            title=title,
            body=body,
            action_url=action_url,
            metadata={
                "collection_id": collection_id,
                "level": level,
                "grantee_kind": grantee.get("kind"),
                "actor_id": actor,
            },
            correlation_id=detail.get("correlation_id"),
            group_key=f"collection-grant:{collection_id}:{recipient}",
            metrics=metrics,
        ):
            published += 1
        else:
            failed += 1

    if failed:
        metrics.add_metric(name="BridgePublishErrors", unit=MetricUnit.Count, value=failed)
        raise BridgePublishError(f"{failed} collection grant notifications were not accepted")

    metrics.add_metric(name="CollectionGrantsBridged", unit=MetricUnit.Count, value=published)
    logger.info(
        "Collection grant bridged",
        extra={
            "tenant_id": tenant_id,
            "collection_id": collection_id,
            "grantee_kind": grantee.get("kind"),
            "recipients": len(recipients),
        },
    )
    return published


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Bridge ``CollectionGranted`` events to ``collection_granted`` notifications."""
    bus_name = require_bus_name(os.environ.get("EVENT_BUS_NAME", ""))
    return run_batch(event, bus_name=bus_name, process=_process_record, metrics=metrics)
