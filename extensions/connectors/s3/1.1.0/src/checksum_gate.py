"""The CRC64NVME checksum step: native checksum acquisition and the hold-for-compute path."""

import json
import os
from typing import Any

import worker_runtime
from asset_client import AssetServiceIngestError
from aws_lambda_powertools.metrics import MetricUnit
from s3_access import _version_kwargs
from worker_runtime import (
    TENANT_ID,
    _current_message,
    _current_replay_checksum,
    logger,
    metrics,
    tracer,
)

# Set (same-account only) by the provisioner; empty → the async compute path is disabled.
CHECKSUM_COMPUTE_QUEUE_URL = os.environ.get("CHECKSUM_COMPUTE_QUEUE_URL", "")


def _checksum_compute_message(
    bucket: str, key: str, storage_location: dict, version_id: str | None
) -> dict[str, Any]:
    return {
        "bucket": bucket,
        "key": key,
        # The worker hashes THIS version, not whatever is current when it
        # runs.
        "versionId": version_id,
        "storageLocation": storage_location,
        "connectorId": worker_runtime.CONNECTOR_ID,
        "tenantId": TENANT_ID,
        "region": os.environ.get("AWS_REGION", "us-east-1"),
    }


def _enqueue_checksum_compute(
    bucket: str,
    key: str,
    storage_location: dict,
    version_id: str | None = None,
    history_of: str | None = None,
) -> None:
    """Best-effort, non-blocking: enqueue an async CRC64NVME compute when the native digest
    is absent. Failures never block registration — the object stays hashless.
    ``history_of`` names the asset whose non-current version row the hash attaches to.
    """
    if not CHECKSUM_COMPUTE_QUEUE_URL:
        return
    message = _checksum_compute_message(bucket, key, storage_location, version_id)
    if history_of:
        message["historyOf"] = history_of
    try:
        worker_runtime._get_sqs_client().send_message(
            QueueUrl=CHECKSUM_COMPUTE_QUEUE_URL, MessageBody=json.dumps(message)
        )
    except Exception as e:  # noqa: BLE001 — best-effort; never block ingestion
        logger.warning(
            "Failed to enqueue async checksum compute",
            extra={"error": str(e), "key": key},
        )


def _can_hold_for_checksum() -> bool:
    """Whether a hashless version may wait for its checksum.

    When it may not, the registration says ``checksumUnavailable`` and the Asset
    Service decides without the hash rather than answering ``hash_pending``.

    Needs the compute queue, the message being handled and its queue to come back to,
    and no earlier attempt: an event that has been back once is never held again.
    """
    return bool(
        CHECKSUM_COMPUTE_QUEUE_URL
        and _current_message.get() is not None
        and _current_replay_checksum.get() is None
    )


def _hold_for_checksum(
    bucket: str, key: str, storage_location: dict, version_id: str | None, registered: dict
) -> None:
    """Queue the checksum of a held version, with the event to return once it is known.

    Not best-effort: the Asset Service wrote nothing for a ``hash_pending`` version, so
    a lost request would lose the version. A failure raises and the event redrives.
    """
    message = _current_message.get()
    if message is None:
        raise AssetServiceIngestError("hash_pending without a message to return")
    body, queue_url = message
    request = _checksum_compute_message(bucket, key, storage_location, version_id)
    request["replay"] = {
        "queueUrl": queue_url,
        "body": body,
        "priorObjectVersionId": registered.get("priorObjectVersionId"),
        "priorHashed": bool(registered.get("priorHashed", True)),
    }
    try:
        worker_runtime._get_sqs_client().send_message(
            QueueUrl=CHECKSUM_COMPUTE_QUEUE_URL, MessageBody=json.dumps(request)
        )
    except Exception as e:
        raise AssetServiceIngestError(f"Could not queue the checksum of a held version: {e}") from e
    metrics.add_metric(name="VersionsHeldForChecksum", unit=MetricUnit.Count, value=1)
    logger.info(
        "Version held until its checksum is computed",
        extra={"key": key, "version_id": version_id},
    )


@tracer.capture_method
def _acquire_checksum(
    bucket: str, key: str, version_id: str | None = None
) -> dict[str, str | None]:
    """Acquire the S3-native CRC64NVME checksum — the only dedup algorithm for S3.

    No SHA256/CRC32C/SHA1/MD5/ETag waterfall: when ``ChecksumCRC64NVME`` is absent the
    value is left ``None`` and dedup is deferred to the async generate-on-absent path
    (the Asset Service stores no hash until a CRC64NVME is supplied). The ETag is still
    captured and returned separately for change-detection / diagnostics — it is NOT used
    as a checksum value.

    Returns dict with 'algorithm', 'value', and 'eTag' keys.
    """
    s3 = worker_runtime._get_s3_client()
    result: dict[str, Any] = {"algorithm": None, "value": None, "eTag": None, "native": []}
    logger.debug("Acquiring checksum", extra={"bucket": bucket, "key": key})

    try:
        # GetObjectAttributes is the correct call for the native checksum —
        # it returns the full Checksum block (incl. ChecksumCRC64NVME) directly, whereas
        # HeadObject only surfaces the part checksum for multipart objects.
        attrs = s3.get_object_attributes(
            Bucket=bucket,
            Key=key,
            ObjectAttributes=["Checksum", "ETag"],
            **_version_kwargs(version_id),
        )
    except Exception as e:
        logger.warning(
            "GetObjectAttributes failed for checksum",
            extra={"error": str(e), "key": key},
        )
        return result

    # ETag is retained for diagnostics / change-detection, never as a dedup checksum.
    result["eTag"] = (attrs.get("ETag") or "").strip('"')

    # CRC64NVME is the single S3 dedup algorithm — no fallback waterfall. When absent the
    # value stays None and dedup is deferred to the async generate-on-absent path;
    # registration is NOT blocked on it.
    checksums = attrs.get("Checksum") or {}
    value = checksums.get("ChecksumCRC64NVME")
    if value:
        result["algorithm"] = "CRC64NVME"
        result["value"] = value
    # Every other checksum S3 holds (CRC32 from boto3's default, SHA-256, ...). Never a
    # dedup identity, but with no CRC64NVME the Asset Service compares one of these with
    # the same algorithm and type stored for the replaced version, and can tell a
    # re-upload of the same bytes without reading them (hashless versions).
    result["native"] = _native_checksums(checksums)

    return result


def _native_checksums(checksums: dict) -> list[dict[str, str]]:
    """The non-CRC64NVME entries of a GetObjectAttributes ``Checksum`` block.

    Read generically (every ``Checksum<ALGORITHM>`` key), so algorithms newer than the
    bundled botocore still come through. A composite value carries a ``-<parts>``
    suffix, which is left on: it is part of what makes two values comparable.
    """
    kind = str(checksums.get("ChecksumType") or "FULL_OBJECT").upper()
    found = []
    for name, value in sorted(checksums.items()):
        if not name.startswith("Checksum") or name in ("ChecksumType", "ChecksumCRC64NVME"):
            continue
        if not isinstance(value, str) or not value:
            continue
        found.append({"algorithm": name[len("Checksum") :].upper(), "type": kind, "value": value})
    return found
