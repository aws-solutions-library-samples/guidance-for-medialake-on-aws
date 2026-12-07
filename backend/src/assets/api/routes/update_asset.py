"""PATCH /assets/<asset_id> — rename an asset.

Body ``{title, expectedRev}``. Description and tags are ``descriptive.base``
metadata (``PATCH /assets/<asset_id>/base``). Allowed only while the asset is
``active``; bumps ``rev``. Lifecycle changes are explicit commands
(``manage_lifecycle``), holds have their own routes, and sensitivity is gone, so
this route no longer accepts ``status``, ``legalHold`` or ``sensitivity``.

``lastVerifiedAt`` (connector reconciliation of an unchanged object) is a storage
fact, not an edit: it is accepted alone, without ``expectedRev``, from a service
caller, and does not bump ``rev``.
"""

import os

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.lifecycle import LifecycleRefused, RevisionConflict, lifecycle_view
from domain.models import UpdateAssetRequest
from domain.services import AssetNotFoundForTrash, rename_asset
from handler import app, tracer
from infra.event_outbox import publish_committed
from infra.repositories import AssetRepository
from routes.manage_lifecycle import lifecycle_error

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.time_utils import utc_iso

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


def _verify_only(ctx, asset_id: str, last_verified_at: str):
    if getattr(ctx, "principal_type", "user") != "service":
        raise ForbiddenError("lastVerifiedAt is set by connector reconciliation only")
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    updated = _repository.update_meta_core(
        ctx.tenant_id, asset_id, {"last_verified_at": last_verified_at, "updated_at": utc_iso()}
    )
    return json_response(
        data={"assetId": asset_id, "lastVerifiedAt": updated.get("last_verified_at")}
    )


@app.patch("/assets/<asset_id>")
@tracer.capture_method
def update_asset(asset_id: str):
    """Rename an asset; or record a connector verification."""
    ctx = get_current_context()
    body = parse_request_body(app, UpdateAssetRequest)

    if body.title is None and body.last_verified_at is not None:
        return _verify_only(ctx, asset_id, body.last_verified_at)
    if body.title is None:
        raise BadRequestError("Nothing to update: send title")
    if body.expected_rev is None:
        raise BadRequestError("expectedRev is required")

    try:
        result = rename_asset(
            _repository,
            ctx.tenant_id,
            asset_id,
            ctx.user_id,
            expected_rev=body.expected_rev,
            title=body.title,
        )
    except AssetNotFoundForTrash as exc:
        raise NotFoundError(str(exc)) from exc
    except (RevisionConflict, LifecycleRefused) as exc:
        raise lifecycle_error(exc, asset_id) from exc

    publish_committed(result)
    core = result.core
    return json_response(
        data={
            "assetId": asset_id,
            "title": core.get("title"),
            "status": core.get("status"),
            **lifecycle_view(core),
        }
    )
