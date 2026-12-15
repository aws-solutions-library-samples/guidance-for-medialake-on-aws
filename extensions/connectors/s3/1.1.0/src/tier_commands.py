"""Job: storage-tiering commands from the Asset Service (restore, set tier, copy class)."""

import contextlib
from typing import Any

import asset_client
import event_publisher
import worker_runtime
from asset_client import _storage_location
from aws_lambda_powertools.metrics import MetricUnit
from s3_access import _current_storage_class, _fetch_object_tags, _version_kwargs
from worker_runtime import logger, metrics

#: The object tag a colder placement writes; the connector's lifecycle rules filter on it.
TIER_TAG_KEY = "medialake-tier"


#: ``CopyObject`` in one call is capped at 5 GB; larger objects copy by multipart ranges.
COPY_SINGLE_CALL_LIMIT = 5 * 1024 * 1024 * 1024


COPY_PART_SIZE = 1024 * 1024 * 1024


def _error_code(e: Exception) -> str:
    return str(getattr(e, "response", {}).get("Error", {}).get("Code", "")) or type(e).__name__


def _tiering_failed(
    command: dict[str, Any], action: str, code: str, message: str
) -> dict[str, Any]:
    """Report a tiering command failure to the asset service (``StorageTierRequestFailed``)."""
    metrics.add_metric(name="StorageTierRequestFailed", unit=MetricUnit.Count, value=1)
    logger.error(
        "Storage tiering command failed",
        extra={"action": action, "key": command.get("key"), "error": code, "detail": message},
    )
    event_publisher._publish_connector_event(
        "StorageTierRequestFailed",
        {
            "storageLocation": _storage_location(
                str(command.get("bucket") or ""),
                str(command.get("key") or ""),
                version_id=command.get("objectVersionId"),
            ),
            "assetId": command.get("assetId"),
            "representationId": command.get("representationId"),
            "requestId": command.get("requestId"),
            "kind": "retrieve" if action == "restore_archived" else "tier",
            "error": code,
            "message": message,
        },
    )
    return {
        "action": action,
        "status": "failed",
        "error": code,
        "requestId": command.get("requestId"),
    }


def _restore_archived(command: dict[str, Any]) -> dict[str, Any]:
    """``RestoreObject`` so offline bytes become readable (a **retrieval**).

    ``{"_command": "restore_archived", "bucket", "key", "objectVersionId"?, "retrievalTier",
    "days"?, "assetId", "representationId", "requestId"}``. ``days`` is absent for an
    Intelligent-Tiering archive tier (S3 returns the object to Frequent Access for good).

    * ``RestoreAlreadyInProgress`` is success: the bytes are coming.
    * ``InvalidObjectState`` with an "active tier" message means nothing to restore
      (the object is readable): reported as completed, and the catalog is told so.
    * ``GlacierExpeditedRetrievalNotAvailable`` retries once as ``Standard`` and says so.
    The ``ObjectRestore:Completed`` event, or the asset service's sweep, completes the
    request; this command only starts it.
    """
    bucket = str(command.get("bucket") or "")
    key = str(command.get("key") or "")
    if not bucket or not key:
        logger.warning("restore_archived command is incomplete", extra={"command": command})
        return {"action": "restore_archived", "status": "skipped", "reason": "incomplete"}
    tier = str(command.get("retrievalTier") or "Standard")
    days = command.get("days")
    version_id = command.get("objectVersionId") or None

    def _request(speed: str) -> dict[str, Any]:
        restore_request: dict[str, Any] = {"GlacierJobParameters": {"Tier": speed}}
        if days is not None:
            restore_request["Days"] = int(days)
        return worker_runtime._get_s3_client().restore_object(
            Bucket=bucket, Key=key, RestoreRequest=restore_request, **_version_kwargs(version_id)
        )

    downgraded = False
    try:
        try:
            _request(tier)
        except Exception as first:  # noqa: BLE001 — classified below
            if (
                _error_code(first) == "GlacierExpeditedRetrievalNotAvailable"
                and tier == "Expedited"
            ):
                tier, downgraded = "Standard", True
                metrics.add_metric(
                    name="RetrievalExpeditedDowngraded", unit=MetricUnit.Count, value=1
                )
                _request(tier)
            else:
                raise
    except Exception as e:  # noqa: BLE001 — reported, never retried into a loop
        code = _error_code(e)
        if code == "RestoreAlreadyInProgress":
            metrics.add_metric(name="RetrievalsAlreadyInProgress", unit=MetricUnit.Count, value=1)
            return {"action": "restore_archived", "status": "processed", "alreadyInProgress": True}
        message = str(getattr(e, "response", {}).get("Error", {}).get("Message", "")) or str(e)
        if code == "InvalidObjectState":
            # The object is not in an archive tier (or a restore already made it readable):
            # there is nothing to retrieve and the bytes answer a plain GET.
            asset_client._patch_location(bucket, key, "storage-status", {"status": "available"})
            return {"action": "restore_archived", "status": "processed", "alreadyReadable": True}
        return _tiering_failed(command, "restore_archived", code, message)
    metrics.add_metric(name="RetrievalsRequested", unit=MetricUnit.Count, value=1)
    asset_client._patch_location(bucket, key, "storage-status", {"status": "restore_initiated"})
    if downgraded:
        event_publisher._publish_connector_event(
            "StorageTierRetrievalDowngraded",
            {
                "storageLocation": _storage_location(bucket, key, version_id=version_id),
                "assetId": command.get("assetId"),
                "representationId": command.get("representationId"),
                "requestId": command.get("requestId"),
                "retrievalTier": tier,
            },
        )
    return {
        "action": "restore_archived",
        "status": "processed",
        "retrievalTier": tier,
        "retrievalTierDowngraded": downgraded,
        "requestId": command.get("requestId"),
    }


