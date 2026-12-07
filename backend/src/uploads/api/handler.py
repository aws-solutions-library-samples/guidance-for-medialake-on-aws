"""Uploads API Lambda handler — consolidated (one Lambda per /uploads resource).

Previously the four upload operations were four separate single-route Lambdas on
a standalone HTTP API with its own Cognito authorizer. This consolidated handler
registers all four routes on ONE ``APIGatewayRestResolver`` so ``/uploads`` is a
normal top-level resource on the shared REST API behind the SINGLE custom
authorizer (route_permissions.py maps ``uploads:create`` etc.), matching every
other domain.

Imports are relative to the ``uploads`` package root (the Lambda bundle entry is
``backend/src/uploads`` with handler ``api.handler.handler``), NOT the absolute
``uploads.*`` form the old standalone handlers used.
"""

import contextlib
import uuid
from typing import Any

from aliases import create_alias, delete_alias, get_alias, list_aliases
from api.models import (
    AbortUploadRequest,
    CompleteUploadRequest,
    CreateAliasRequest,
    FavoriteLocationRequest,
    PresignedUrlRequest,
    SignPartRequest,
    UploadAccessRequest,
    UploadGrantRequest,
)
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.utilities.typing import LambdaContext
from connector_targets import (
    get_connector_for_upload,
    list_upload_connectors,
    validate_destination_prefix,
)
from contexts import Registrant, UploadContext, get_context_spec
from destination import resolve_destination
from grants import (
    delete_upload_access,
    get_upload_access,
    get_upload_access_many,
    grant_upload,
    may_upload,
    resolve_allowed_principals,
    revoke_upload,
    set_upload_access,
)
from locations import add_favorite, list_favorites, list_recent, record_recent, remove_favorite
from registration import build_origin_tags, register_uploaded_asset
from utils.dynamodb import (
    UploadStateConflict,
    create_upload_session,
    get_upload_session,
    list_upload_sessions,
    update_upload_status,
)
from utils.s3 import (
    abort_multipart_upload,
    complete_multipart_upload,
    create_multipart_upload,
    delete_object,
    generate_presigned_part_url,
    generate_presigned_put_url,
    head_object,
    put_object_tags,
    sanitize_filename,
)
from utils.validation import ValidationError, validate_asset_upload, validate_upload

from config import (
    ASSET_UPLOADS_TABLE,
    MAX_ASSET_SIZE,
    MULTIPART_THRESHOLD,
    PRESIGNED_URL_EXPIRY,
    PRESIGNED_URL_EXPIRY_SINGLE,
    UPLOAD_ALIASES_TABLE,
)
from shared_utilities import (
    api_middleware,
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
    register_exception_handlers,
)

logger = Logger()
tracer = Tracer()
metrics = Metrics()
app = APIGatewayRestResolver(enable_validation=True)
register_exception_handlers(app)


@app.exception_handler(ValidationError)
def handle_upload_validation_error(ex: ValidationError):
    """Map the uploads domain ValidationError to a client error.

    This class extends bare ``Exception``, and the shared handlers map only
    MediaLakeError, Pydantic and ValueError, so without this mapping every
    validation rejection (file type/size/name, connector lookup, prefix jail)
    would surface as an unhandled 500 instead of its intended 4xx.
    """
    status_by_code = {
        "CONNECTOR_NOT_FOUND": 404,
        "CONNECTOR_NOT_WRITABLE": 403,
        "CONNECTOR_UPLOADS_UNCONFIGURED": 503,
        "CONNECTOR_MISCONFIGURED": 500,
    }
    status = status_by_code.get(ex.code, 400)
    logger.warning(
        "Upload validation rejected",
        extra={"code": ex.code, "status": status, "detail": ex.message},
    )
    return error_response(status, ex.code, ex.message)


