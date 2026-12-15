"""Job: the platform command that copies an old object version back as the newest."""

from typing import Any

import event_publisher
import worker_runtime
from asset_client import _storage_location
from aws_lambda_powertools.metrics import MetricUnit
from worker_runtime import logger, metrics


def _restore_version(command: dict[str, Any]) -> dict[str, Any]:
    """Copy an older object version back as the newest.

    ``{"_command": "restore_version", "bucket", "key", "objectVersionId", "assetId",
    "representationId", "versionId"}`` from the connectors service. ``CopyObject`` from
    that version writes a new object version and deletes nothing; the storage
    event it produces registers the copy as the next catalog version, and the
    registration stamps ``restoredFrom`` from the matching hash. Needs this role's
    ``s3:PutObject`` (a ``read_write`` connector); a refusal is terminal and reported.
    """
    bucket = str(command.get("bucket") or "")
    key = str(command.get("key") or "")
    object_version_id = str(command.get("objectVersionId") or "")
    if not bucket or not key or not object_version_id:
        logger.warning("restore_version command is incomplete", extra={"command": command})
        return {"action": "restore_version", "status": "skipped", "reason": "incomplete"}
    try:
        resp = worker_runtime._get_s3_client().copy_object(
            Bucket=bucket,
            Key=key,
            CopySource={"Bucket": bucket, "Key": key, "VersionId": object_version_id},
            MetadataDirective="COPY",
            TaggingDirective="COPY",
        )
    except Exception as e:  # noqa: BLE001 — reported, never retried into a loop
        code = str(getattr(e, "response", {}).get("Error", {}).get("Code", "")) or type(e).__name__
        metrics.add_metric(name="VersionRestoreFailed", unit=MetricUnit.Count, value=1)
        logger.error(
            "Could not copy the object version back",
            extra={"key": key, "object_version_id": object_version_id, "error": str(e)},
        )
        event_publisher._publish_connector_event(
            "AssetVersionRestoreFailed",
            {
                "storageLocation": _storage_location(bucket, key, version_id=object_version_id),
                "assetId": command.get("assetId"),
                "representationId": command.get("representationId"),
                "versionId": command.get("versionId"),
                "error": code,
            },
        )
        return {"action": "restore_version", "status": "failed", "error": code}
    new_version = resp.get("VersionId")
    metrics.add_metric(name="VersionsRestored", unit=MetricUnit.Count, value=1)
    logger.info(
        "Copied an object version back as the newest",
        extra={"key": key, "from": object_version_id, "to": new_version},
    )
    return {
        "action": "restore_version",
        "status": "processed",
        "storageLocation": _storage_location(bucket, key, version_id=new_version),
        "restoredObjectVersionId": object_version_id,
        "newObjectVersionId": new_version,
        "assetId": command.get("assetId"),
        "versionId": command.get("versionId"),
    }
