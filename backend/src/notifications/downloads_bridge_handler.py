"""Downloads and storage-tiering → Notification bridge (owner-scoped).

Translates the Asset Service's download lifecycle events (``media-lake.assets``
``DownloadRestoreStarted`` / ``DownloadReady`` / ``DownloadFailed``) into
notifications for the user who asked for the download — and only that user.
:mod:`delivery` applies their preferences (bell, toast) as for any other
notification.

The same bridge carries the storage-tiering events of the same source
: ``ArchiveRetrievalCompleted`` tells
the requester a retrieval is readable (a twelve-hour Deep Archive wait should not need an
open tab), ``StorageTierChanged`` that a placement landed, ``StorageTierRequestFailed``
that one did not, and ``StorageTierBulkCompleted`` the counts of a bulk placement. Each
links to the asset (or the bulk on ``/me``); ``group_key = storage:{request_id}``.

Every notification for one job shares ``group_key = download:{job_id}`` and links to
``/?activity={job_id}``: the Bin panel's Activity side, opened on that job, on whatever
page the user is on (the UI opens it in place from the bell or a toast). The link, not
the notification, is the durable handle: dismissing the notification leaves the job in
Activity and in the profile page's history until it expires, and its Download button
mints a fresh URL there.
No URL ever rides a notification — it would be stale by the time it was read.

A transient delivery failure fails the source record so the queue retries it.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote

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

#: The profile page lists the user's downloads; ``download`` selects one.
#: Opens the Bin panel's Activity side on the job (the UI handles it on any page).
UI_ACTIVITY_PARAM = "activity"
#: Starts the download of a ready job where the user is (the UI mints the URL).
UI_DOWNLOAD_PARAM = "download"

_events_client: Any = None


def _get_events_client() -> Any:
    global _events_client
    if _events_client is None:
        _events_client = boto3.client("events")
    return _events_client


def _size(n: int) -> str:
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{n} B"


def _duration(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} min"
    hours = minutes / 60
    return f"{hours:.0f} h" if hours < 48 else f"{hours / 24:.0f} days"


def _build_template(
    detail_type: str, detail: dict[str, Any]
) -> tuple[NotificationType, NotificationPriority, str, str] | None:
    """Return ``(type, priority, title, body)`` for the owner, or ``None``."""
    name = detail.get("name") or "Your download"

    if detail_type == "DownloadRestoreStarted":
        low = int(detail.get("eta_min_minutes") or 0)
        high = int(detail.get("eta_max_minutes") or 0)
        count = int(detail.get("restore_count") or 0)
        window = f"{_duration(low)}–{_duration(high)}" if high else "a while"
        return (
            NotificationType.DOWNLOAD_RESTORE_STARTED,
            NotificationPriority.NORMAL,
            "Restoring archived files",
            (
                f"{count} archived file(s) in {name!r} are being restored "
                f"({detail.get('retrieval_tier') or 'Standard'} retrieval, usually {window}). "
                "We'll let you know when the download is ready."
            ),
        )

    if detail_type == "DownloadReady":
        files = int(detail.get("file_count") or 0)
        size = _size(int(detail.get("total_bytes") or 0))
        return (
            NotificationType.JOB_COMPLETED,
            NotificationPriority.NORMAL,
            "Download ready",
            f"{name!r} is ready to download ({files} file(s), {size}).",
        )

    if detail_type == "DownloadFailed":
        reason = detail.get("error_message") or "see the download for details"
        return (
            NotificationType.JOB_FAILED,
            NotificationPriority.HIGH,
            "Download failed",
            f"{name!r} could not be prepared: {reason}",
        )

    return None


def _actions(detail_type: str, job_id: str, view_url: str) -> list[dict[str, str]]:
    """A ready download gets a Download action that starts it (the UI mints the URL at
    that click, DEC-4); every download notification can open it in Activity."""
    view = {"id": "view-download", "label": "View in Activity", "kind": "navigate", "url": view_url}
    if detail_type != "DownloadReady":
        return [view]
    start = {
        "id": "download",
        "label": "Download",
        "kind": "navigate",
        "url": f"/?{UI_DOWNLOAD_PARAM}={quote(job_id, safe='')}",
    }
    return [start, view]


def _action_url(job_id: str) -> str:
    return f"/?{UI_ACTIVITY_PARAM}={quote(job_id, safe='')}"


def _coerce_int(value: Any) -> int:
    """``int()`` that tolerates a malformed producer field instead of crashing the record."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


#: Storage-tiering events this bridge also translates (same source, same owner rule).
STORAGE_EVENTS = frozenset(
    {
        "ArchiveRetrievalCompleted",
        "StorageTierChanged",
        "StorageTierRequestFailed",
        "StorageTierBulkCompleted",
    }
)


