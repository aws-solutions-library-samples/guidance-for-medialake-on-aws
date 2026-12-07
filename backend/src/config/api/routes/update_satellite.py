"""PATCH /settings/regions/{satelliteId} — Update satellite display fields."""

import os

from handler import app, tracer
from satellite_owner import satellite_owner
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from models import SatelliteResponse
from infra.satellite_repository import SatelliteRepository
from pydantic import Field, model_validator

from shared_utilities.models import BaseRequest
from shared_utilities import get_current_context, json_response, parse_request_body

logger = Logger(child=True)
metrics = Metrics()

_repository = SatelliteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))


# ---------------------------------------------------------------------------
# Request model
# ---------------------------------------------------------------------------


class UpdateSatelliteRequest(BaseRequest):
    """Request body for PATCH /settings/regions/{satelliteId}.

    At least one field must be provided.
    """

    model_config = {"populate_by_name": True}

    display_name: str | None = Field(default=None, alias="displayName", max_length=255)
    description: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def check_at_least_one_field(self) -> "UpdateSatelliteRequest":
        if self.display_name is None and self.description is None:
            raise ValueError("At least one of display_name or description must be provided")
        return self


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------


@app.patch("/config/settings/regions/<satellite_id>")
@tracer.capture_method
def update_satellite(satellite_id: str):
    """Update displayName and/or description for a satellite."""
    metrics.add_metric(name="UpdateSatellite", unit=MetricUnit.Count, value=1)

    ctx = get_current_context()
    tenant_id = satellite_owner(ctx, app)
    body = parse_request_body(app, UpdateSatelliteRequest)

    # Look up satellite by ID
    satellite = _repository.get_satellite_by_id(tenant_id, satellite_id)
    if not satellite:
        raise NotFoundError(f"Satellite '{satellite_id}' not found")

    # Build update dict with only provided fields (snake_case for the repository)
    updates: dict[str, str] = {}
    if body.display_name is not None:
        updates["display_name"] = body.display_name
    if body.description is not None:
        updates["description"] = body.description

    # Apply partial update (satellite is a snake_case dict from the repo)
    updated = _repository.update_satellite(
        tenant_id=tenant_id,
        region=satellite["region"],
        account_id=satellite["account_id"],
        updates=updates,
    )

    logger.info(
        "Updated satellite",
        extra={
            "tenant_id": tenant_id,
            "satellite_id": satellite_id,
            "updated_fields": list(updates.keys()),
        },
    )

    return json_response(
        data=SatelliteResponse.from_domain(updated).model_dump(mode="json", by_alias=True)
    )