@app.post("/uploads/presigned-url")
@tracer.capture_method
def create_presigned_url():
    """Generate presigned URL(s) for S3 upload."""
    body = parse_request_body(app, PresignedUrlRequest)
    ctx = get_current_context()
    user_id = ctx.user_id

    # Resolve the upload context (defaults to 'asset' when omitted) and validate
    # against that context's policy. The asset context keeps its exact original
    # validation (and error messages); other contexts use the general validator.
    try:
        spec = get_context_spec(body.context)
    except ValueError as exc:
        return error_response(400, "VALIDATION_ERROR", str(exc))

    # Target-addressed contexts (connector/alias) must go through their
    # dedicated routes, where the Connector/UploadAlias instance is edge-ABAC'd
    # and the destination is prefix-jail resolved. Accepting them here would
    # bypass both.
    if not spec.direct_selectable:
        return error_response(
            400,
            "VALIDATION_ERROR",
            f"Context '{spec.context.value}' requires a target-addressed route "
            f"(POST /uploads/{spec.context.value}s/{{id}}/presigned-url)",
        )

    if spec.context is UploadContext.ASSET:
        validate_asset_upload(body.file_name, body.file_type, body.file_size)
    else:
        validate_upload(
            body.file_name,
            body.file_type,
            body.file_size,
            allowed_type_prefixes=spec.allowed_type_prefixes,
            max_size=spec.max_size,
        )

    # Server-authoritative destination: the key/prefix/tenant-scoping are derived
    # from the authenticated identity + context — never from a client-supplied key.
    destination = resolve_destination(
        spec,
        user_id=user_id,
        tenant_id=ctx.tenant_id,
        file_name=body.file_name,
    )
    s3_key = destination.s3_key
    upload_id = str(uuid.uuid4())
    should_multipart = body.is_multipart or body.file_size > MULTIPART_THRESHOLD

    if should_multipart:
        s3_upload_id = create_multipart_upload(s3_key, body.file_type)
        create_upload_session(
            table_name=ASSET_UPLOADS_TABLE,
            upload_id=upload_id,
            user_id=user_id,
            file_name=body.file_name,
            file_size=body.file_size,
            file_type=body.file_type,
            s3_key=s3_key,
            is_multipart=True,
            s3_upload_id=s3_upload_id,
            tenant_id=ctx.tenant_id,
            context=spec.context.value,
            ttl_seconds=destination.retention_ttl,
            metadata=body.metadata,
        )
        return json_response(
            {
                "uploadId": upload_id,
                "s3Key": s3_key,
                "s3UploadId": s3_upload_id,
                "isMultipart": True,
                "context": spec.context.value,
                "expiresIn": PRESIGNED_URL_EXPIRY,
            }
        )

    presigned = generate_presigned_put_url(s3_key, body.file_type, body.file_size)
    create_upload_session(
        table_name=ASSET_UPLOADS_TABLE,
        upload_id=upload_id,
        user_id=user_id,
        file_name=body.file_name,
        file_size=body.file_size,
        file_type=body.file_type,
        s3_key=s3_key,
        is_multipart=False,
        tenant_id=ctx.tenant_id,
        context=spec.context.value,
        ttl_seconds=destination.retention_ttl,
        metadata=body.metadata,
    )
    return json_response(
        {
            "uploadId": upload_id,
            "s3Key": s3_key,
            "isMultipart": False,
            "context": spec.context.value,
            "url": presigned["url"],
            "headers": presigned["headers"],
            "expiresIn": PRESIGNED_URL_EXPIRY_SINGLE,
        }
    )


@app.post("/uploads/sign-part")
@tracer.capture_method
def sign_part():
    """Sign a multipart upload part."""
    body = parse_request_body(app, SignPartRequest)
    ctx = get_current_context()
    user_id = ctx.user_id

    session = get_upload_session(ASSET_UPLOADS_TABLE, body.upload_id, ctx.tenant_id)
    if not session:
        return error_response(404, "NOT_FOUND", "Upload session not found")
    if session.get("userId") != user_id:
        return error_response(403, "FORBIDDEN", "Unauthorized")
    if session.get("status") != "pending":
        return error_response(409, "CONFLICT", "Upload already completed or aborted")

    s3_upload_id = session.get("s3UploadId")
    if not s3_upload_id:
        return error_response(400, "VALIDATION_ERROR", "Session is not a multipart upload")

    s3_key = session.get("s3Key")
    if not s3_key:
        return error_response(500, "INTERNAL_ERROR", "Upload session has no S3 key")
    if body.key != s3_key:
        logger.warning(
            "Part signing requested for a key that is not the session's",
            extra={
                "upload_id": body.upload_id,
                "requested_key": body.key,
                "session_key": s3_key,
            },
        )
        return error_response(400, "VALIDATION_ERROR", "key does not match the upload session")

    presigned = generate_presigned_part_url(
        s3_key,
        s3_upload_id,
        body.part_number,
        bucket=session.get("s3Bucket"),
        region=session.get("s3Region"),
    )
    return json_response(
        {
            "url": presigned["url"],
            "headers": presigned["headers"],
            "expiresIn": PRESIGNED_URL_EXPIRY,
        }
    )