def _storage_template(
    detail_type: str, detail: dict[str, Any]
) -> tuple[NotificationType, NotificationPriority, str, str] | None:
    cls = detail.get("storage_class") or ""
    if detail_type == "ArchiveRetrievalCompleted":
        until = detail.get("restore_expiry")
        return (
            NotificationType.JOB_COMPLETED,
            NotificationPriority.NORMAL,
            "File retrieved",
            "The file you asked for is readable again" + (f" until {until}" if until else "") + ".",
        )
    if detail_type == "StorageTierChanged":
        tier = detail.get("storage_tier") or ""
        return (
            NotificationType.JOB_COMPLETED,
            NotificationPriority.LOW,
            "Storage tier changed",
            f"The file is now {tier} ({cls}).",
        )
    if detail_type == "StorageTierRequestFailed":
        kind = "retrieval" if detail.get("kind") == "retrieve" else "storage change"
        return (
            NotificationType.JOB_FAILED,
            NotificationPriority.HIGH,
            f"Storage {kind} failed",
            f"The {kind} could not be completed: {detail.get('error') or 'unknown error'}.",
        )
    if detail_type == "StorageTierBulkCompleted":
        moved = _coerce_int(detail.get("completed"))
        stalled = _coerce_int(detail.get("stalled"))
        refused = _coerce_int(detail.get("refused")) + _coerce_int(detail.get("failed"))
        return (
            NotificationType.JOB_COMPLETED,
            NotificationPriority.NORMAL,
            "Bulk storage change finished",
            f"{moved} moved, {stalled} stalled, {refused} refused or failed.",
        )
    return None


def _process_storage_record(*, source: SourceEvent, bus_name: str, detail: dict[str, Any]) -> int:
    detail_type = source.detail_type
    tenant_id = detail.get("tenant_id") or ""
    owner = detail.get("requested_by") or ""
    request_id = detail.get("request_id") or detail.get("bulk_id") or ""
    asset_id = detail.get("asset_id") or ""
    if not tenant_id or not owner or not request_id:
        logger.warning(
            "Storage event missing tenant, requester or request; skipping",
            extra={"detail_type": detail_type, "request_id": request_id},
        )
        return 0
    template = _storage_template(detail_type, detail)
    if template is None:
        return 0
    notification_type, priority, title, body = template
    url = (
        f"/assets/{quote(asset_id, safe='')}"
        if asset_id
        else f"/?{UI_ACTIVITY_PARAM}={quote(request_id, safe='')}"
    )
    published = publish_notification_request(
        bus_name=bus_name,
        source=source,
        tenant_id=tenant_id,
        recipient_user_id=owner,
        notification_type=notification_type,
        priority=priority,
        title=title,
        body=body,
        action_url=url,
        actions=[{"id": "view-asset", "label": "View", "kind": "navigate", "url": url}],
        group_key=f"storage:{request_id}",
        metadata={
            "kind": "storage",
            "event": detail_type,
            "request_id": request_id,
            "asset_id": asset_id,
            "representation_id": detail.get("representation_id") or "",
            "storage_class": detail.get("storage_class") or "",
            "error_code": detail.get("error") or "",
        },
        correlation_id=detail.get("correlation_id"),
        metrics=metrics,
    )
    if not published:
        metrics.add_metric(name="BridgePublishErrors", unit=MetricUnit.Count, value=1)
        raise BridgePublishError("NotificationRequested publish was not accepted")
    metrics.add_metric(name="StorageEventsBridged", unit=MetricUnit.Count, value=1)
    return 1


def _process_record(*, source: SourceEvent, bus_name: str) -> int:
    detail_type = source.detail_type
    detail = to_snake_case_dict(source.detail)
    if detail_type in STORAGE_EVENTS:
        return _process_storage_record(source=source, bus_name=bus_name, detail=detail)
    tenant_id = detail.get("tenant_id") or ""
    job_id = detail.get("job_id") or ""
    owner = detail.get("owner_user_id") or ""
    if not tenant_id or not job_id or not owner:
        logger.warning(
            "Download event missing tenant, job or owner; skipping",
            extra={"detail_type": detail_type, "job_id": job_id},
        )
        return 0

    template = _build_template(detail_type, detail)
    if template is None:
        logger.warning("Unhandled download event detail-type", extra={"detail_type": detail_type})
        return 0
    notification_type, priority, title, body = template
    url = _action_url(job_id)
    published = publish_notification_request(
        bus_name=bus_name,
        source=source,
        tenant_id=tenant_id,
        recipient_user_id=owner,
        notification_type=notification_type,
        priority=priority,
        title=title,
        body=body,
        action_url=url,
        actions=_actions(detail_type, job_id, url),
        group_key=f"download:{job_id}",
        metadata={
            "kind": "download",
            "event": detail_type,
            "job_id": job_id,
            "file_count": _coerce_int(detail.get("file_count")),
            "total_bytes": _coerce_int(detail.get("total_bytes")),
            "expires_at": detail.get("expires_at") or "",
            "error_code": detail.get("error_code") or "",
        },
        correlation_id=detail.get("correlation_id"),
        metrics=metrics,
    )
    if not published:
        metrics.add_metric(name="BridgePublishErrors", unit=MetricUnit.Count, value=1)
        raise BridgePublishError("NotificationRequested publish was not accepted")
    metrics.add_metric(name="DownloadEventsBridged", unit=MetricUnit.Count, value=1)
    return 1


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Bridge download lifecycle events to owner ``NotificationRequested`` events.

    Accepts direct EventBridge invocations and SQS-batched envelopes.
    """
    bus_name = require_bus_name(os.environ.get("EVENT_BUS_NAME", ""))
    return run_batch(event, bus_name=bus_name, process=_process_record, metrics=metrics)
