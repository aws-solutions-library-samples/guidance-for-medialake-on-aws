"""Reads of the watched bucket: HEAD, tags, version links, visibility and storage class."""

import json
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any

import worker_runtime
from s3_event_models import S3EventRecord
from worker_runtime import logger


def _version_kwargs(version_id: str | None) -> dict[str, str]:
    """``{"VersionId": ...}`` for an S3 read pinned to one object version.

    Every read on the ingest path is pinned to the version the event names. Without it
    two overwrites in quick succession registered the first event with the second
    version's size, hash and tags.
    """
    return {"VersionId": version_id} if version_id else {}


#: The S3 annotation that links an object as the next version of an asset:
#: ``{"assetId": "...", "representationId": "..."}``. Names cannot start with "aws"
#: or "s3", hence the dotted ``medialake.`` prefix.
VERSION_LINK_ANNOTATION = "medialake.version-of"


#: Annotations are unavailable in some Regions (me-central-1, me-south-1); there the
#: read fails and the object registers without a link.
_ANNOTATIONS_UNSUPPORTED = {"MethodNotAllowed", "NotImplemented", "InvalidRequest"}


def _read_version_link(bucket: str, key: str, version_id: str | None = None) -> dict | None:
    """The ``medialake.version-of`` annotation as ``{"assetId", "representationId"}``.

    The customer's link carrier: the object is the next version of the
    named representation, which must live in this connector's root. ``None`` when the
    object carries none, the payload is not a link, the client predates the annotation
    API, or the Region does not support annotations. Never raises. Object tags carry
    no version link.
    """
    client = worker_runtime._get_s3_client()
    getter = getattr(client, "get_object_annotation", None)
    if getter is None:
        return None
    try:
        resp = getter(
            Bucket=bucket,
            Key=key,
            AnnotationName=VERSION_LINK_ANNOTATION,
            **_version_kwargs(version_id),
        )
        body = resp.get("AnnotationPayload") or resp.get("Body")
        raw = body.read() if hasattr(body, "read") else body
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        payload = json.loads(raw or "{}")
    except Exception as e:  # noqa: BLE001 — no annotation is the normal answer
        code = str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))
        if code not in ("NoSuchAnnotation", "NoSuchKey", "404", *_ANNOTATIONS_UNSUPPORTED):
            logger.info("Version-link annotation not read", extra={"key": key, "error": str(e)})
        return None
    asset_id = str((payload or {}).get("assetId") or "").strip()
    rep_id = str((payload or {}).get("representationId") or "").strip()
    if not asset_id or not rep_id or "/" in asset_id or "/" in rep_id:
        logger.warning("Ignoring malformed version-link annotation", extra={"key": key})
        return None
    return {"assetId": asset_id, "representationId": rep_id, "carrier": "annotation"}


def _fetch_object_tags(bucket: str, key: str, version_id: str | None = None) -> dict[str, str]:
    """Fetch S3 object tags as a ``{key: value}`` dict (empty on failure).

    Surfaces producer-stamped ``medialake-*`` tags (asset-id / derived-from /
    representation-purpose) so the four-axis decision rule can route reconcile /
    derivative / purpose server-side. Best-effort: failures degrade to ``{}``.
    """
    try:
        resp = worker_runtime._get_s3_client().get_object_tagging(
            Bucket=bucket, Key=key, **_version_kwargs(version_id)
        )
        return {t["Key"]: t["Value"] for t in resp.get("TagSet", [])}
    except Exception as e:  # noqa: BLE001 — tagging is best-effort enrichment
        logger.warning("Failed to get object tags", extra={"error": str(e), "key": key})
        return {}


def _current_version(bucket: str, key: str) -> tuple[bool | None, str | None]:
    """``(visible, current S3 version id)`` of the object's latest version.

    HeadObject 200 → visible (with its ``VersionId`` on a versioned bucket);
    404/NoSuchKey (or a 405 on a delete-marker-latest) → not visible; ``(None, None)``
    on any other failure (indeterminate — callers must not guess).
    """
    try:
        head = worker_runtime._get_s3_client().head_object(Bucket=bucket, Key=key)
        vid = head.get("VersionId") if isinstance(head, dict) else None
        return True, (None if vid in (None, "", "null") else vid)
    except Exception as e:  # noqa: BLE001 — classify via the error code
        code = str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))
        if code in ("404", "NoSuchKey", "NotFound", "405", "MethodNotAllowed"):
            return False, None
        logger.warning("HeadObject visibility check failed", extra={"key": key, "error": str(e)})
        return None, None