@app.post("/uploads/complete")
@tracer.capture_method
def complete_upload():
    """Complete an upload."""
    body = parse_request_body(app, CompleteUploadRequest)
    ctx = get_current_context()
    user_id = ctx.user_id

    session = get_upload_session(ASSET_UPLOADS_TABLE, body.upload_id, ctx.tenant_id)
    if not session:
        return error_response(404, "NOT_FOUND", "Upload session not found")
    if session.get("userId") != user_id:
        return error_response(403, "FORBIDDEN", "Unauthorized")
    if session.get("status") != "pending":
        return error_response(409, "CONFLICT", "Upload already completed or aborted")

    # The server-generated session key is authoritative. Reject a mismatched
    # request value rather than silently operating on a different object.
    s3_key = session.get("s3Key")
    if not s3_key:
        return error_response(500, "INTERNAL_ERROR", "Upload session has no S3 key")
    if body.s3_key != s3_key:
        logger.warning(
            "Completion requested for a key that is not the session's",
            extra={
                "upload_id": body.upload_id,
                "requested_key": body.s3_key,
                "session_key": s3_key,
            },
        )
        return error_response(400, "VALIDATION_ERROR", "s3Key does not match the upload session")

    session_is_multipart = bool(session.get("isMultipart"))
    if body.is_multipart != session_is_multipart:
        return error_response(
            400,
            "VALIDATION_ERROR",
            "isMultipart does not match the upload session",
        )

    s3_upload_id = session.get("s3UploadId")
    if session_is_multipart:
        if not body.parts:
            return error_response(400, "VALIDATION_ERROR", "Parts required for multipart upload")
        if not s3_upload_id:
            return error_response(400, "VALIDATION_ERROR", "Session is not a multipart upload")

    # Atomic terminal-state claim: pending → completing, BEFORE any S3
    # side effect but after every request-shape check (a 400 must leave the
    # session retryable). A concurrent abort (or a retried complete) that also
    # read "pending" loses this conditional write and gets a 409 instead of
    # racing S3 and leaving the session, the object and the Asset in
    # disagreement.
    try:
        update_upload_status(
            ASSET_UPLOADS_TABLE,
            body.upload_id,
            "completing",
            tenant_id=ctx.tenant_id,
            expected_status="pending",
        )
    except UploadStateConflict as exc:
        return _terminal_state_conflict(exc)

    if session_is_multipart:
        result = complete_multipart_upload(
            s3_key,
            s3_upload_id,
            body.parts,
            bucket=session.get("s3Bucket"),
            region=session.get("s3Region"),
        )
        final_etag = result["eTag"].strip('"') if result.get("eTag") else ""
    else:
        final_etag = body.e_tag or ""

    # Completion is the first point where multipart uploads have an authoritative
    # object size. Enforce the presign-time declaration against what actually
    # landed, delete an oversized object, and mark the session failed so rejection
    # is not merely cosmetic.
    obj_info = head_object(s3_key, bucket=session.get("s3Bucket"), region=session.get("s3Region"))
    if not obj_info:
        # Nothing landed: release the claim so the client can upload and retry.
        _release_claim(body.upload_id, ctx.tenant_id, from_status="completing")
        return error_response(404, "S3_NOT_FOUND", "Upload not found in S3")
    if not final_etag:
        final_etag = obj_info["eTag"]

    declared_size = int(session.get("fileSize") or 0)
    actual_size = int(obj_info.get("contentLength") or 0)
    if declared_size and actual_size > declared_size:
        logger.warning(
            "Upload exceeded its declared size — rejecting and deleting",
            extra={
                "upload_id": body.upload_id,
                "s3_key": s3_key,
                "declared_size": declared_size,
                "actual_size": actual_size,
            },
        )
        update_upload_status(
            ASSET_UPLOADS_TABLE,
            body.upload_id,
            "failed",
            tenant_id=ctx.tenant_id,
            expected_status="completing",
        )
        delete_object(s3_key, bucket=session.get("s3Bucket"), region=session.get("s3Region"))
        return error_response(
            400,
            "SIZE_MISMATCH",
            f"Uploaded object is {actual_size} bytes but {declared_size} were declared",
        )

    update_upload_status(
        ASSET_UPLOADS_TABLE,
        body.upload_id,
        "completed",
        tenant_id=ctx.tenant_id,
        expected_status="completing",
    )

    response: dict[str, Any] = {
        "s3Key": s3_key,
        "fileName": session["fileName"],
        "fileSize": actual_size or declared_size,
        "fileType": session["fileType"],
        "eTag": final_etag,
    }

    # Registration-core handoff: only the asset context registers here (source=upload).
    # Connector-targeted uploads are registered by the connector worker via S3-event
    # ingest; scratch uploads never register. This keeps exactly one registrant per
    # object. An unknown context on the session row (legacy/future data) must never
    # fail an already-completed upload — it degrades to no handoff.
    try:
        spec = get_context_spec(session.get("context"))
    except ValueError:
        logger.warning(
            "Unknown session context at completion — skipping registration handoff",
            extra={"upload_id": body.upload_id, "context": session.get("context")},
        )
        spec = None
    if spec is not None and spec.mints_asset:
        origin_tags = build_origin_tags(
            upload_id=body.upload_id,
            user_id=user_id,
            context=spec.context.value,
        )
        # Stamp provenance tags for EVERY asset-minting context:
        # for the CORE path the core captures them as source_tags; for the
        # CONNECTOR path the worker reads them to attribute CREATED_BY and to
        # carry upload_session_id into AssetCreated — without this stamp,
        # connector-targeted uploads lose attribution AND correlation.
        put_object_tags(
            s3_key,
            origin_tags,
            bucket=session.get("s3Bucket"),
            region=session.get("s3Region"),
        )
    if spec is not None and spec.registrant is Registrant.CORE and spec.mints_asset:
        asset_id, decision = register_uploaded_asset(
            session,
            tenant_id=ctx.tenant_id,
            object_tags=origin_tags,
            verified_size=actual_size or declared_size,
            verified_etag=final_etag,
        )
        if asset_id:
            response["resourceId"] = asset_id
            response["resourceUrl"] = f"/assets/{asset_id}"
            response["registrationDecision"] = decision
            # Persist the outcome so GET /uploads/{id} (the tray's polling
            # surface) reflects it after reloads — not only this response.
            update_upload_status(
                ASSET_UPLOADS_TABLE,
                body.upload_id,
                "completed",
                tenant_id=ctx.tenant_id,
                expected_status="completed",
                assetId=asset_id,
                registrationStatus="registered",
            )
        else:
            # The object is completed and tagged; registration will be reconciled
            # asynchronously. Persist pending so reloads and the
            # correlation worker see the same state the response reported.
            response["registrationStatus"] = "pending"
            update_upload_status(
                ASSET_UPLOADS_TABLE,
                body.upload_id,
                "completed",
                tenant_id=ctx.tenant_id,
                expected_status="completed",
                registrationStatus="pending",
            )

    return json_response(response)


