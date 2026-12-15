"""Job: first-part intake for multipart uploads (S3 GetPart) and aborted uploads."""

from datetime import UTC, datetime
from typing import Any

import asset_client
import classifier
import event_publisher
import prefix_filter as key_filter
import s3_access
import worker_runtime
from asset_client import _storage_location
from aws_lambda_powertools.metrics import MetricUnit
from event_publisher import _build_trigger_envelope
from object_ingest import _ingest_to_asset_service
from s3_access import _client_error_code
from s3_event_models import S3EventRecord
from worker_runtime import DEPLOYED_VERSION, TENANT_ID, logger, metrics, tracer

#: Bytes of an in-progress upload's first part read for classification.
#: The same 10 MB the object path downloads whole for ffprobe accuracy, so a part
#: of up to 10 MB is classified from all of its bytes.
PART_PROBE_BYTES = 10 * 1024 * 1024


#: GetPart answers that mean "this upload has nothing for us to register", each with
#: the reason recorded on the result. None is retryable: redelivering cannot change it.
#: - NoSuchUpload: aborted, or completed and then overwritten/deleted (unversioned).
#: - NoSuchPart: part 1 is not there (excluded from completion, or never uploaded).
#: - MethodNotAllowed: GetPart is not available for this upload — the upload
#:   predates GetPart's launch, or the request reached an endpoint without it.
_GETPART_SKIP_CODES = {
    "NoSuchUpload": "upload_gone",
    "NoSuchPart": "part_missing",
    "MethodNotAllowed": "getpart_not_allowed",
    "405": "getpart_not_allowed",
}


_MP4_TOP_LEVEL_BOXES = frozenset(
    {
        b"ftyp",
        b"moov",
        b"mdat",
        b"free",
        b"skip",
        b"wide",
        b"uuid",
        b"pdin",
        b"meta",
        b"styp",
        b"sidx",
        b"moof",
    }
)


def decodable_from_start(head: bytes) -> bool:
    """Whether a media file can be decoded from its first bytes, before the rest arrives.

    - MP4/MOV: the ``moov`` index must come before the media (``mdat``); a fragmented
      MP4 (``moof`` fragments) also qualifies. An index at the end cannot be read until
      the last part lands, so such a file is NOT decodable from the start.
    - MPEG-TS (sync byte every 188 bytes) and Matroska/WebM (EBML header): yes; both
      formats are built to be read front to back.
    - Anything else (MXF keeps its index in the footer as often as not): no.
    """
    if len(head) >= 4 and head[:4] == b"\x1a\x45\xdf\xa3":
        return True
    if len(head) >= 377 and head[0] == 0x47 and head[188] == 0x47 and head[376] == 0x47:
        return True
    offset = 0
    seen_moov = False
    while offset + 8 <= len(head):
        size = int.from_bytes(head[offset : offset + 4], "big")
        kind = head[offset + 4 : offset + 8]
        if kind not in _MP4_TOP_LEVEL_BOXES:
            return False
        if kind == b"moov":
            seen_moov = True
        elif kind in (b"mdat", b"moof"):
            return seen_moov
        if size == 1:
            if offset + 16 > len(head):
                return False
            size = int.from_bytes(head[offset + 8 : offset + 16], "big")
        elif size == 0:
            return False  # box runs to the end of the file: no index found before it
        if size < 8:
            return False
        offset += size
    return seen_moov


def _announce_part(record: S3EventRecord, upload_id: str, part_number: int) -> dict[str, Any]:
    """Publish ``ObjectPartReceived`` for a part after the first of a receiving asset."""
    bucket, obj = record.bucket, record.object
    metrics.add_metric(name="PartsObserved", unit=MetricUnit.Count, value=1)
    status, hit = asset_client._lookup_asset_by_location(bucket.name, obj.key)
    asset_id = hit.get("assetId") if status == 200 else None
    if asset_id:
        event_publisher._publish_connector_event(
            "ObjectPartReceived",
            {
                "asset_id": asset_id,
                "storage_location": _storage_location(
                    bucket.name, obj.key, region=record.awsRegion
                ),
                "upload_id": upload_id,
                "part_number": part_number,
                "size": obj.partSize,
                "etag": str(obj.partETag or "").strip('"'),
            },
        )
    return {
        "action": "part_observed",
        "key": obj.key,
        "uploadId": upload_id,
        "partNumber": part_number,
        "assetId": asset_id,
        "status": "processed",
    }