def _set_tier(command: dict[str, Any]) -> dict[str, Any]:
    """Tag the object ``medialake-tier=<class>`` so the lifecycle rule moves it.

    Existing tags are kept (``PutObjectTagging`` replaces the whole set, so the current
    set is read first and merged). The ``LifecycleTransition`` event the rule produces
    later is what completes the request.
    """
    bucket = str(command.get("bucket") or "")
    key = str(command.get("key") or "")
    target = str(command.get("storageClass") or "").upper()
    if not bucket or not key or not target:
        logger.warning("set_tier command is incomplete", extra={"command": command})
        return {"action": "set_tier", "status": "skipped", "reason": "incomplete"}
    version_id = command.get("objectVersionId") or None
    try:
        tags = _fetch_object_tags(bucket, key, version_id)
        tags[TIER_TAG_KEY] = target
        worker_runtime._get_s3_client().put_object_tagging(
            Bucket=bucket,
            Key=key,
            Tagging={"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]},
            **_version_kwargs(version_id),
        )
    except Exception as e:  # noqa: BLE001 — reported, never retried into a loop
        message = str(getattr(e, "response", {}).get("Error", {}).get("Message", "")) or str(e)
        return _tiering_failed(command, "set_tier", _error_code(e), message)
    metrics.add_metric(name="TierTagsWritten", unit=MetricUnit.Count, value=1)
    asset_client._patch_location(
        bucket,
        key,
        "storage-class",
        {"storageClass": _current_storage_class(bucket, key, version_id), "tierTag": target},
    )
    return {
        "action": "set_tier",
        "status": "processed",
        "storageClass": target,
        "requestId": command.get("requestId"),
    }


def _copy_class(command: dict[str, Any]) -> dict[str, Any]:
    """Copy the object onto itself with a warmer class.

    If the object is offline and not readable, a ``Standard`` one-day restore is issued
    first and the command ends; the asset service re-sends it when the restore completes.
    Otherwise the object is copied in place with ``StorageClass=<target>``,
    ``MetadataDirective=COPY`` and the ``medialake-tier`` tag removed (so no rule moves it
    back); objects over 5 GB go through multipart ``UploadPartCopy`` ranges. The copy is a
    new object version with the same bytes; its ``ObjectCreated`` registers as the same
    bytes seen again and reconciles the class.
    """
    bucket = str(command.get("bucket") or "")
    key = str(command.get("key") or "")
    target = str(command.get("storageClass") or "").upper()
    if not bucket or not key or not target:
        logger.warning("copy_class command is incomplete", extra={"command": command})
        return {"action": "copy_class", "status": "skipped", "reason": "incomplete"}
    version_id = command.get("objectVersionId") or None
    s3 = worker_runtime._get_s3_client()
    try:
        head = s3.head_object(Bucket=bucket, Key=key, **_version_kwargs(version_id))
    except Exception as e:  # noqa: BLE001 — reported
        message = str(getattr(e, "response", {}).get("Error", {}).get("Message", "")) or str(e)
        return _tiering_failed(command, "copy_class", _error_code(e), message)
    cls = str(head.get("StorageClass") or "STANDARD").upper()
    restore = str(head.get("Restore") or "")
    archive_status = str(head.get("ArchiveStatus") or "").upper()
    offline = cls in ("GLACIER", "DEEP_ARCHIVE") or (
        cls == "INTELLIGENT_TIERING" and archive_status in ("ARCHIVE_ACCESS", "DEEP_ARCHIVE_ACCESS")
    )
    if offline and 'ongoing-request="false"' not in restore:
        if 'ongoing-request="true"' in restore:
            return {"action": "copy_class", "status": "processed", "restoring": True}
        restore_request: dict[str, Any] = {"GlacierJobParameters": {"Tier": "Standard"}}
        if cls != "INTELLIGENT_TIERING":
            restore_request["Days"] = 1
        try:
            s3.restore_object(
                Bucket=bucket,
                Key=key,
                RestoreRequest=restore_request,
                **_version_kwargs(version_id),
            )
        except Exception as e:  # noqa: BLE001 — reported
            if _error_code(e) != "RestoreAlreadyInProgress":
                message = str(
                    getattr(e, "response", {}).get("Error", {}).get("Message", "")
                ) or str(e)
                return _tiering_failed(command, "copy_class", _error_code(e), message)
        metrics.add_metric(name="WarmerRestoresStarted", unit=MetricUnit.Count, value=1)
        asset_client._patch_location(bucket, key, "storage-status", {"status": "restore_initiated"})
        return {"action": "copy_class", "status": "processed", "restoring": True}

    tags = {
        k: v for k, v in _fetch_object_tags(bucket, key, version_id).items() if k != TIER_TAG_KEY
    }
    tagging = "&".join(f"{k}={v}" for k, v in tags.items())
    size = int(head.get("ContentLength") or 0)
    source = {"Bucket": bucket, "Key": key, **({"VersionId": version_id} if version_id else {})}
    try:
        if size <= COPY_SINGLE_CALL_LIMIT:
            resp = s3.copy_object(
                Bucket=bucket,
                Key=key,
                CopySource=source,
                StorageClass=target,
                MetadataDirective="COPY",
                TaggingDirective="REPLACE",
                Tagging=tagging,
            )
            new_version = resp.get("VersionId")
        else:
            new_version = _multipart_copy(s3, bucket, key, source, head, size, target, tagging)
    except Exception as e:  # noqa: BLE001 — reported
        message = str(getattr(e, "response", {}).get("Error", {}).get("Message", "")) or str(e)
        return _tiering_failed(command, "copy_class", _error_code(e), message)
    metrics.add_metric(name="ClassCopies", unit=MetricUnit.Count, value=1)
    logger.info(
        "Copied the object in place with a new storage class",
        extra={"key": key, "storage_class": target, "to": new_version},
    )
    return {
        "action": "copy_class",
        "status": "processed",
        "storageClass": target,
        "newObjectVersionId": new_version,
        "requestId": command.get("requestId"),
    }


def _multipart_copy(s3, bucket, key, source, head, size, target, tagging) -> str | None:  # noqa: PLR0913
    """Copy an object over 5 GB onto itself by ``UploadPartCopy`` ranges."""
    kwargs: dict[str, Any] = {
        "Bucket": bucket,
        "Key": key,
        "StorageClass": target,
        "Tagging": tagging,
        "Metadata": dict(head.get("Metadata") or {}),
    }
    if head.get("ContentType"):
        kwargs["ContentType"] = head["ContentType"]
    upload = s3.create_multipart_upload(**kwargs)
    upload_id = upload["UploadId"]
    parts = []
    try:
        for number, start in enumerate(range(0, size, COPY_PART_SIZE), start=1):
            end = min(start + COPY_PART_SIZE, size) - 1
            part = s3.upload_part_copy(
                Bucket=bucket,
                Key=key,
                CopySource=source,
                CopySourceRange=f"bytes={start}-{end}",
                PartNumber=number,
                UploadId=upload_id,
            )
            parts.append({"ETag": part["CopyPartResult"]["ETag"], "PartNumber": number})
        done = s3.complete_multipart_upload(
            Bucket=bucket, Key=key, UploadId=upload_id, MultipartUpload={"Parts": parts}
        )
    except Exception:
        with contextlib.suppress(Exception):
            s3.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
        raise
    return done.get("VersionId")


_TIER_COMMANDS: dict[str, Any] = {
    "restore_archived": _restore_archived,
    "set_tier": _set_tier,
    "copy_class": _copy_class,
}