@app.post("/uploads/abort")
@tracer.capture_method
def abort_upload():
    """Abort an upload."""
    body = parse_request_body(app, AbortUploadRequest)
    ctx = get_current_context()
    user_id = ctx.user_id

    session = get_upload_session(ASSET_UPLOADS_TABLE, body.upload_id, ctx.tenant_id)
    if not session:
        return error_response(404, "NOT_FOUND", "Upload session not found")
    if session.get("userId") != user_id:
        return error_response(403, "FORBIDDEN", "Unauthorized")
    if session.get("status") == "aborted":
        # Idempotent: the desired terminal state already holds.
        return json_response({"message": "Upload aborted"})

    # Atomic terminal-state claim: pending → aborting. Abort used to write
    # "aborted" unconditionally, so it could relabel a completed (and possibly
    # Asset-registered) upload, and a complete racing it could register an Asset
    # for a session that then read as aborted. Only the claim winner proceeds.
    try:
        update_upload_status(
            ASSET_UPLOADS_TABLE,
            body.upload_id,
            "aborting",
            tenant_id=ctx.tenant_id,
            expected_status="pending",
        )
    except UploadStateConflict as exc:
        return _terminal_state_conflict(exc)

    if session.get("isMultipart") and session.get("s3UploadId"):
        # Server-authoritative key only; never fall back to a client-supplied key.
        s3_key = session.get("s3Key")
        if s3_key:
            abort_multipart_upload(
                s3_key,
                session["s3UploadId"],
                bucket=session.get("s3Bucket"),
                region=session.get("s3Region"),
            )

    update_upload_status(
        ASSET_UPLOADS_TABLE,
        body.upload_id,
        "aborted",
        tenant_id=ctx.tenant_id,
        expected_status="aborting",
    )
    return json_response({"message": "Upload aborted"})


def _terminal_state_conflict(exc: UploadStateConflict):
    """409 for a lost terminal-state claim, naming the state that won."""
    logger.info(
        "Upload terminal-state claim lost",
        extra={"upload_id": exc.upload_id, "current_status": exc.current_status},
    )
    current = exc.current_status or "unknown"
    return error_response(
        409,
        "CONFLICT",
        f"Upload is already {current}",
        details=[{"field": "status", "value": current}],
    )


def _release_claim(upload_id: str, tenant_id: str, *, from_status: str) -> None:
    """Return a claimed session to ``pending`` so the client can retry (best effort)."""
    with contextlib.suppress(UploadStateConflict):
        update_upload_status(
            ASSET_UPLOADS_TABLE,
            upload_id,
            "pending",
            tenant_id=tenant_id,
            expected_status=from_status,
        )


