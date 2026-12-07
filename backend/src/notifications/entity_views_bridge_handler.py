"""Entity View → Notification bridge (the superseded-author page).

Translates ``media-lake.entities`` view-lifecycle events into notifications,
delivered in process like the reviews and pipeline bridges.

ONE routing rule, and it is deliberately narrow:

* ``EntityViewPublished`` / ``EntityViewRolledBack`` → the author of the version
  that was just replaced ("the view you published is no longer what readers
  see").

Everything else about the publish is silent. This bridge exists for the
re-adopt flow: an admin takes an upstream template release, the tenant's own
published view is superseded, and the person whose work was replaced finds out
from the product rather than from a reader's bug report.

## Why the event's own key presence is the whole suppression rule

``superseded_author`` is on the wire **only** when a prior ACTIVE view was
actually replaced, and the entities domain omits the key entirely for
SYSTEM-partition publishes (``domain/events.py`` — deploy-time hydration and
shipped-seed publishes never page anyone). So this bridge does not re-derive
"was this an installer publish?" from the tenant id, the scope or the principal:
the producer already decided, and a second decision here is a second place the
answer can differ. What is left to enforce locally is only what the producer
cannot know:

* a **service principal** has no inbox (``service:…`` — a template import
  publishes as the acting user, but a future automated republish would not);
* a **self-supersede** is not news (you replaced your own view seconds ago and
  are looking at the result).

A transient delivery failure fails the source record so the queue retries it;
the idempotent write makes the retry safe, so it cannot produce duplicate bells.

"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from shared_utilities.api_helpers import to_snake_case_dict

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

#: The views management surface — the row carries version history, the diff and
#: the re-adopt affordance, so it is the one place the recipient can act.
UI_BASE_PATH = "/settings/entity-views"

#: Detail types that can carry a supersede. Rollback re-promotes a prior version
#: and replaces whatever was ACTIVE, so it supersedes an author exactly as a
#: publish does — the entities domain already rides the same two fields on it.
SUPERSEDING_DETAIL_TYPES = frozenset({"EntityViewPublished", "EntityViewRolledBack"})

_events_client: Any = None


def _get_events_client() -> Any:
    global _events_client
    if _events_client is None:
        _events_client = boto3.client("events")
    return _events_client


def _is_human(principal: str | None) -> bool:
    """Whether a principal has an inbox at all.

    Two shapes, because the two fields that reach here are written by different
    conventions: the bus attributes a service as ``service:{id}``, while a stored
    ``created_by`` (which becomes ``superseded_author``) carries the BARE id — so a
    prefix test alone would happily address a notification to ``templates-service``.
    The named set is small and closed on purpose: every member is a platform actor
    that publishes into a partition, and inventing a heuristic (anything containing
    "service") would eventually silence a person.
    """
    if not principal:
        return False
    text = str(principal)
    return not text.startswith("service:") and text not in _PLATFORM_ACTORS


#: Bare stored-actor ids that are machines. ``system-installer`` is the deploy-time
#: hydration actor; ``templates-service`` is the import engine.
_PLATFORM_ACTORS = frozenset({"system-installer", "templates-service", "pipeline-hydration"})


def _action_url(detail: dict[str, Any]) -> str | None:
    entity_type_id = detail.get("entity_type_id")
    return f"{UI_BASE_PATH}?type={entity_type_id}" if entity_type_id else None


def _recipient(detail_type: str, detail: dict[str, Any]) -> str | None:
    """The one recipient, or ``None`` when this event is not news for anybody.

    Reads ``superseded_author`` rather than testing the partition: the producer
    omits the key for SYSTEM writes and for non-supersede publishes, so its
    presence *is* the signal (contract:
    ``contracts/events/entity-view-published.schema.json``).
    """
    if detail_type not in SUPERSEDING_DETAIL_TYPES:
        logger.warning(
            "Unhandled entity-view event detail-type", extra={"detail_type": detail_type}
        )
        return None
    author = detail.get("superseded_author")
    if not author or not isinstance(author, str):
        # A non-string here is a producer bug; refusing it (and letting the request
        # model reject anything else odd) beats minting a partition out of repr().
        return None
    if not _is_human(author):
        return None
    if author == _actor(detail):
        # You are looking at the result of your own publish.
        return None
    return author


def _actor(detail: dict[str, Any]) -> str | None:
    """Who did this, for the purpose of not telling them about themselves.

    ``acting_user`` FIRST, and that ordering is the whole point: ``performed_by`` is
    overwritten by the event helper with the TRANSPORT principal, so every
    import-driven publish reads ``service:templates-service`` — which can never equal
    a human ``superseded_author``, so the self-supersede check silently did nothing on
    the exact flow it was written for. The producer now rides the on-behalf-of human
    as ``acting_user`` when the two differ.
    """
    return detail.get("acting_user") or detail.get("performed_by")


def _copy(detail_type: str, detail: dict[str, Any]) -> tuple[str, str]:
    """Title and body. Names the TYPE, because that is what the recipient owns.

    The version numbers are both stated: "v3 replaced your v2" is actionable
    (the history panel offers a rollback to v2), where "your view was replaced"
    leaves the recipient to go and find out what happened.
    """
    entity_type_id = detail.get("entity_type_id") or "entity"
    superseded_version = detail.get("superseded_version")
    version = detail.get("version")
    was = f"v{superseded_version}" if superseded_version is not None else "your version"
    now = f"v{version}" if version is not None else "a new version"
    if detail_type == "EntityViewRolledBack":
        return (
            f"Your {entity_type_id} view was rolled back",
            f"The {entity_type_id} entity view was rolled back to {now}, "
            f"replacing {was}, which you published.",
        )
    return (
        f"Your {entity_type_id} view was superseded",
        f"A new version of the {entity_type_id} entity view ({now}) is now live, "
        f"replacing {was}, which you published.",
    )


def _process_record(*, source: SourceEvent, bus_name: str) -> int:
    detail_type = source.detail_type
    detail = to_snake_case_dict(source.detail)
    tenant_id = detail.get("tenant_id") or ""
    if not tenant_id:
        logger.warning(
            "Entity-view event missing tenant_id; skipping", extra={"detail_type": detail_type}
        )
        return 0

    recipient = _recipient(detail_type, detail)
    if recipient is None:
        return 0

    title, body = _copy(detail_type, detail)
    published = publish_notification_request(
        bus_name=bus_name,
        source=source,
        tenant_id=tenant_id,
        recipient_user_id=recipient,
        notification_type=NotificationType.ENTITY_VIEW_SUPERSEDED,
        priority=NotificationPriority.NORMAL,
        title=title,
        body=body,
        action_url=_action_url(detail),
        metadata={
            "entity_type_id": detail.get("entity_type_id") or "",
            "scope": detail.get("scope") or "",
            "version": detail.get("version"),
            "superseded_version": detail.get("superseded_version"),
            "detail_type": detail_type,
        },
        correlation_id=detail.get("correlation_id"),
        # Repeat supersedes of one entity type collapse into one group in the bell.
        group_key=f"entity-view-superseded:{detail.get('entity_type_id') or ''}",
        metrics=metrics,
    )
    if not published:
        metrics.add_metric(name="BridgePublishErrors", unit=MetricUnit.Count, value=1)
        raise BridgePublishError("NotificationRequested publish was not accepted")

    metrics.add_metric(name="EntityViewEventsBridged", unit=MetricUnit.Count, value=1)
    logger.info(
        "Entity-view supersede bridged",
        extra={
            "detail_type": detail_type,
            "tenant_id": tenant_id,
            "entity_type_id": detail.get("entity_type_id"),
            "published": published,
        },
    )
    return 1 if published else 0


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Bridge entity-view lifecycle events to ``NotificationRequested`` events."""
    bus_name = require_bus_name(os.environ.get("EVENT_BUS_NAME", ""))
    return run_batch(event, bus_name=bus_name, process=_process_record, metrics=metrics)
