"""Per-representation version management.

GET   /assets/<asset_id>/representations/<rep_id>/versions
GET   /assets/<asset_id>/representations/<rep_id>/versions/<version_id>
POST  /assets/<asset_id>/representations/<rep_id>/versions/<version_id>/restore

A version is identified by its ``versionId``; its ``label`` (``v1``…) is its position
in storage order and may shift when an older version arrives late. Restore copies the
version's bytes back in storage through the connector that owns them: the connectors
service sends the Worker a ``restore_version`` command, and the resulting storage event
registers the copy as the next version (``restoredFrom`` names this one).
"""

import json
import os
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain import restore_requests
from domain.source_renditions import (
    READ_ONLY_MESSAGE,
    SOURCE_RENDITION_READ_ONLY,
    is_rendition_representation,
)
from domain.storage_tier import Tier, classify_location
from domain.versions import (
    VersionNotRestorableError,
    derivatives_by_source_version,
    labelled,
    restore_target,
    version_listing,
)
from handler import app, logger, tracer
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, json_response
from shared_utilities.api_helpers import error_response
from shared_utilities.exceptions import ConflictError, MediaLakeError
from shared_utilities.service_urls import ServicePaths, service_url
from shared_utilities.time_utils import utc_iso

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


def _is_rendition(ctx, asset_id: str, rep_id: str) -> bool:
    """A rendition has no versions: it is rewritten in place."""
    return is_rendition_representation(
        rep_id, _repository.get_representation(ctx.tenant_id, asset_id, rep_id)
    )


@app.get("/assets/<asset_id>/representations/<rep_id>/versions")
@tracer.capture_method
def list_versions(asset_id: str, rep_id: str):
    """List a representation's versions, labelled, in storage order."""
    ctx = get_current_context()
    rep = _repository.get_representation(ctx.tenant_id, asset_id, rep_id)
    if rep is None:
        raise NotFoundError(f"Representation {rep_id} not found on asset {asset_id}")

    versions = _repository.list_representation_versions(ctx.tenant_id, asset_id, rep_id)
    live_rows = _repository.get_representation_subtree(ctx.tenant_id, asset_id, rep_id)
    # What each version produced: only representations derived from this
    # one are read, so a representation with no derivatives costs one extra query.
    derived = [
        r
        for r in _repository.list_representations(ctx.tenant_id, asset_id)
        if (r.get("derived_from") or {}).get("representation_id") == rep_id
    ]
    produced = derivatives_by_source_version(
        rep_id,
        derived,
        {
            r["representation_id"]: _repository.list_derivative_slots(
                ctx.tenant_id, asset_id, r["representation_id"]
            )
            for r in derived
        },
    )
    listing = version_listing(rep, versions, live_rows, produced)
    # The representation's restore request, so a client can show a pending
    # restore, its result, or why it failed, and stop offering a second one.
    view = restore_requests.request_view(
        _repository.get_restore_request(ctx.tenant_id, asset_id, rep_id),
        versions,
        now_iso=utc_iso(),
        current=rep,
    )
    if view is not None:
        listing["restore_request"] = view.as_dict()
    return json_response(data=listing)


@app.get("/assets/<asset_id>/representations/<rep_id>/versions/<version_id>")
@tracer.capture_method
def get_version(asset_id: str, rep_id: str, version_id: str):
    """Return one version of a representation."""
    ctx = get_current_context()
    # The label is a position in storage order, so it comes from the whole list.
    row = next(
        (
            r
            for r in labelled(
                _repository.list_representation_versions(ctx.tenant_id, asset_id, rep_id)
            )
            if r.get("version_id") == version_id
        ),
        None,
    )
    if row is None:
        raise NotFoundError(f"Version {version_id} not found for representation {rep_id}")
    rep = _repository.get_representation(ctx.tenant_id, asset_id, rep_id) or {}
    return json_response(
        data={
            **{k: v for k, v in row.items() if k not in ("PK", "SK", "GSI1PK", "GSI1SK")},
            "current": rep.get("current_version_id") == version_id,
        }
    )