def _mint_targeted_upload(
    body: PresignedUrlRequest,
    *,
    s3_key: str,
    bucket: str,
    context_name: str,
    target_type: str,
    target_id: str,
    user_id: str,
    tenant_id: str,
    region: str = "",
) -> dict[str, Any]:
    """Create the session + presign for a connector/alias-targeted upload.

    The Cedar ``upload`` grant was already enforced at the edge (declared-route
    authorization); everything here is server-authoritative: bucket + key come
    from the connector/alias resolution, never the client. No registration-core
    call happens for these on complete — the connector worker registers the
    object via S3-event ingest (one registrant per object).
    """
    upload_id = str(uuid.uuid4())
    should_multipart = body.is_multipart or body.file_size > MULTIPART_THRESHOLD

    session_kwargs = {
        "table_name": ASSET_UPLOADS_TABLE,
        "upload_id": upload_id,
        "user_id": user_id,
        "file_name": body.file_name,
        "file_size": body.file_size,
        "file_type": body.file_type,
        "s3_key": s3_key,
        "tenant_id": tenant_id,
        "context": context_name,
        "metadata": body.metadata,
        "s3_bucket": bucket,
        "target_type": target_type,
        "target_id": target_id,
        "s3_region": region,
    }

    # Location memory (best-effort — must never fail an upload).
    try:
        record_recent(
            UPLOAD_ALIASES_TABLE,
            tenant_id=tenant_id,
            user_id=user_id,
            target_type=target_type,
            target_id=target_id,
            folder=s3_key.rsplit("/", 1)[0] + "/" if "/" in s3_key else "",
        )
    except Exception:  # noqa: BLE001
        logger.warning("Failed to record recent upload location", exc_info=True)

    if should_multipart:
        s3_upload_id = create_multipart_upload(s3_key, body.file_type, bucket=bucket, region=region)
        create_upload_session(**session_kwargs, is_multipart=True, s3_upload_id=s3_upload_id)
        return {
            "uploadId": upload_id,
            "s3Key": s3_key,
            "s3UploadId": s3_upload_id,
            "isMultipart": True,
            "context": context_name,
            "expiresIn": PRESIGNED_URL_EXPIRY,
        }

    presigned = generate_presigned_put_url(
        s3_key, body.file_type, body.file_size, bucket=bucket, region=region
    )
    create_upload_session(**session_kwargs, is_multipart=False)
    return {
        "uploadId": upload_id,
        "s3Key": s3_key,
        "isMultipart": False,
        "context": context_name,
        "url": presigned["url"],
        "headers": presigned["headers"],
        "expiresIn": PRESIGNED_URL_EXPIRY_SINGLE,
    }


@app.post("/uploads/connectors/<connector_id>/presigned-url")
@tracer.capture_method
def create_connector_presigned_url(connector_id: str):
    """Presign an upload into a connector-owned bucket.

    Edge-authorized as Cedar resource ``MediaLake::Connector`` with the
    ``upload`` action (declared-route authorization) — reaching this handler
    means the caller holds a per-connector grant (or is a platform admin).
    """
    body = parse_request_body(app, PresignedUrlRequest)
    ctx = get_current_context()

    validate_asset_upload(body.file_name, body.file_type, body.file_size)
    target = get_connector_for_upload(connector_id, ctx.tenant_id)
    destination = validate_destination_prefix(body.destination_prefix, target["prefix"])
    # Land exactly at {folder}/{safeName}: connector buckets are customer-owned;
    # no synthetic uuid folders are injected into their layout.
    s3_key = f"{destination}{sanitize_filename(body.file_name)}"

    return json_response(
        _mint_targeted_upload(
            body,
            s3_key=s3_key,
            bucket=target["bucket"],
            context_name="connector",
            target_type="connector",
            target_id=connector_id,
            user_id=ctx.user_id,
            tenant_id=ctx.tenant_id,
            region=target["region"],
        )
    )


@app.post("/uploads/aliases/<alias_id>/presigned-url")
@tracer.capture_method
def create_alias_presigned_url(alias_id: str):
    """Presign an upload through an alias (the connector-hiding target).

    Edge-authorized as Cedar resource ``MediaLake::UploadAlias`` + ``upload``.
    The alias fixes the destination — the caller cannot choose a folder — and may
    narrow the accepted types / size below the asset defaults.
    """
    body = parse_request_body(app, PresignedUrlRequest)
    ctx = get_current_context()

    alias = get_alias(UPLOAD_ALIASES_TABLE, ctx.tenant_id, alias_id)
    if not alias:
        return error_response(404, "NOT_FOUND", "Upload alias not found")

    # Alias allow-lists may be stored in the frontend's glob convention
    # ("image/*"); validate_upload matches by PREFIX, so normalize the trailing
    # "*" away — otherwise "image/jpeg".startswith("image/*") is False and every
    # upload through a type-restricted alias fail-closes.
    allowed_types = tuple(
        t[:-1] if t.endswith("*") else t for t in (alias.get("allowedTypes") or ()) if t
    )
    max_size = int(alias.get("maxSize") or 0) or MAX_ASSET_SIZE
    if allowed_types:
        validate_upload(
            body.file_name,
            body.file_type,
            body.file_size,
            allowed_type_prefixes=allowed_types,
            max_size=max_size,
        )
    else:
        validate_asset_upload(body.file_name, body.file_type, body.file_size)
        if body.file_size > max_size:
            return error_response(400, "INVALID_FILE_SIZE", "File exceeds the alias size cap")

    target = get_connector_for_upload(alias["connectorId"], ctx.tenant_id)
    destination = validate_destination_prefix(alias.get("destinationPrefix"), target["prefix"])
    s3_key = f"{destination}{sanitize_filename(body.file_name)}"

    return json_response(
        _mint_targeted_upload(
            body,
            s3_key=s3_key,
            bucket=target["bucket"],
            context_name="alias",
            target_type="alias",
            target_id=alias_id,
            user_id=ctx.user_id,
            tenant_id=ctx.tenant_id,
            region=target["region"],
        )
    )


