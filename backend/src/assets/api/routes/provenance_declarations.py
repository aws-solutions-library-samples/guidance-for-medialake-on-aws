"""PUT /assets/provenance-declarations — a writer declares the stamp for bytes it is about to land.

See :mod:`domain.provenance_declarations` for why this exists. Service principals
only (the Models service today): a person cannot declare that a model made
something. Idempotent per (tenant, storage URI) — a retried save overwrites its
own declaration.

Body::

    {
      "storageUri": "s3://<intake-bucket>/<key>",
      "producedBy": {
        "savedBy": "<user id>",
        "contributions": [<generationContribution>],
        "derivedFrom": [{"kind": "asset", "id": "<asset id>"}]
      },
      "intent": {"intent": "version_of", "assetId": "...", "representationId": "..."}
    }

``intent`` (optional) is what the write means: a ``version_of`` intent
makes the registration of that URI the next version of the named representation.
It replaces the ``medialake-version-of`` object tag, which is no longer read.
"""

import os

from aws_lambda_powertools.event_handler.exceptions import (
    BadRequestError,
    ForbiddenError,
)
from domain.provenance_declarations import (
    DECLARATION_TTL_SECONDS,
    DeclarationRejected,
    build_declared_stamp,
    validate_intent,
)
from handler import app, logger, tracer
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, json_response, utc_iso

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

#: A storage URI is the registration key; bound it so a declaration cannot be a payload.
_MAX_URI_CHARS = 2048


@app.put("/assets/provenance-declarations")
@tracer.capture_method
def declare_provenance():
    """Record a writer's provenance stamp for a storage URI (201)."""
    ctx = get_current_context()
    if ctx.principal_type != "service":
        raise ForbiddenError("only a platform service may declare provenance")
    body = app.current_event.json_body or {}
    if not isinstance(body, dict):
        raise BadRequestError("body must be a JSON object")
    storage_uri = body.get("storageUri")
    if (
        not isinstance(storage_uri, str)
        or not storage_uri.startswith("s3://")
        or len(storage_uri) > _MAX_URI_CHARS
    ):
        raise BadRequestError("storageUri must be an s3:// URI")

    def _asset_exists(asset_id: str) -> bool:
        # Tenant-scoped: a source the declaring tenant does not own is dropped,
        # so provenance can never point across tenants.
        return _repository.find_meta_core(ctx.tenant_id, asset_id) is not None

    try:
        stamp = build_declared_stamp(
            declarer=ctx.principal_id,
            produced_by=body.get("producedBy"),
            written_at=utc_iso(),
            asset_exists=_asset_exists,
        )
        intent = validate_intent(body.get("intent"), asset_exists=_asset_exists)
    except DeclarationRejected as exc:
        if "may not declare" in str(exc):
            raise ForbiddenError(str(exc)) from exc
        raise BadRequestError(str(exc)) from exc

    _repository.put_provenance_declaration(
        ctx.tenant_id,
        storage_uri,
        stamp=stamp,
        declared_by=ctx.principal_id,
        ttl_seconds=DECLARATION_TTL_SECONDS,
        intent=intent,
    )
    logger.info(
        "Provenance declared",
        extra={
            "storage_uri": storage_uri,
            "declared_by": ctx.principal_id,
            "contributions": len(stamp["contributions"]),
            "derived_from": len(stamp["derivedFrom"]),
        },
    )
    return json_response(
        data={
            "storageUri": storage_uri,
            "origin": stamp["origin"],
            "intent": intent,
            "expiresInSeconds": DECLARATION_TTL_SECONDS,
        },
        status_code=201,
    )