@tracer.capture_method
def handle_part_uploaded(record: S3EventRecord, origin: str = "realtime") -> dict[str, Any]:
    """Register an object from the FIRST PART of its in-progress multipart upload.

    S3 GetPart reads a part before ``CompleteMultipartUpload``. Part 1 is the object's
    head, so it carries everything the object path's checks read from the head: the
    prefix filter (the key), magic-byte typing and ffprobe (the leading bytes). Those
    run here, and the asset is registered with ``uploadStatus: in_progress`` — the
    Asset Service mints it with a ``receiving`` Location and starts no pipelines,
    because the object cannot be read until it exists.

    What is NOT available yet, and arrives with the completion's ``Object Created``
    (``handle_object_created``, which finalizes this same asset): the object's size,
    its CRC64NVME, its storage class, its tags, and a tail read for ffprobe.

    Parts after the first publish ``ObjectPartReceived`` (number, size, ETag) for the
    asset part 1 registered: how much of the upload has landed. The checks have
    already run, so the part's bytes are not read. S3 does not order these events, so
    a later part processed before part 1 has registered the asset finds no asset and
    publishes nothing; it is not retried, because nothing depends on every part being
    announced (the streaming transcode reads the parts itself).
    """
    bucket = record.bucket
    obj = record.object
    upload_id = obj.uploadId
    part_number = obj.partNumber
    if not upload_id or not part_number:
        logger.warning(
            "Part event without uploadId/partNumber — skipping",
            extra={"key": obj.key, "upload_id": upload_id, "part_number": part_number},
        )
        return {"action": "skipped", "reason": "missing_upload_identity", "key": obj.key}

    if not key_filter.matches_prefix_filter(
        obj.key, (worker_runtime.CONNECTOR_CONFIG or {}).get("prefixFilter")
    ):
        metrics.add_metric(name="ObjectsSkipped", unit=MetricUnit.Count, value=1)
        return {"action": "skipped", "reason": "prefix_filter", "key": obj.key}

    if part_number != 1:
        return _announce_part(record, upload_id, part_number)

    try:
        part = worker_runtime._get_s3_client().get_part(
            Bucket=bucket.name,
            Key=obj.key,
            UploadId=upload_id,
            PartNumber=1,
            Range=f"bytes=0-{PART_PROBE_BYTES - 1}",
        )
    except Exception as e:
        reason = _GETPART_SKIP_CODES.get(_client_error_code(e))
        if reason is None:
            # AccessDenied (no s3:GetIncompleteUpload / kms:Decrypt), throttling, 5xx —
            # retryable or a configuration fault that must be visible: redrive → DLQ.
            raise
        metrics.add_metric(name="PartReadSkipped", unit=MetricUnit.Count, value=1)
        logger.warning(
            "GetPart returned nothing to register",
            extra={"key": obj.key, "upload_id": upload_id, "reason": reason, "error": str(e)},
        )
        return {"action": "skipped", "reason": reason, "key": obj.key, "uploadId": upload_id}

    if part.get("MultipartUploadStatus") == "COMPLETED":
        # The upload finished before this announcement was processed. Its Object
        # Created event registers the whole object; registering from a part now would
        # only describe less than that registration will.
        part["Body"].close()
        return {
            "action": "skipped",
            "reason": "upload_already_completed",
            "key": obj.key,
            "uploadId": upload_id,
        }

    head_bytes = part["Body"].read()
    classification = classifier.classify_object(
        obj.key, size=None, bucket=bucket.name, prefetched=head_bytes
    )
    logger.debug(
        "Part classification result",
        extra={
            "key": obj.key,
            "mediaType": classification.get("mediaType"),
            "format": classification.get("format"),
            "probe_bytes": len(head_bytes),
            "content_range": part.get("ContentRange"),
        },
    )

    result: dict[str, Any] = {
        "action": "ingest_part",
        "storageLocation": _storage_location(bucket.name, obj.key, region=record.awsRegion),
        "size": None,
        "eTag": None,
        "checksum": {"algorithm": None, "value": None},
        "classification": classification,
        "uploadId": upload_id,
        "uploadStatus": "in_progress",
        "connector": {
            "id": worker_runtime.CONNECTOR_ID,
            "tenantId": TENANT_ID,
            "version": DEPLOYED_VERSION,
        },
        "eventTime": record.eventTime,
        "processedAt": datetime.now(UTC).isoformat(),
        "status": "processed",
    }
    asset_id, decision = _ingest_to_asset_service(result, origin=origin)
    result["decision"] = decision
    result["assetId"] = asset_id

    if decision == "new_asset" and asset_id:
        metrics.add_metric(name="ObjectsReceiving", unit=MetricUnit.Count, value=1)
        # ObjectIngestStarted, not ObjectIngested: the object does not exist yet, so a
        # pipeline that starts here must be one built for it (a connector-ingest-trigger
        # selecting this event, which can read the arrived parts and then wait for
        # ObjectIngestCompleted). It carries the trigger envelope for exactly that.
        event_publisher._publish_connector_event(
            "ObjectIngestStarted",
            {
                "asset_id": asset_id,
                "storage_location": result["storageLocation"],
                "upload_id": upload_id,
                "ingest_phase": "started",
                "ingest_status": "receiving",
                "asset_type": classification["mediaType"],
                "asset_sub_type": classification.get("format", ""),
                "mime_type": classification.get("mimeType", ""),
                # Whether the object can be decoded from its beginning before the rest
                # arrives (a streaming transcode can start now), decided from these bytes.
                "decodable_from_start": decodable_from_start(head_bytes),
                "envelope": _build_trigger_envelope(
                    origin_kind="connector",
                    subject_asset_ids=[asset_id],
                    params={"connectorId": worker_runtime.CONNECTOR_ID, "uploadId": upload_id},
                ),
            },
        )
    return result