@app.get("/uploads/targets")
@tracer.capture_method
def list_upload_targets():
    """Targets the caller may upload to, by each target's access mode.

    Visibility == eligibility: the same mode and allow-lists back the edge
    authorizer, for every caller alike (no role bypasses a closed target).
    Open targets are listed for everyone (uploading also requires
    uploads:create), restricted ones only for listed users and teams, closed
    ones for nobody. Managers read and change a target's mode through
    ``/uploads/targets/{type}/{id}/access`` and list aliases at
    ``/uploads/aliases``.
    """
    ctx = get_current_context()
    if not UPLOAD_ALIASES_TABLE:
        return json_response({"targets": []})

    teams = ctx.teams or []

    aliases = list_aliases(UPLOAD_ALIASES_TABLE, ctx.tenant_id)
    alias_access = get_upload_access_many(
        UPLOAD_ALIASES_TABLE,
        tenant_id=ctx.tenant_id,
        resource_type="alias",
        resource_ids=[a["aliasId"] for a in aliases],
    )
    connectors = list_upload_connectors(ctx.tenant_id)
    connector_access = get_upload_access_many(
        UPLOAD_ALIASES_TABLE,
        tenant_id=ctx.tenant_id,
        resource_type="connector",
        resource_ids=[c["id"] for c in connectors],
    )

    targets: list[dict[str, Any]] = []
    for a in aliases:
        if may_upload(alias_access[a["aliasId"]], user_id=ctx.user_id, teams=teams):
            targets.append(
                {
                    "type": "alias",
                    "id": a["aliasId"],
                    "displayName": a.get("displayName", ""),
                    "allowedTypes": a.get("allowedTypes", []),
                }
            )
    for c in connectors:
        if may_upload(connector_access[c["id"]], user_id=ctx.user_id, teams=teams):
            targets.append({"type": "connector", "id": c["id"], "displayName": c.get("name", "")})
    return json_response({"targets": targets})


def _require_target(target_type: str, target_id: str, tenant_id: str) -> str | None:
    """Normalize ``target_type`` and check the target exists in this tenant.

    Returns the normalized type, or None for an unknown type. Raises the mapped
    ValidationError (connector) or returns via the caller's 404 (alias).
    """
    normalized = (target_type or "").lower()
    if normalized == "alias":
        return normalized if get_alias(UPLOAD_ALIASES_TABLE, tenant_id, target_id) else ""
    if normalized == "connector":
        get_connector_for_upload(target_id, tenant_id)
        return normalized
    return None


@app.get("/uploads/targets/<target_type>/<target_id>/access")
@tracer.capture_method
def get_upload_target_access(target_type: str, target_id: str):
    """A target's access mode and allow-lists (uploads.aliases:manage at the edge)."""
    ctx = get_current_context()
    normalized = _require_target(target_type, target_id, ctx.tenant_id)
    if normalized is None:
        return error_response(400, "VALIDATION_ERROR", "Unknown upload target type")
    if not normalized:
        return error_response(404, "NOT_FOUND", "Upload alias not found")
    return json_response(
        get_upload_access(
            UPLOAD_ALIASES_TABLE,
            tenant_id=ctx.tenant_id,
            resource_type=normalized,
            resource_id=target_id,
        )
    )


@app.put("/uploads/targets/<target_type>/<target_id>/access")
@tracer.capture_method
def set_upload_target_access(target_type: str, target_id: str):
    """Set a target's access mode (uploads.aliases:manage at the edge).

    ``open``: anyone holding uploads:create (the default). ``restricted``: only
    the users and teams granted on the target. ``closed``: nobody, platform
    operators included. Grants are kept across mode changes.
    """
    body = parse_request_body(app, UploadAccessRequest)
    ctx = get_current_context()
    normalized = _require_target(target_type, target_id, ctx.tenant_id)
    if normalized is None:
        return error_response(400, "VALIDATION_ERROR", "Unknown upload target type")
    if not normalized:
        return error_response(404, "NOT_FOUND", "Upload alias not found")
    set_upload_access(
        UPLOAD_ALIASES_TABLE,
        tenant_id=ctx.tenant_id,
        resource_type=normalized,
        resource_id=target_id,
        mode=body.mode,
        set_by=ctx.user_id,
    )
    return json_response({"mode": body.mode})


@app.post("/uploads/aliases")
@tracer.capture_method
def create_upload_alias():
    """Create an alias (uploads.aliases:create at the edge)."""
    body = parse_request_body(app, CreateAliasRequest)
    ctx = get_current_context()

    # The alias must point at a real, writable, in-tenant connector, and its
    # fixed destination must live inside that connector's prefix jail.
    target = get_connector_for_upload(body.connector_id, ctx.tenant_id)
    destination = validate_destination_prefix(body.destination_prefix, target["prefix"])

    item = create_alias(
        UPLOAD_ALIASES_TABLE,
        tenant_id=ctx.tenant_id,
        connector_id=body.connector_id,
        destination_prefix=destination,
        display_name=body.display_name,
        allowed_types=body.allowed_types,
        max_size=body.max_size,
        created_by=ctx.user_id,
    )
    return json_response(
        {
            "aliasId": item["aliasId"],
            "displayName": item["displayName"],
            "destinationPrefix": item["destinationPrefix"],
        }
    )


