"""PATCH /assets/<asset_id>/classification — correct an asset's mediaType.

Ingest classification is a best guess: the connector derives ``mediaType`` from
magic bytes with a filename-extension fallback, so an extensionless object, an
octet-stream upload or a mislabelled file can land as ``other`` and match no
pipeline at all. Until now that was terminal — ``asset_type`` was written once at
registration and there was no way to correct it, only a *representation*-level
reclassify (purposes/technical).

This route closes that gap so a pipeline can render an unknown asset, judge what it
actually is, and write the verdict back (see the ``asset-reclassify`` node).

Two things make it more than a DynamoDB write:

* ``asset_type`` is an OpenSearch filter and facet, so the change must emit an
  event. The asset index rule matches every ``media-lake.assets`` event, and the
  index worker re-reads the asset tree from DynamoDB, so publishing
  ``AssetReclassified`` is what makes search consistent again.
* The write is conditional on ``updated_at`` so two concurrent reclassifications
  cannot silently clobber each other.

Only the closed ``mediaType`` axis is settable. The open ``format`` axis lives on
the Representation/Component and is owned by the representation route.
"""

import os

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.events import AssetReclassified
from domain.models import ReclassifyAssetRequest
from handler import app, tracer
from infra.repositories import AssetRepository

from shared_utilities import error_response, get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.time_utils import utc_iso

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


@app.patch("/assets/<asset_id>/classification")
@tracer.capture_method
def reclassify_asset(asset_id: str):
    """Correct the asset's closed mediaType and reproject the read model."""
    ctx = get_current_context()
    body = parse_request_body(app, ReclassifyAssetRequest)

    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    before = str(core.get("asset_type") or "")
    after = body.media_type.value

    if before == after:
        # Idempotent: a pipeline re-run must not emit a spurious reclassification
        # event (which would cost a pointless reindex on every retry).
        return json_response(
            data={
                "assetId": asset_id,
                "mediaType": after,
                "previousMediaType": before,
                "changed": False,
            }
        )

    if body.only_if is not None:
        allowed = {media_type.value for media_type in body.only_if}
        if before not in allowed:
            # Guarded no-op rather than an error: a triage pipeline running across
            # a whole library should skip assets that are already classified, not
            # fail on them.
            return json_response(
                data={
                    "assetId": asset_id,
                    "mediaType": before,
                    "previousMediaType": before,
                    "changed": False,
                    "skipped": True,
                    "skippedReason": (
                        f"current mediaType {before!r} is not in the allowed set {sorted(allowed)}"
                    ),
                }
            )

    try:
        updated = _repository.update_meta_core(
            ctx.tenant_id,
            asset_id,
            {
                "asset_type": after,
                "updated_by": ctx.user_id,
                "updated_at": utc_iso(),
            },
            expected_updated_at=core.get("updated_at"),
        )
    except ValueError:
        return error_response(
            status_code=409,
            code="CONFLICT",
            message="Asset was modified by another request",
        )

    publish_event(
        AssetReclassified(
            asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            before=before,
            after=after,
            reason=body.reason or "",
            confidence=body.confidence,
            reclassified_by=ctx.user_id,
        )
    )

    return json_response(
        data={
            "assetId": asset_id,
            "mediaType": updated.get("asset_type", after),
            "previousMediaType": before,
            "changed": True,
            "reason": body.reason,
            "confidence": body.confidence,
        }
    )