def _client_error_code(exc: Exception) -> str:
    """The S3 error code of a botocore ``ClientError`` (``""`` for anything else)."""
    return str(getattr(exc, "response", {}).get("Error", {}).get("Code", "") or "")


def _object_is_visible(bucket: str, key: str) -> bool | None:
    """Whether the object's LATEST version is currently visible (reconciliation).

    HeadObject 200 → visible; 404/NoSuchKey (or a 405 on a delete-marker-latest) → not
    visible; ``None`` on any other failure (indeterminate — callers must not guess).
    """
    try:
        worker_runtime._get_s3_client().head_object(Bucket=bucket, Key=key)
        return True
    except Exception as e:  # noqa: BLE001 — classify via the error code
        code = str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))
        if code in ("404", "NoSuchKey", "NotFound", "405", "MethodNotAllowed"):
            return False
        logger.warning("HeadObject visibility check failed", extra={"key": key, "error": str(e)})
        return None


def _head_object(bucket: str, key: str, version_id: str | None = None) -> dict[str, Any]:
    """HeadObject the object; ``{}`` when the call fails (best-effort).

    One call serves two intake needs — ``ContentLength`` (the authoritative object size,
    which the S3 Batch sync path cannot supply) and ``StorageClass`` — so callers on the
    ingest path take it once and derive both rather than heading the object twice.
    """
    try:
        return worker_runtime._get_s3_client().head_object(
            Bucket=bucket, Key=key, **_version_kwargs(version_id)
        )
    except Exception as e:  # noqa: BLE001 — best-effort; callers fall back to defaults
        logger.warning("HeadObject failed", extra={"error": str(e), "key": key})
        return {}


def _iso(value: Any) -> str | None:
    """A datetime (HeadObject ``LastModified``) as ISO 8601 UTC, else ``None``."""
    if value is None:
        return None
    if hasattr(value, "astimezone"):
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return str(value) or None


def _restore_expiry_from_head(head: dict[str, Any]) -> str | None:
    """The restored copy's expiry from HEAD's ``Restore`` header, as ISO 8601 UTC."""
    header = str(head.get("Restore") or "")
    marker = 'expiry-date="'
    if marker not in header:
        return None
    start = header.index(marker) + len(marker)
    end = header.find('"', start)
    if end <= start:
        return None
    try:
        return _iso(parsedate_to_datetime(header[start:end]))
    except (TypeError, ValueError, IndexError):
        return None


#: Intelligent-Tiering access tiers a Location may record.
_ACCESS_TIERS = frozenset(
    {
        "FREQUENT_ACCESS",
        "INFREQUENT_ACCESS",
        "ARCHIVE_INSTANT_ACCESS",
        "ARCHIVE_ACCESS",
        "DEEP_ARCHIVE_ACCESS",
    }
)


def _access_tier_from_head(head: dict[str, Any]) -> str | None:
    """``ArchiveStatus`` from HEAD (only the two archive access tiers are reported)."""
    status = str(head.get("ArchiveStatus") or "").upper()
    return status if status in _ACCESS_TIERS else None


def _access_tier_from_event(record: S3EventRecord) -> str | None:
    """The destination access tier named by an ``Object Access Tier Changed`` event.

    EventBridge spells it ``destination-access-tier`` (``FREQUENT_ACCESS``,
    ``INFREQUENT_ACCESS``, ``ARCHIVE_INSTANT_ACCESS``, ``ARCHIVE_ACCESS``,
    ``DEEP_ARCHIVE_ACCESS``). Absent on the classic notification shape.
    """
    value = str(record.destinationAccessTier or "").upper().replace("-", "_")
    return value if value in _ACCESS_TIERS else None


def _storage_class_from_head(head: dict[str, Any]) -> str:
    """Storage class from a HeadObject response; default STANDARD.

    S3 omits ``StorageClass`` from HeadObject for STANDARD objects, so absence ==
    STANDARD (as does a failed head, which yields ``{}``).
    """
    return head.get("StorageClass") or "STANDARD"


def _current_storage_class(bucket: str, key: str, version_id: str | None = None) -> str:
    """Return the object's current S3 storage class (HeadObject); default STANDARD.

    Used to populate the per-Location ``storageClass`` on storage-class / tiering
    transitions — the Asset Service requires it for ``change=storage-class``. The
    ingest path instead reuses its own ``_head_object`` result via
    ``_storage_class_from_head`` so it does not head the same object twice.
    """
    return _storage_class_from_head(_head_object(bucket, key, version_id))