@app.get("/uploads/aliases")
@tracer.capture_method
def list_upload_aliases():
    """All tenant aliases (uploads.aliases:list at the edge — a manage surface)."""
    ctx = get_current_context()
    items = list_aliases(UPLOAD_ALIASES_TABLE, ctx.tenant_id)
    return json_response(
        {
            "aliases": [
                {
                    "aliasId": a["aliasId"],
                    "displayName": a.get("displayName", ""),
                    "connectorId": a.get("connectorId", ""),
                    "destinationPrefix": a.get("destinationPrefix", ""),
                    "allowedTypes": a.get("allowedTypes", []),
                }
                for a in items
            ]
        }
    )


@app.get("/uploads/aliases/<alias_id>")
@tracer.capture_method
def get_upload_alias(alias_id: str):
    ctx = get_current_context()
    item = get_alias(UPLOAD_ALIASES_TABLE, ctx.tenant_id, alias_id)
    if not item:
        return error_response(404, "NOT_FOUND", "Upload alias not found")
    return json_response(
        {
            "aliasId": item["aliasId"],
            "displayName": item.get("displayName", ""),
            "connectorId": item.get("connectorId", ""),
            "destinationPrefix": item.get("destinationPrefix", ""),
            "allowedTypes": item.get("allowedTypes", []),
            "maxSize": item.get("maxSize"),
        }
    )


@app.delete("/uploads/aliases/<alias_id>")
@tracer.capture_method
def delete_upload_alias(alias_id: str):
    ctx = get_current_context()
    existing = get_alias(UPLOAD_ALIASES_TABLE, ctx.tenant_id, alias_id)
    if not existing:
        return error_response(404, "NOT_FOUND", "Upload alias not found")
    # Refused BEFORE the revocation below. The revocation is deliberately ordered
    # first for user aliases so a deleted alias can never remain authorizable, but
    # a refusal AFTER it would strip the grants and leave the system alias present
    # and unusable — worse than either outcome on its own.
    if existing.get("system"):
        return error_response(
            409,
            "SYSTEM_ALIAS_PROTECTED",
            "This upload destination is provisioned by the platform and cannot be deleted",
        )
    # Revoke every grant (which also empties the authorizer-facing allow-list
    # via the set deltas) BEFORE deleting the alias record, so a deleted alias
    # can never remain an authorizable upload target.
    allowed = resolve_allowed_principals(
        UPLOAD_ALIASES_TABLE,
        tenant_id=ctx.tenant_id,
        resource_type="alias",
        resource_id=alias_id,
    )
    for principal_type, principals in (("user", allowed["users"]), ("team", allowed["teams"])):
        for principal_id in principals:
            revoke_upload(
                UPLOAD_ALIASES_TABLE,
                tenant_id=ctx.tenant_id,
                resource_type="alias",
                resource_id=alias_id,
                principal_type=principal_type,
                principal_id=principal_id,
            )
    delete_alias(UPLOAD_ALIASES_TABLE, ctx.tenant_id, alias_id)
    # The access row (mode + emptied allow-lists) goes with the alias. Without
    # it the authorizer treats the id as an open target; the alias read above
    # then 404s any upload to it.
    delete_upload_access(
        UPLOAD_ALIASES_TABLE, tenant_id=ctx.tenant_id, resource_type="alias", resource_id=alias_id
    )
    return json_response({"message": "Alias deleted"})


@app.post("/uploads/targets/<target_type>/<target_id>/grants")
@tracer.capture_method
def grant_upload_access(target_type: str, target_id: str):
    """Grant a user/team upload access to a connector/alias
    (uploads.aliases:manage at the edge). Also refreshes the ALLOWLIST row the
    edge authorizer evaluates."""
    body = parse_request_body(app, UploadGrantRequest)
    ctx = get_current_context()
    # Validate the target exists in THIS tenant before writing a grant:
    # otherwise a typo'd id mints a dangling grant + allow-list
    # row. Alias -> tenant-scoped read; connector -> tenant-compared lookup
    # (raises the mapped ValidationError codes on miss/unwritable).
    # Normalize once, the same way grants._norm_resource does, so a case
    # variant ("Alias") cannot skip the existence check and write a grant for a
    # target that was never validated.
    normalized_target = (target_type or "").lower()
    if normalized_target == "alias":
        if not get_alias(UPLOAD_ALIASES_TABLE, ctx.tenant_id, target_id):
            return error_response(404, "NOT_FOUND", "Upload alias not found")
    elif normalized_target == "connector":
        get_connector_for_upload(target_id, ctx.tenant_id)
    try:
        grant_upload(
            UPLOAD_ALIASES_TABLE,
            tenant_id=ctx.tenant_id,
            resource_type=normalized_target,
            resource_id=target_id,
            principal_type=body.principal_type,
            principal_id=body.principal_id,
            granted_by=ctx.user_id,
        )
    except ValueError as exc:
        return error_response(400, "VALIDATION_ERROR", str(exc))
    return json_response({"message": "Grant added"})


