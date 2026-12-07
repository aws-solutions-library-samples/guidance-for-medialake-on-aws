"""S3 Explorer routes.

Browse a connected bucket (objects + folders-only prefix tree, lazy-paginated), resolve each
object's inline registration status (lazily, per row), manage connector prefixes, and create
folders in read-write contexts. Connector-scoped + tenant-isolated; never returns credentials.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from urllib.parse import urlparse

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from aws_lambda_powertools.metrics import MetricUnit
from domain import lifecycle_events
from domain.declaration import ConfigInvalid
from domain.explorer import (
    classify_registration,
    in_storage_root,
    shape_listing,
    validate_prefix,
)
from domain.prefix_scope import matches_prefix_filter
from domain.worker_settings import check_deliverable, config_of
from infra import connector_outbox
from infra.worker_config import push_worker_config
from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.exceptions import ConflictError, NotFoundError
from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

from explorer_gateway import S3ExplorerGateway
from handler import app, declaration_for, logger, metrics, recording, repository, tracer
from models import CreateFolderRequest, ManagePrefixRequest
from repository import ConnectorChanged

_gateway = S3ExplorerGateway()

# The base URL is resolved and validated by shared_utilities.service_urls — the
# https/host check that used to live here now exists once, for every caller.

# Allowed URI schemes for storage_uri lookups (SSRF prevention).
_ALLOWED_STORAGE_SCHEMES = frozenset({"s3", "s3a"})


def _require_connector(connector_id: str, tenant_id: str) -> dict:
    connector = repository.get_connector(connector_id, tenant_id)
    if not connector:
        raise NotFoundError(f"Connector {connector_id} not found")
    return connector


def _object_key_from_uri(storage_uri: str) -> str | None:
    if "://" not in storage_uri:
        return storage_uri or None
    without_scheme = storage_uri.split("://", 1)[1]
    return without_scheme.split("/", 1)[1] if "/" in without_scheme else None


@app.get("/connectors/<connector_id>/explorer/objects")
@tracer.capture_method
def browse_objects(connector_id: str):
    """Browse a connected bucket: folders (prefix tree) + objects, lazily paginated."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="ExplorerBrowse", unit=MetricUnit.Count, value=1)

    connector = _require_connector(connector_id, tenant_id)
    qs = app.current_event.get_query_string_value
    prefix = qs("prefix", "") or ""
    if not validate_prefix(prefix):
        raise BadRequestError("Invalid prefix")
    token = qs("token") or None
    folders_only = (qs("mode", "") or "").lower() == "folders"
    try:
        limit = min(max(int(qs("limit", "200")), 1), 1000)
    except (ValueError, TypeError):
        limit = 200

    try:
        response = _gateway.list_objects(
            connector, prefix=prefix, token=token, max_keys=limit, folders_only=folders_only
        )
    except Exception as e:  # a bucket/permission error is a 400, not a 500
        logger.warning("Explorer browse failed", extra={"error": str(e)})
        raise BadRequestError("Unable to list bucket contents — check connector access") from e

    listing = shape_listing(response, prefix)
    result = listing.to_dict()

    # Server-side key search within the loaded page.
    search = (qs("search", "") or "").lower()
    if search:
        result["objects"] = [o for o in result["objects"] if search in o["key"].lower()]
        result["folders"] = [f for f in result["folders"] if search in f["prefix"].lower()]
    return json_response(result)


