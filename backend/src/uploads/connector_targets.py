"""Connector-targeted upload destination resolution.

Resolves a connector id to its bucket + prefix jail for upload targeting, and
validates a caller-chosen destination folder against that jail. The Cedar
``upload`` grant was already enforced at the edge (declared-route authorization);
this module enforces the remaining server-side invariants:

  * the connector belongs to the caller's tenant;
  * the connector opted into uploads (its ``config.uploadPermission`` is
    ``read_write`` — S3 4.0.0's declared setting);
  * the chosen destination folder stays inside the connector's prefix jail
    (browse-visibility == write-visibility).

Connectors are the connectors domain's data, so they are read through its API
(``GET /connectors/{id}``, ``GET /connectors``) on this service's own identity
(``SERVICE#uploads-service``, granted ``connectors:read`` and ``connectors:list``),
never from its table. The call is scoped to the caller's tenant by ``X-Tenant-ID``,
so another tenant's connector answers 404 exactly like an absent one.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger
from utils.validation import ValidationError

logger = Logger(child=True)


#: Identifies this service to the authorizer's IAM strategy (``SERVICE#uploads-service``).
_SOURCE_SERVICE = "uploads-service"
#: A connector lookup is on the upload request path; a slow connectors API must not
#: hold the upload open.
_TIMEOUT_SECONDS = 5
#: Bound on list pages for the target picker (100 connectors a page).
_MAX_PAGES = 10


def _connectors_get(path: str, tenant_id: str) -> tuple[int, dict[str, Any]]:
    """A SigV4-signed ``GET`` on the connectors API: ``(status, body)``.

    ``(0, {})`` when the API is not configured or cannot be reached.
    """
    from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

    if not base_url_configured():
        return 0, {}
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    url = f"{service_url(ServicePaths.CONNECTORS)}{path}"
    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        "X-Source-Service": _SOURCE_SERVICE,
    }
    try:
        request = AWSRequest(method="GET", url=url, headers=headers)
        credentials = BotocoreSession().get_credentials()
        if credentials is None:
            return 0, {}
        # The identity proof plus SigV4: the authorizer binds the caller by its role.
        sign_platform_request(
            request,
            credentials=credentials.get_frozen_credentials(),
            region=os.environ.get("AWS_REGION", "us-east-1"),
        )
        signed = urllib.request.Request(url, headers=dict(request.headers), method="GET")  # noqa: S310  # nosec B310
        with urllib.request.urlopen(signed, timeout=_TIMEOUT_SECONDS) as response:  # noqa: S310  # nosec B310
            return response.status, json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {}
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        logger.warning("Connectors API unavailable", extra={"path": path, "error": str(exc)})
        return 0, {}


def _data(body: dict[str, Any]) -> Any:
    return body.get("data", body) if isinstance(body, dict) else {}


def get_connector_for_upload(connector_id: str, tenant_id: str) -> dict[str, Any]:
    """Fetch a connector and verify it is a valid upload target.

    Returns a dict with ``bucket``, ``prefix``, ``region`` and the API ``record``.

    Raises:
        ValidationError: with a machine-readable code —
            ``CONNECTOR_UPLOADS_UNCONFIGURED`` (the connectors API cannot be
            reached or refused this service: a deployment problem, 503),
            ``CONNECTOR_NOT_FOUND`` (absent, deleted OR another tenant's —
            indistinguishable by design, so ids don't leak across tenants),
            ``CONNECTOR_NOT_WRITABLE`` (uploadPermission != read_write),
            ``CONNECTOR_MISCONFIGURED`` (no bucket on the record).
    """
    status, body = _connectors_get(f"/{quote(connector_id, safe='')}", tenant_id)
    if status == 404:
        raise ValidationError("Connector not found", "CONNECTOR_NOT_FOUND")
    if status != 200:
        if status in (401, 403):
            logger.error(
                "The connectors API refused the uploads service; check SERVICE#uploads-service",
                extra={"status": status},
            )
        raise ValidationError(
            "Connector-targeted uploads are not available right now",
            "CONNECTOR_UPLOADS_UNCONFIGURED",
        )
    record = _data(body)
    if not isinstance(record, dict) or record.get("status") == "deleted":
        raise ValidationError("Connector not found", "CONNECTOR_NOT_FOUND")

    # The connector's declared settings (``config``), as the connectors API returns them.
    config = record.get("config") if isinstance(record.get("config"), dict) else {}
    if config.get("uploadPermission") != "read_write":
        raise ValidationError(
            "Connector does not allow uploads (uploadPermission is read_only)",
            "CONNECTOR_NOT_WRITABLE",
        )

    bucket = config.get("bucketName") or ""
    if not bucket:
        raise ValidationError("Connector has no bucket configured", "CONNECTOR_MISCONFIGURED")
    return {
        "bucket": bucket,
        "prefix": config.get("prefix") or "",
        # Presigned URLs must be signed against the bucket's own regional
        # endpoint or SigV4 fails on redirect.
        "region": config.get("bucketRegion") or "",
        "record": record,
    }


def list_upload_connectors(tenant_id: str) -> list[dict[str, Any]]:
    """The tenant's connectors that accept uploads (``config.uploadPermission == read_write``).

    Pages ``GET /connectors`` and keeps the writable, not deleted ones. Returns ``id``
    and ``name`` for the upload-target picker; an unreachable API is an empty picker
    rather than a failed page.
    """
    out: list[dict[str, Any]] = []
    cursor: str | None = None
    for _page in range(_MAX_PAGES):
        query = "?limit=100" + (f"&nextToken={quote(cursor, safe='')}" if cursor else "")
        status, body = _connectors_get(query, tenant_id)
        if status != 200:
            logger.warning("Could not list upload connectors", extra={"status": status})
            return out
        data = _data(body)
        items = data.get("items", []) if isinstance(data, dict) else []
        for item in items:
            config = item.get("config") if isinstance(item.get("config"), dict) else {}
            if item.get("status") == "deleted" or config.get("uploadPermission") != "read_write":
                continue
            if item.get("connectorId"):
                out.append({"id": item["connectorId"], "name": item.get("name", "")})
        cursor = ((data.get("pagination") or {}) if isinstance(data, dict) else {}).get(
            "nextCursor"
        )
        if not cursor:
            return out
    return out


def managed_intake_destination(
    chosen: str | None,
    *,
    tenant_id: str,
    user_id: str,
    shared_root: str,
    user_root: str,
) -> str:
    """The destination folder for an upload into the managed intake (uploads) bucket.

    The uploads bucket keeps assets under two ownership roots and nothing at its
    top level: ``{shared_root}/{tenant}/`` (tenant-owned) and
    ``{user_root}/{tenant}/{user}/`` (a person's own). The managed intake
    connector has no prefix, so the generic jail would put an upload at the bucket
    root, where neither the uploads API nor the intake connector's role may write
    or read. A folder the caller picks under the tenant's shared root is kept;
    anything else lands in, and must stay inside, the caller's own root.

    Raises:
        ValidationError: on traversal attempts, or a folder outside both roots.
    """
    shared = f"{shared_root.strip('/')}/{tenant_id}/"
    own = f"{user_root.strip('/')}/{tenant_id}/{user_id}/"
    raw = (chosen or "").strip().lstrip("/")
    jail = shared if raw.startswith(shared) else own
    return validate_destination_prefix(chosen, jail)


def validate_destination_prefix(chosen: str | None, jail_prefix: str) -> str:
    """Normalize + jail-check a caller-chosen destination folder.

    The caller may pick any folder INSIDE the connector's prefix jail (the same
    boundary the S3 Explorer browses). Returns the normalized prefix, ``""`` for
    the bucket root (only when the jail itself is empty), always ``/``-terminated
    when non-empty.

    Raises:
        ValidationError: on traversal attempts or a jail escape.
    """
    raw = (chosen or "").strip()
    # Control characters (incl. NUL) are rejected outright — they are a key-
    # smuggling / log-confusion vector and never a legitimate folder name.
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ValidationError("Invalid destination folder", "INVALID_DESTINATION")
    # Normalize: no leading slash, collapse duplicate slashes, no traversal.
    raw = raw.lstrip("/")
    while "//" in raw:
        raw = raw.replace("//", "/")
    if raw and not raw.endswith("/"):
        raw += "/"
    segments = [s for s in raw.split("/") if s]
    if any(s in (".", "..") for s in segments):
        raise ValidationError("Invalid destination folder", "INVALID_DESTINATION")

    jail = (jail_prefix or "").lstrip("/")
    if jail and not jail.endswith("/"):
        jail += "/"

    if not raw:
        # No explicit folder: default to the jail root.
        return jail

    if jail and not raw.startswith(jail):
        raise ValidationError(
            "Destination folder is outside the connector's prefix",
            "DESTINATION_OUTSIDE_PREFIX",
        )
    return raw