@app.delete("/uploads/targets/<target_type>/<target_id>/grants")
@tracer.capture_method
def revoke_upload_access(target_type: str, target_id: str):
    body = parse_request_body(app, UploadGrantRequest)
    ctx = get_current_context()
    try:
        revoke_upload(
            UPLOAD_ALIASES_TABLE,
            tenant_id=ctx.tenant_id,
            resource_type=target_type,
            resource_id=target_id,
            principal_type=body.principal_type,
            principal_id=body.principal_id,
        )
    except ValueError as exc:
        return error_response(400, "VALIDATION_ERROR", str(exc))
    return json_response({"message": "Grant removed"})


@app.get("/uploads/locations")
@tracer.capture_method
def get_upload_locations():
    """The caller's upload location memory: recent (top 3) + favorites."""
    ctx = get_current_context()
    if not UPLOAD_ALIASES_TABLE:
        return json_response({"recent": [], "favorites": []})
    return json_response(
        {
            "recent": list_recent(
                UPLOAD_ALIASES_TABLE, tenant_id=ctx.tenant_id, user_id=ctx.user_id
            ),
            "favorites": list_favorites(
                UPLOAD_ALIASES_TABLE, tenant_id=ctx.tenant_id, user_id=ctx.user_id
            ),
        }
    )


@app.post("/uploads/locations/favorites")
@tracer.capture_method
def add_upload_favorite():
    body = parse_request_body(app, FavoriteLocationRequest)
    ctx = get_current_context()
    if not UPLOAD_ALIASES_TABLE:
        # Same degradation as get_upload_locations rather than a 500 from
        # Table("") deep in the repository.
        return json_response({"message": "Location memory unavailable"})
    add_favorite(
        UPLOAD_ALIASES_TABLE,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        target_type=body.target_type,
        target_id=body.target_id,
        folder=body.folder or "",
        display_name=body.display_name or "",
    )
    return json_response({"message": "Favorite added"})


@app.delete("/uploads/locations/favorites")
@tracer.capture_method
def remove_upload_favorite():
    body = parse_request_body(app, FavoriteLocationRequest)
    ctx = get_current_context()
    if not UPLOAD_ALIASES_TABLE:
        return json_response({"message": "Location memory unavailable"})
    remove_favorite(
        UPLOAD_ALIASES_TABLE,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        target_type=body.target_type,
        target_id=body.target_id,
        folder=body.folder or "",
    )
    return json_response({"message": "Favorite removed"})


@app.get("/uploads")
@tracer.capture_method
def list_uploads():
    """The caller's upload sessions, newest first (the tray's recovery surface).

    Served by the userId-createdAt-index GSI; results are additionally fenced to
    the caller's tenant (the GSI is user-keyed, but belt-and-braces against a
    reused user id across tenants).
    """
    ctx = get_current_context()
    sessions = list_upload_sessions(ASSET_UPLOADS_TABLE, ctx.user_id, ctx.tenant_id)
    return json_response({"uploads": [_session_view(s) for s in sessions]})


@app.get("/uploads/<upload_id>")
@tracer.capture_method
def get_upload(upload_id: str):
    """One upload session (ownership-fenced) — closes read half.

    Carries assetId + registrationStatus once the correlation worker has mapped
    the AssetCreated event back to this session, so a reloaded page (or the
    tray) can recover both transfer state and the resulting resource link.
    """
    ctx = get_current_context()
    session = get_upload_session(ASSET_UPLOADS_TABLE, upload_id, ctx.tenant_id)
    if not session:
        return error_response(404, "NOT_FOUND", "Upload session not found")
    if session.get("userId") != ctx.user_id:
        return error_response(403, "FORBIDDEN", "Unauthorized")
    return json_response(_session_view(session))


def _session_view(session: dict[str, Any]) -> dict[str, Any]:
    """The client-facing session projection (no internal keys)."""
    view = {
        "uploadId": session.get("uploadId", ""),
        "fileName": session.get("fileName", ""),
        "fileSize": session.get("fileSize"),
        "fileType": session.get("fileType", ""),
        "status": session.get("status", ""),
        "context": session.get("context", "asset"),
        "createdAt": session.get("createdAt", ""),
    }
    if session.get("assetId"):
        view["resourceId"] = session["assetId"]
        view["resourceUrl"] = f"/assets/{session['assetId']}"
    if session.get("registrationStatus"):
        view["registrationStatus"] = session["registrationStatus"]
    if session.get("targetType"):
        view["targetType"] = session["targetType"]
        view["targetId"] = session.get("targetId", "")
    return view


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for the Uploads API."""
    return app.resolve(event, context)
