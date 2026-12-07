"""GET /assets/by-checksum — content dedup lookup by CRC64NVME (GSI1 HASH#)."""

import os

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from handler import app, tracer
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, json_response

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


@app.get("/assets/by-checksum")
@tracer.capture_method
def lookup_by_checksum():
    """Resolve a content hash to {assetId, representationId, componentId}.

    Query: ``?algorithm=CRC64NVME&value=...`` (CRC64NVME is the only algorithm).
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    algorithm = params.get("algorithm")
    value = params.get("value")
    if not algorithm or not value:
        raise BadRequestError("Missing required query parameters: algorithm and value")

    items = _repository.find_components_by_hash(ctx.tenant_id, algorithm, value)
    if not items:
        raise NotFoundError("No asset with this checksum")

    item = items[0]
    asset_id = item["PK"].split("#ASSET#", 1)[1]
    return json_response(
        data={
            "assetId": asset_id,
            "representationId": item.get("representation_id"),
            "componentId": item.get("component_id"),
        }
    )
