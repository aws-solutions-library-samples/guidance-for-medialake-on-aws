"""Comment → Notification bridge.

Translates ``media-lake.comments`` ``CommentCreated`` events into
``comment_mention`` notifications, delivered in process through :mod:`delivery`
(same as the other bridges). One rule: every **user**
mentioned on a comment (except the author) gets a ``comment_mention`` bell that
deep-links to the subject's comment.

v1 resolves ``user`` mentions directly from the event payload — no cross-service
call, so they always work. ``team`` mentions are expanded to their members here,
which DOES require a signed call to the Teams service and therefore two things
this Lambda's environment must supply:

1. ``PLATFORM_API_BASE_URL`` — the shared API endpoint, set by
   ``NotificationsStack``. Without it team expansion resolves to zero
   recipients.
2. A ``SERVICE#notifications-service`` identity holding ``teams.members:list``
   (seeded by ApiStack's service registry) — otherwise the signed call is
   authorized with an empty ceiling and 403s.

A transient delivery failure fails the source record so the queue retries it;
:mod:`delivery` applies each recipient's notification preferences (a user who
disabled ``comment_mention`` is not persisted/delivered). This bridge never
blocks the comment write — it runs off the event.

Subject → deep link:
  * ``asset``  → ``/assets/{id}?comment={commentId}``
  * ``entity`` → ``/entities/{id}?comment={commentId}`` (wired with the entities phase)
"""

from __future__ import annotations

import os
from typing import Any

import boto3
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

# Frontend detail routes per comment subject: `routes/_layout/assets/$assetId.tsx` and
# `routes/_layout/metadata/entities.$entityId.tsx`.
_SUBJECT_PATHS = {"asset": "/assets", "entity": "/metadata/entities"}

_events_client: Any = None


def _get_events_client() -> Any:
    global _events_client
    if _events_client is None:
        _events_client = boto3.client("events")
    return _events_client


def _deep_link(subject: dict[str, Any], comment_id: str) -> str | None:
    """Deep link for a comment on a platform ref.

    An asset or asset-segment subject links to the OWNING asset's detail page; a
    segment also carries ``seg=`` so the page opens on the extent. An
    entity links to the entity page.
    """
    kind = str(subject.get("kind") or "")
    if kind in ("asset", "asset_segment"):
        asset_id = str(subject.get("asset_id") or subject.get("assetId") or "")
        if not asset_id:
            return None
        seg = ""
        if kind == "asset_segment":
            try:
                from shared_utilities.refs import parse_ref, serialize_extent_param

                ref = parse_ref(_camel_ref(subject))
                seg = f"seg={serialize_extent_param(ref.extent)}&"
            except Exception:  # noqa: BLE001 — a link without the extent is still a link
                seg = ""
        return f"{_SUBJECT_PATHS['asset']}/{asset_id}?{seg}comment={comment_id}"
    if kind == "entity":
        entity_id = str(subject.get("entity_id") or subject.get("entityId") or "")
        return f"{_SUBJECT_PATHS['entity']}/{entity_id}?comment={comment_id}" if entity_id else None
    return None


def _camel_ref(subject: dict[str, Any]) -> dict[str, Any]:
    """The bridge snake_cases the whole detail; the ref parser wants its wire aliases back."""
    out: dict[str, Any] = {"kind": subject.get("kind")}
    if "asset_id" in subject or "assetId" in subject:
        out["assetId"] = subject.get("asset_id") or subject.get("assetId")
    if "entity_id" in subject or "entityId" in subject:
        out["entityId"] = subject.get("entity_id") or subject.get("entityId")
    extent = subject.get("extent")
    if isinstance(extent, dict):
        out["extent"] = _camel_extent(extent)
    return out


