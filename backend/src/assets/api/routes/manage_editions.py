"""Asset editions — optional pin-sets of representation versions.

POST /assets/<asset_id>/editions
GET  /assets/<asset_id>/editions
GET  /assets/<asset_id>/editions/<n>
"""

import os

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.edition_service import create_edition
from domain.events import AssetEditionCreated
from domain.models import CreateEditionRequest
from handler import app, tracer
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


@app.post("/assets/<asset_id>/editions")
@tracer.capture_method
def create_asset_edition(asset_id: str):
    """Cut an edition pinning a coherent set of representation versions."""
    ctx = get_current_context()
    body = parse_request_body(app, CreateEditionRequest)

    if _repository.find_meta_core(ctx.tenant_id, asset_id) is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    try:
        edition = create_edition(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            representation_versions=body.representation_versions,
            label=body.label,
            user_id=ctx.user_id,
        )
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc

    publish_event(
        AssetEditionCreated(
            asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            edition_number=edition["edition_number"],
            label=edition.get("label") or "",
            representation_versions=edition["representation_versions"],
            created_by=ctx.user_id,
        )
    )

    return json_response(data=edition, status_code=201)


@app.get("/assets/<asset_id>/editions")
@tracer.capture_method
def list_asset_editions(asset_id: str):
    """List an asset's editions."""
    ctx = get_current_context()
    editions = _repository.list_editions(ctx.tenant_id, asset_id)
    return json_response(data={"editions": editions})


@app.get("/assets/<asset_id>/editions/<n>")
@tracer.capture_method
def get_asset_edition(asset_id: str, n: str):
    """Return one edition pin-set."""
    ctx = get_current_context()
    edition = _repository.get_edition(ctx.tenant_id, asset_id, int(n))
    if edition is None:
        raise NotFoundError(f"Edition {n} not found for asset {asset_id}")
    return json_response(data=edition)