@app.post("/assets/<asset_id>/representations/<rep_id>/versions/<version_id>/restore")
@tracer.capture_method
def restore_version(asset_id: str, rep_id: str, version_id: str):
    """Ask the owning connector to copy this version's bytes back as the newest.

    202: the copy is requested; the storage event it produces registers the new
    version. 409 when the version's bytes are gone; 422 when the connector cannot
    write (``read_only``) or the root is not a connector's.
    """
    ctx = get_current_context()
    if _is_rendition(ctx, asset_id, rep_id):
        return error_response(409, SOURCE_RENDITION_READ_ONLY, READ_ONLY_MESSAGE)
    try:
        target = restore_target(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            rep_id=rep_id,
            version_id=version_id,
        )
    except VersionNotRestorableError as exc:
        raise ConflictError(str(exc)) from exc
    except ValueError as exc:
        raise NotFoundError(str(exc)) from exc
    if target.root_id.startswith("managed:"):
        raise BadRequestError("a managed root's versions are not restored by copy")
    # An offline object version cannot be copied: S3 refuses CopyObject from a Glacier or
    # Deep Archive source until it is retrieved. Refused here with the fix named, rather
    # than accepted and failed later in the Worker.
    offline = _offline_source(ctx.tenant_id, asset_id, rep_id, version_id, target)
    if offline is not None:
        raise MediaLakeError(
            "this version's bytes are offline; retrieve the representation before restoring it",
            error_code="VERSION_ARCHIVED",
            status_code=409,
            details={
                "versionId": version_id,
                "objectVersionId": target.object_version_id,
                "storageClass": offline.storage_class,
                "storageTier": offline.storage_tier.value,
                "readability": offline.tier.value,
            },
        )
    # Copying bytes that are already current makes no new version: ingest records the
    # same bytes seen again. Refused, rather than accepted and never completed.
    # META carries no hash of its own; the current version's row does.
    current = _repository.get_representation(ctx.tenant_id, asset_id, rep_id) or {}
    current_row = (
        _repository.get_representation_version(
            ctx.tenant_id, asset_id, rep_id, current["current_version_id"]
        )
        if current.get("current_version_id") and current["current_version_id"] != version_id
        else None
    ) or {}
    if target.content_hash and target.content_hash == current_row.get("content_hash"):
        raise MediaLakeError(
            "this version's bytes are already the current version's; there is nothing to restore",
            error_code="RESTORE_ALREADY_CURRENT",
            status_code=409,
            details={
                "versionId": version_id,
                "currentVersionId": current.get("current_version_id"),
            },
        )

    # One restore in flight per representation: a double-click or a retry of the same
    # version is answered from the request already made instead of copying the bytes
    # twice (each copy is a new version, and retention prunes older ones for it).
    now = utc_iso()
    try:
        claim = restore_requests.claim(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            rep_id=rep_id,
            version_id=version_id,
            object_version_id=target.object_version_id,
            connector_id=target.root_id,
            user_id=ctx.user_id,
            now_iso=now,
            content_hash=target.content_hash,
        )
    except restore_requests.RestoreInProgressError as exc:
        raise MediaLakeError(
            "another version of this file is being restored; wait for it to finish",
            error_code="RESTORE_IN_PROGRESS",
            status_code=409,
            details={
                "versionId": exc.view.version_id,
                "requestedAt": exc.view.requested_at,
            },
        ) from exc
    if not claim.send:
        logger.info(
            "version restore already requested",
            extra={"asset_id": asset_id, "representation_id": rep_id, "version_id": version_id},
        )
        return _restore_accepted(
            asset_id, rep_id, version_id, target, claim.requested_at, duplicate=True
        )

    try:
        status, answer = _request_restore_copy(
            ctx.tenant_id,
            connector_id=target.root_id,
            key=target.key,
            object_version_id=target.object_version_id,
            asset_id=asset_id,
            representation_id=rep_id,
            version_id=version_id,
        )
    except Exception:
        _release(ctx.tenant_id, asset_id, rep_id, version_id, target, "CONNECTOR_UNREACHABLE")
        raise
    if status >= 400:
        detail = (answer.get("error") or {}) if isinstance(answer, dict) else {}
        # Nothing was queued: free the slot so the next attempt is not a "duplicate".
        _release(
            ctx.tenant_id,
            asset_id,
            rep_id,
            version_id,
            target,
            str(
                detail.get("code")
                or ("CONNECTOR_NOT_FOUND" if status == 404 else "RESTORE_REFUSED")
            ),
        )
    if status == 404:
        raise NotFoundError(f"connector {target.root_id} not found")
    if status >= 400:
        raise MediaLakeError(
            str(detail.get("message") or "the connector refused the restore"),
            error_code=str(detail.get("code") or "RESTORE_REFUSED"),
            status_code=422 if status < 500 else 502,
            details={"connectorId": target.root_id},
        )
    logger.info(
        "version restore requested",
        extra={
            "asset_id": asset_id,
            "representation_id": rep_id,
            "version_id": version_id,
            "connector_id": target.root_id,
        },
    )
    return _restore_accepted(asset_id, rep_id, version_id, target, now, duplicate=False)