@tracer.capture_method
def handle_upload_aborted(record: S3EventRecord) -> dict[str, Any]:
    """An in-progress multipart upload was aborted.

    If its first part registered an asset, that asset's Location is still
    ``receiving`` and its bytes will now never arrive, so it is marked deleted.

    Reconciled against current S3 state rather than trusted: when an object
    exists at the key, the abort was of a second upload over it (rule U left that
    Location ``available``), and nothing is changed. Indeterminate visibility raises
    for a retry instead of guessing.
    """
    bucket = record.bucket.name
    key = record.object.key
    visible = s3_access._object_is_visible(bucket, key)
    if visible is None:
        raise RuntimeError(f"Could not determine whether s3://{bucket}/{key} exists")
    if visible:
        return {"action": "skipped", "reason": "object_exists", "key": key}

    metrics.add_metric(name="UploadsAborted", unit=MetricUnit.Count, value=1)
    _status, hit = asset_client._lookup_asset_by_location(bucket, key)
    asset_client._patch_location(bucket, key, "mark-deleted", sequencer=record.object.sequencer)
    event_publisher._publish_connector_event(
        "AssetDeleted",
        {
            "storageLocation": _storage_location(bucket, key),
            "deletionSource": "upload_aborted",
            "uploadId": record.object.uploadId or "",
        },
    )
    if hit.get("assetId"):
        # Fails every run paused on this upload (wait-for-ingest): the bytes it is
        # waiting for will never arrive.
        event_publisher._publish_connector_event(
            "ObjectIngestAborted",
            {
                "asset_id": hit["assetId"],
                "storage_location": _storage_location(bucket, key),
                "upload_id": record.object.uploadId or "",
                "ingest_phase": "aborted",
                "ingest_status": "aborted",
            },
        )
    return {
        "action": "upload_aborted",
        "storageLocation": _storage_location(bucket, key),
        "uploadId": record.object.uploadId,
        "connector": {"id": worker_runtime.CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }
