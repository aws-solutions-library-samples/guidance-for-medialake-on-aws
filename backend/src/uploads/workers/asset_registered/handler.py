"""Asset-registered correlation worker (SQS ← EventBridge AssetCreated).

Closes the async intake loop: when an uploaded object becomes an Asset — via
either registrant (the registration core for managed uploads, the connector
worker for connector-targeted ones) — the ``AssetCreated`` event carries the
``upload_session_id`` (from the ``medialake-upload-session`` object tag). This
worker maps it back to the upload session:

  1. stamps ``assetId`` + registration status ``registered`` on the session row
     (the upload tray's polling surface — GET /uploads/{uploadId});
  2. emits ``UploadRegistered`` so Notifications can push "your upload is ready"
     with a link to the asset;
  3. records any pending session metadata intent (portal payload / collection
     adds) on the session as ``pendingActions`` — the collections add-asset
     surface is not implemented yet, so intent is preserved, not silently
     dropped, and can be applied when that surface lands.

Events without an ``upload_session_id`` (connector sync ingest, pipeline
produce, imports) are skipped — this worker only ever touches sessions it can
prove originated an asset.
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.typing import LambdaContext
from events import UploadRegistered

from shared_utilities import background_middleware
from shared_utilities.events import publish_event
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()
processor = BatchProcessor(event_type=EventType.SQS)

_TABLE_NAME = os.environ.get("ASSET_UPLOADS_TABLE", "")
if not _TABLE_NAME:
    # Fail fast with a nameable configuration error instead of letting
    # Table("") surface as an opaque runtime failure mid-correlation.
    raise RuntimeError("ASSET_UPLOADS_TABLE is not configured for the asset-registered worker")
_dynamodb = boto3.resource("dynamodb")


# Single source for the session key shape (utils.dynamodb) — a drifted local
# copy here would silently break correlation.
from utils.dynamodb import session_key as _session_key  # noqa: E402


@tracer.capture_method
def _correlate(detail: dict[str, Any]) -> None:
    """Map one AssetCreated event back to its upload session (idempotent)."""
    upload_id = (detail.get("upload_session_id") or "").strip()
    if not upload_id:
        return  # not an upload-originated asset — nothing to correlate

    tenant_id = detail.get("tenant_id", "")
    asset_id = detail.get("asset_id", "")
    if not tenant_id or not asset_id:
        logger.warning(
            "AssetCreated with upload_session_id but missing tenant/asset — skipping",
            extra={"upload_id": upload_id},
        )
        return

    table = _dynamodb.Table(_TABLE_NAME)
    session = table.get_item(Key=_session_key(tenant_id, upload_id)).get("Item")
    if not session:
        # Session already TTL'd out (or a foreign tag). Idempotent no-op: the
        # asset exists regardless; only the notification/tray linkage is lost.
        logger.info(
            "No session row for correlated asset (expired or foreign tag)",
            extra={"upload_id": upload_id, "asset_id": asset_id},
        )
        return

    update_expr = "SET assetId = :aid, registrationStatus = :st, updatedAt = :now"
    expr_values: dict[str, Any] = {
        ":aid": asset_id,
        ":st": "registered",
        ":now": utc_iso(),
    }
    # Preserve (not apply) any pending metadata intent: the collections
    # add-asset surface is not implemented, so record what SHOULD happen with
    # enough context to apply it later.
    metadata = session.get("metadata") or {}
    collections = metadata.get("collections") or (
        [metadata["collectionId"]] if metadata.get("collectionId") else []
    )
    if collections:
        update_expr += ", pendingActions = :pa"
        expr_values[":pa"] = [
            {"action": "collection-add", "collectionId": cid, "assetId": asset_id}
            for cid in collections
        ]

    try:
        table.update_item(
            Key=_session_key(tenant_id, upload_id),
            UpdateExpression=update_expr,
            # Idempotency: SQS is at-least-once and EventBridge can redeliver,
            # so only the FIRST correlation emits UploadRegistered. The gate is
            # the notification marker, not registrationStatus: a 'pending'
            # session (the inline handoff failed) stays correlatable, and if
            # the update succeeded but publish_event failed (it swallows
            # errors), a redelivery retries the emission.
            ConditionExpression="attribute_not_exists(notifiedAt)",
            ExpressionAttributeValues=expr_values,
        )
    except _dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
        logger.info(
            "Session already correlated — duplicate delivery acknowledged",
            extra={"upload_id": upload_id, "asset_id": asset_id},
        )
        return

    published = publish_event(
        UploadRegistered(
            upload_id=upload_id,
            tenant_id=tenant_id,
            user_id=session.get("userId", ""),
            asset_id=asset_id,
            file_name=session.get("fileName", ""),
            context=session.get("context", ""),
        )
    )
    if published:
        # Mark notified so a redelivery does not re-emit; left unset on failure
        # so the next delivery retries it.
        table.update_item(
            Key=_session_key(tenant_id, upload_id),
            UpdateExpression="SET notifiedAt = :now",
            ExpressionAttributeValues={":now": utc_iso()},
        )
    metrics.add_metric(name="UploadsCorrelated", unit=MetricUnit.Count, value=1)
    logger.info(
        "Upload session correlated to asset",
        extra={"upload_id": upload_id, "asset_id": asset_id},
    )


def _record_handler(record) -> None:
    """One SQS record = one EventBridge-wrapped AssetCreated event."""
    body = json.loads(record.body)
    # EventBridge → SQS wraps the domain event under 'detail'.
    detail = body.get("detail", body)
    _correlate(detail)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """SQS batch entrypoint with partial-batch failure reporting."""
    return process_partial_response(
        event=event,
        record_handler=_record_handler,
        processor=processor,
        context=context,
    )