def _camel_extent(extent: dict[str, Any]) -> dict[str, Any]:
    kind = extent.get("kind")
    if kind == "time_range":
        time_range = extent.get("time_range") or extent.get("timeRange") or {}
        return {"kind": kind, "timeRange": time_range}
    if kind == "time_point":
        return {"kind": kind, "time": extent.get("time")}
    if kind == "page_range":
        return {
            "kind": kind,
            "pageStart": extent.get("page_start") or extent.get("pageStart"),
            "pageEnd": extent.get("page_end") or extent.get("pageEnd"),
        }
    if kind == "region":
        out: dict[str, Any] = {"kind": kind, "box": extent.get("box")}
        frame = extent.get("frame_time") or extent.get("frameTime")
        if frame is not None:
            out["frameTime"] = frame
        return out
    return extent


def _recipients(detail: dict[str, Any], *, tenant_id: str) -> list[str]:
    """De-duplicated recipient user ids from mentions, excluding the author.

    Expands ``user`` mentions directly and ``team`` mentions to their members
    via the shared directory client. Team-member resolution failures
    degrade to an empty member set for that team (never abort the batch).
    """
    author = detail.get("author_id") or ""
    seen: set[str] = set()
    out: list[str] = []

    def _add(uid: str) -> None:
        if uid and uid != author and uid not in seen:
            seen.add(uid)
            out.append(uid)

    for m in detail.get("mentions") or []:
        if not isinstance(m, dict):
            continue
        kind = m.get("kind")
        mid = m.get("id") or ""
        if not mid:
            continue
        if kind == "user":
            _add(mid)
        elif kind == "team" and tenant_id:
            for member_id in list_team_member_ids(
                tenant_id, mid, source_service="NotificationsService"
            ):
                _add(member_id)
    return out


def _copy(subject_type: str) -> tuple[str, str]:
    noun = subject_type or "item"
    return (
        "You were mentioned in a comment",
        f"Someone mentioned you in a comment on {'an' if noun[:1] in 'aeiou' else 'a'} {noun}.",
    )


def _process_record(*, source: SourceEvent, bus_name: str) -> int:
    if source.detail_type != "CommentCreated":
        return 0
    detail = to_snake_case_dict(source.detail)
    tenant_id = detail.get("tenant_id") or ""
    if not tenant_id:
        logger.warning("CommentCreated missing tenant_id; skipping")
        return 0

    recipients = _recipients(detail, tenant_id=tenant_id)
    if not recipients:
        return 0

    subject = detail.get("subject") if isinstance(detail.get("subject"), dict) else {}
    subject_kind = str(subject.get("kind") or "")
    subject_key = detail.get("subject_key") or ""
    comment_id = detail.get("comment_id") or ""
    action_url = _deep_link(subject, comment_id)
    title, body = _copy("asset" if subject_kind == "asset_segment" else subject_kind)

    published = 0
    failed = 0
    for recipient in recipients:
        if publish_notification_request(
            bus_name=bus_name,
            source=source,
            tenant_id=tenant_id,
            recipient_user_id=recipient,
            notification_type=NotificationType.COMMENT_MENTION,
            priority=NotificationPriority.NORMAL,
            title=title,
            body=body,
            action_url=action_url,
            metadata={
                "subject_kind": subject_kind,
                "subject_key": subject_key,
                "asset_id": detail.get("asset_id") or "",
                "comment_id": comment_id,
                "actor_id": detail.get("author_id") or "",
            },
            correlation_id=detail.get("correlation_id"),
            group_key=f"comment-mention:{comment_id}:{recipient}",
            metrics=metrics,
        ):
            published += 1
        else:
            failed += 1

    if failed:
        metrics.add_metric(name="BridgePublishErrors", unit=MetricUnit.Count, value=failed)
        raise BridgePublishError(f"{failed} NotificationRequested publishes were not accepted")

    metrics.add_metric(name="CommentMentionsBridged", unit=MetricUnit.Count, value=len(recipients))
    logger.info(
        "Comment mentions bridged",
        extra={
            "tenant_id": tenant_id,
            "subject_kind": subject_kind,
            "subject_key": subject_key,
            "comment_id": comment_id,
            "recipients": len(recipients),
            "published": published,
        },
    )
    return published


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Bridge ``CommentCreated`` events to ``comment_mention`` notifications."""
    bus_name = require_bus_name(os.environ.get("EVENT_BUS_NAME", ""))
    return run_batch(event, bus_name=bus_name, process=_process_record, metrics=metrics)