@app.get("/connectors/<connector_id>/explorer/registration")
@tracer.capture_method
def get_registration_status(connector_id: str):
    """Resolve one object's inline registration status — lazy, per row.

    Definitive locally for prefix-excluded / failed; best-effort Asset lookup for registered.
    """
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    connector = _require_connector(connector_id, tenant_id)

    storage_uri = app.current_event.get_query_string_value("storageUri", "")
    if not storage_uri:
        raise BadRequestError("storageUri query parameter is required")

    key = _object_key_from_uri(storage_uri)
    # The connector's declared settings name its bucket and base prefix; the record
    # has no top-level ``bucket_name``.
    settings = config_of(connector)
    prefix_filter = settings.get("prefixFilter")
    prefix_matched = matches_prefix_filter(key, prefix_filter) if key else None
    in_root = in_storage_root(
        storage_uri, bucket=settings.get("bucketName") or "", prefix=settings.get("prefix")
    )
    hr_item = _find_human_review_item(tenant_id, connector_id, storage_uri) if in_root else None
    asset_hit = (
        _lookup_asset_by_location(connector, storage_uri)
        if in_root and prefix_matched is not False and not hr_item
        else None
    )

    status = classify_registration(
        asset_hit=asset_hit, prefix_matched=prefix_matched, hr_item=hr_item, in_root=in_root
    )
    return json_response({"storageUri": storage_uri, **status})


@app.patch("/connectors/<connector_id>/explorer/prefixes")
@tracer.capture_method
def manage_prefix(connector_id: str):
    """Add or remove a pattern in the connector's key filter (read-write).

    The same change an edit of ``prefixFilter`` makes: validated against the
    connector's declaration, applied to the worker first and recorded after.
    """
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="ExplorerManagePrefix", unit=MetricUnit.Count, value=1)

    connector = _require_connector(connector_id, tenant_id)
    request = parse_request_body(app, ManagePrefixRequest)
    if not validate_prefix(request.prefix):
        raise BadRequestError("Invalid prefix")
    declaration = declaration_for(connector)
    if not declaration.declared:
        raise BadRequestError("This connector predates declared settings")

    before = config_of(connector)
    prefix_filter = dict(before.get("prefixFilter") or {})
    patterns = list(prefix_filter.get(request.list) or [])
    if request.action == "add":
        if request.prefix not in patterns:
            patterns.append(request.prefix)
    else:  # remove
        patterns = [p for p in patterns if p != request.prefix]
    prefix_filter[request.list] = patterns
    try:
        after = declaration.validate_config({**before, "prefixFilter": prefix_filter})
        check_deliverable(after)
    except ConfigInvalid as exc:
        return error_response(
            400,
            "INVALID_CONFIG",
            "The key filter is invalid",
            details=[{"field": e["path"], "message": e["message"]} for e in exc.errors],
        )

    if after != before:
        try:
            push_worker_config(connector, after)
        except ConfigInvalid as exc:
            # The worker's whole environment would exceed Lambda's cap; refused before
            # anything changed.
            return error_response(
                400,
                "INVALID_CONFIG",
                "The key filter is invalid",
                details=[{"field": e["path"], "message": e["message"]} for e in exc.errors],
            )
        except Exception as exc:  # noqa: BLE001 — refused, so nothing claims it applied
            logger.error(
                "Key filter not applied to the worker; the change is not recorded",
                extra={"connector_id": connector_id, "error": str(exc)},
            )
            return error_response(
                502,
                "WORKER_UPDATE_FAILED",
                f"The key filter could not be applied to the connector's worker: {exc}",
            )
        # ConnectorUpdated is recorded with the change (the transactional outbox).
        record_updated, updated_events = recording(
            lifecycle_events.UPDATED,
            ctx.user_id,
            extra={
                "updated_fields": ["config"],
                "updatedFields": ["config"],
                "changedSettings": ["prefixFilter"],
            },
        )
        try:
            updated = repository.update_connector(
                tenant_id,
                connector_id,
                {"config": after},
                ctx.user_id,
                record_events=record_updated,
                current=connector,
            )
        except ConnectorChanged as exc:
            raise ConflictError(str(exc)) from exc
        if updated is None:
            raise NotFoundError(f"Connector {connector_id} not found")
        connector_outbox.publish(updated_events)
    return json_response(
        {"connectorId": connector_id, "prefixFilter": after.get("prefixFilter") or {}},
        preserve_keys=frozenset({"prefixFilter"}),
    )


@app.post("/connectors/<connector_id>/explorer/folders")
@tracer.capture_method
def create_folder(connector_id: str):
    """Create a folder (zero-byte placeholder) in the bucket(read-write connectors)."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="ExplorerCreateFolder", unit=MetricUnit.Count, value=1)

    connector = _require_connector(connector_id, tenant_id)
    request = parse_request_body(app, CreateFolderRequest)
    if not validate_prefix(request.prefix):
        raise BadRequestError("Invalid folder path")
    try:
        _gateway.create_folder(connector, request.prefix)
    except Exception as e:
        logger.warning("Explorer create folder failed", extra={"error": str(e)})
        raise BadRequestError("Unable to create folder — check connector write access") from e
    key = request.prefix if request.prefix.endswith("/") else f"{request.prefix}/"
    return json_response({"connectorId": connector_id, "prefix": key, "created": True})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _find_human_review_item(tenant_id: str, connector_id: str, storage_uri: str) -> dict | None:
    for event in repository.list_human_review_events(tenant_id, connector_id, limit=200):
        if event.get("storage_uri") == storage_uri:
            return event
    return None


def _lookup_asset_by_location(
    connector: dict, storage_uri: str, tenant_id: str | None = None
) -> dict | None:
    """Best-effort Asset Service by-location lookup (SigV4). Returns None on any failure.

    The asset service addresses an object by the connector's storage root (its id) and
    the key, so only an object in this connector's bucket can be looked up; any other
    URI has no asset through this connector.
    """
    if not base_url_configured():
        return None

    # SSRF prevention: only allow known storage schemes (s3:// / s3a://).
    parsed_uri = urlparse(storage_uri)
    if parsed_uri.scheme and parsed_uri.scheme not in _ALLOWED_STORAGE_SCHEMES:
        return None
    # Split by hand: urlparse would cut a key at "?" or "#", which S3 keys may contain.
    bucket = storage_uri.split("://", 1)[-1].split("/", 1)[0]
    if bucket != (config_of(connector).get("bucketName") or ""):
        return None
    key = _object_key_from_uri(storage_uri)
    if not key:
        return None

    try:
        from urllib.parse import quote

        from botocore.awsrequest import AWSRequest
        from botocore.session import Session
        from shared_utilities.service_signing import sign_platform_request

        url = (
            f"{service_url(ServicePaths.ASSETS, '/by-location')}"
            f"?rootId={quote(str(connector.get('connector_id') or ''), safe='')}"
            f"&key={quote(key, safe='')}"
        )
        # The custom authorizer's IAM strategy resolves internal callers from
        # X-Source-Service; without it the lookup fails closed (401) and every
        # registered object rendered as "pending" in the Explorer, which is wrong.
        # X-Tenant-ID scopes the service principal to the CALLER's tenant — without it
        # the principal defaults to tenant "system" and the LOCPTR lookup misses
        # (assets are tenant-partitioned), which also rendered "pending" for real assets.
        headers = {"X-Source-Service": "connectors-service"}
        if tenant_id is None:
            tenant_id = get_current_context().tenant_id
        if tenant_id:
            headers["X-Tenant-ID"] = tenant_id
        aws_request = AWSRequest(method="GET", url=url, headers=headers)
        creds = Session().get_credentials().get_frozen_credentials()
        sign_platform_request(
            aws_request, credentials=creds, region=os.environ.get("AWS_REGION", "us-east-1")
        )
        req = urllib.request.Request(url, headers=dict(aws_request.headers), method="GET")
        resp = urllib.request.urlopen(req, timeout=5)  # noqa: S310
        body = json.loads(resp.read().decode() or "{}")
        data = body.get("data") or {}
        if not data:
            return None
        return {
            "decision": data.get("decision") or "new_asset",
            "assetId": data.get("id") or data.get("assetId"),
        }
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError, TypeError, KeyError):
        return None