def _offline_source(tenant_id: str, asset_id: str, rep_id: str, version_id: str, target):
    """The classification of the source object version when it is not readable, else None.

    The live Location row is consulted when it still holds that object version (a
    lifecycle rule may have moved it since); otherwise the version snapshot's captured
    Location is what the catalog knows.
    """
    now = utc_iso()
    live = next(
        (
            loc
            for loc in _repository.list_locations(tenant_id, asset_id)
            if loc.get("representation_id") == rep_id
            and loc.get("object_version_id") == target.object_version_id
        ),
        None,
    )
    candidates = [live] if live is not None else []
    if not candidates:
        row = _repository.get_representation_version(tenant_id, asset_id, rep_id, version_id) or {}
        candidates = [
            loc
            for loc in row.get("component_locations") or []
            if loc.get("object_version_id") == target.object_version_id
        ]
    for loc in candidates:
        info = classify_location(loc, now_iso=now)
        if info.tier in (Tier.ARCHIVED, Tier.RESTORING):
            return info
    return None


def _restore_accepted(
    asset_id: str, rep_id: str, version_id: str, target, requested_at: str, *, duplicate: bool
):
    """202: the copy is requested (by this call, or by the identical one before it)."""
    return json_response(
        data={
            "assetId": asset_id,
            "representationId": rep_id,
            "versionId": version_id,
            "connectorId": target.root_id,
            "objectVersionId": target.object_version_id,
            "status": "requested",
            "requestedAt": requested_at,
            "duplicate": duplicate,
        },
        status_code=202,
    )


def _release(tenant_id: str, asset_id: str, rep_id: str, version_id: str, target, error: str):
    """Mark this call's request failed after the connector refused or could not be reached."""
    try:
        restore_requests.mark_failed(
            _repository,
            tenant_id=tenant_id,
            asset_id=asset_id,
            rep_id=rep_id,
            version_id=version_id,
            object_version_id=target.object_version_id,
            error=error,
            now_iso=utc_iso(),
        )
    except Exception:  # noqa: BLE001 — the caller's error is the one to report
        logger.exception("could not record the refused restore request")


def _request_restore_copy(tenant_id: str, **body: Any) -> tuple[int, dict]:
    """``POST /connectors/{id}/restore-object`` on the connectors service (SigV4)."""
    from infra.sigv4 import signed_request  # noqa: PLC0415 — lazy (test seams)

    connector_id = body.pop("connector_id")
    response = signed_request(
        "POST",
        service_url(ServicePaths.CONNECTORS, f"{connector_id}/restore-object"),
        headers={
            "X-Tenant-ID": tenant_id,
            "X-Source-Service": "asset-service",
            "Content-Type": "application/json",
        },
        body=json.dumps(
            {
                "key": body["key"],
                "objectVersionId": body["object_version_id"],
                "assetId": body["asset_id"],
                "representationId": body["representation_id"],
                "versionId": body["version_id"],
            }
        ),
        timeout=10.0,
    )
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    return response.status_code, payload if isinstance(payload, dict) else {}
