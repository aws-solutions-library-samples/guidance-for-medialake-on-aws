"""Job: an object, one of its versions, or a delete marker was removed."""

from typing import Any

import asset_client
import event_publisher
import s3_access
import worker_runtime
from asset_client import (
    AssetServiceIngestError,
    _storage_location,
)
from aws_lambda_powertools.metrics import MetricUnit
from s3_access import _current_version
from s3_event_models import S3EventRecord
from worker_runtime import TENANT_ID, metrics, tracer


def _handle_version_removed(record: S3EventRecord) -> dict[str, Any] | None:
    """One registered S3 object version was permanently removed; the object remains.

    A versioned ``DeleteObject`` with a version id, or S3 Lifecycle expiring a
    noncurrent version, arrives as "Object Deleted / Permanently Deleted" with the
    removed ``version-id``. 3.5.0 reconciled it as "visible again" and published
    ``AssetFileRestored`` once per expired version.

    Taken only when the removed version is one the catalog registered (by-location's
    ``knownObjectVersionIds``); a removed delete marker is not, and keeps the reappear path
    below. When the removed version was the one being served and the object is still
    visible, the current version is sent so the catalog follows S3 to it. When nothing
    is visible any more, the whole object is gone: ``None`` hands over to deletion.
    Returns ``None`` when this is not a registered-version removal.
    """
    obj = record.object
    if (
        record.deletionType != "Permanently Deleted"
        or not obj.versionId
        or not worker_runtime.ASSET_SERVICE_URL
    ):
        return None
    status, hit = asset_client._lookup_asset_by_location(record.bucket.name, obj.key)
    if status != 200 or not hit.get("assetId") or not hit.get("locationId"):
        return None
    known = {v for v in (hit.get("knownObjectVersionIds") or []) if v}
    if hit.get("objectVersionId"):
        known.add(hit["objectVersionId"])
    if obj.versionId not in known:
        return None
    visible, current_vid = _current_version(record.bucket.name, obj.key)
    if visible is False and obj.versionId == hit.get("objectVersionId"):
        return None  # the served version went and nothing replaced it: a deletion
    if visible is None:
        raise AssetServiceIngestError("Could not read the object's current version; retrying")

    body: dict[str, Any] = {"change": "version-removed", "objectVersionId": obj.versionId}
    if obj.sequencer:
        body["sequencer"] = obj.sequencer
    asset_client._asset_service_request(
        "PATCH", f"/assets/{hit['assetId']}/locations/{hit['locationId']}", body
    )
    metrics.add_metric(name="ObjectVersionsRemoved", unit=MetricUnit.Count, value=1)
    location = _storage_location(record.bucket.name, obj.key, version_id=obj.versionId)
    event_publisher._publish_connector_event(
        "AssetVersionRemoved",
        {
            "storageLocation": location,
            "removedVersionId": obj.versionId,
            "currentVersionId": current_vid,
            "reason": record.reason or "",
        },
    )
    return {
        "action": "version_removed",
        "storageLocation": location,
        "removedVersionId": obj.versionId,
        "currentVersionId": current_vid,
        "connector": {"id": worker_runtime.CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_object_deleted(record: S3EventRecord) -> dict[str, Any]:
    """Handle permanent object deletion, ordering-safe against delete-marker events.

    An "Object Deleted / Permanently Deleted" event also fires when a DELETE MARKER is
    removed (the marker version is what got permanently deleted) — after which the
    object is VISIBLE again. Event ordering is not trusted: reconcile against the
    object's CURRENT S3 state. Visible → send the REAPPEARED signal (storage-status
    available → the Asset Service un-tombstones a delete-marker tombstone);
    not visible → genuine deletion → mark-deleted.
    """
    metrics.add_metric(name="ObjectsDeleted", unit=MetricUnit.Count, value=1)

    removed = _handle_version_removed(record)
    if removed is not None:
        return removed

    visible = s3_access._object_is_visible(record.bucket.name, record.object.key)
    if visible:
        asset_client._patch_location(
            record.bucket.name,
            record.object.key,
            "storage-status",
            {"status": "available"},
            sequencer=record.object.sequencer,
        )
        event_publisher._publish_connector_event(
            "AssetFileRestored",
            {
                "storageLocation": _storage_location(record.bucket.name, record.object.key),
                "restoreSource": "delete_marker_removed",
            },
        )
        return {
            "action": "reappeared",
            "storageLocation": _storage_location(record.bucket.name, record.object.key),
            "connector": {"id": worker_runtime.CONNECTOR_ID, "tenantId": TENANT_ID},
            "eventTime": record.eventTime,
            "status": "processed",
        }

    asset_client._patch_location(
        record.bucket.name,
        record.object.key,
        "mark-deleted",
        sequencer=record.object.sequencer,
    )
    event_publisher._publish_connector_event(
        "AssetDeleted",
        {
            "storageLocation": _storage_location(record.bucket.name, record.object.key),
            "deletionSource": "user",
        },
    )

    return {
        "action": "delete",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "deletionSource": "user",
        "connector": {"id": worker_runtime.CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_delete_marker(record: S3EventRecord) -> dict[str, Any]:
    """Handle delete marker creation on versioned buckets."""
    metrics.add_metric(name="DeleteMarkers", unit=MetricUnit.Count, value=1)

    asset_client._patch_location(
        record.bucket.name,
        record.object.key,
        "storage-status",
        {
            "status": "delete_marker",
            "canRestore": True,
            "objectVersionId": record.object.versionId,
        },
        sequencer=record.object.sequencer,
    )
    event_publisher._publish_connector_event(
        "AssetFileDeleteMarkerCreated",
        {"storageLocation": _storage_location(record.bucket.name, record.object.key)},
    )

    return {
        "action": "delete_marker",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "deleteMarkerVersionId": record.object.versionId,
        "deletionSource": "user",
        "canRestore": True,
        "connector": {"id": worker_runtime.CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }
