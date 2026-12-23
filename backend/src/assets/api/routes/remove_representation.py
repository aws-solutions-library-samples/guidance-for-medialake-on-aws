"""Remove one representation, for good — ``POST /assets/<id>/representations/<rep_id>/remove``.

Body ``{"expectedRev": int, "reason"?: str}``. 200 answers
``{"assetId", "representationId", "rev"}``: the representation's catalog rows are deleted,
the asset's ``rev`` moved, ``RepresentationRemoved`` published. The managed files only it named are
deleted shortly after, not in this call: the commit writes a removal record that lists them,
and the trash purge worker deletes what it lists (retried, then a dead-letter queue with an
alarm). Nothing restores it.

Refusals change nothing:

* 409 ``REPRESENTATION_NOT_REMOVABLE`` with ``details.reason`` ``source_original`` (a
  ``source/original``), ``connector_storage`` (a file sits in a connector's own storage) or
  ``asset_state`` (the asset is trashed, purging or archived);
* 409 ``INVALID_STATE`` with ``details.state: held`` (the asset is under a hold, as a link
  of an asset under a hold answers);
* 409 ``REVISION_CONFLICT`` (a stale ``expectedRev``; a missing one is 400);
* 404 for an unknown asset, an unknown representation, another asset's representation id
  and a representation already removed.

Gated on ``assets.representations:remove`` by the custom authorizer. Every read and write
is keyed by ``ctx.tenant_id``.
"""

from __future__ import annotations

import os

from botocore.exceptions import ClientError
from domain.lifecycle import RevisionConflict
from domain.representation_removal import (
    AssetHeld,
    RepresentationNotFound,
    RepresentationNotRemovable,
    remove_representation,
)
from domain.services import AssetNotFoundForTrash
from handler import app, tracer
from infra.event_outbox import publish_committed
from infra.repositories import AssetRepository
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import MediaLakeError, NotFoundError
from shared_utilities.models import BaseRequest

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

CODE_NOT_REMOVABLE = "REPRESENTATION_NOT_REMOVABLE"


class RemoveRepresentationRequest(BaseRequest):
    """Body of ``POST /assets/<id>/representations/<rep_id>/remove``."""

    expected_rev: int = Field(ge=0)
    reason: str | None = Field(default=None, max_length=500)


@app.post("/assets/<asset_id>/representations/<rep_id>/remove")
@tracer.capture_method
def remove_representation_route(asset_id: str, rep_id: str):
    """Delete one representation of an asset for good."""
    ctx = get_current_context()
    body = parse_request_body(app, RemoveRepresentationRequest)
    try:
        result = remove_representation(
            _repository,
            ctx.tenant_id,
            asset_id,
            rep_id,
            ctx.user_id,
            expected_rev=body.expected_rev,
            reason=body.reason,
        )
    except (AssetNotFoundForTrash, RepresentationNotFound) as exc:
        raise NotFoundError(str(exc)) from exc
    except RevisionConflict as exc:
        raise MediaLakeError(
            str(exc),
            error_code="REVISION_CONFLICT",
            status_code=409,
            details={"assetId": asset_id, "expectedRev": exc.expected_rev},
        ) from exc
    except RepresentationNotRemovable as exc:
        details = {"assetId": asset_id, "representationId": rep_id, "reason": exc.reason}
        if exc.state:
            details["state"] = exc.state
        raise MediaLakeError(
            str(exc), error_code=CODE_NOT_REMOVABLE, status_code=409, details=details
        ) from exc
    except AssetHeld as exc:
        raise MediaLakeError(
            str(exc),
            error_code="INVALID_STATE",
            status_code=409,
            details={"assetId": asset_id, "state": "held"},
        ) from exc
    except ClientError as exc:
        # A concurrent removal of the same id deleted its META row first.
        if _repository.get_representation(ctx.tenant_id, asset_id, rep_id) is None:
            raise NotFoundError(f"Representation {rep_id} not found on asset {asset_id}") from exc
        raise
    publish_committed(result)
    return json_response(
        data={
            "assetId": asset_id,
            "representationId": rep_id,
            "rev": int(result.core.get("rev") or 0),
        }
    )
