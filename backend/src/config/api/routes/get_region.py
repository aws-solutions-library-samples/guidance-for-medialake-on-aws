"""GET /settings/regions/{satelliteId} — Get satellite region details."""

import os

from handler import app, tracer
from satellite_owner import satellite_owner
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from models import SatelliteResponse
from infra.satellite_repository import SatelliteRepository
from shared_utilities import get_current_context, json_response

logger = Logger(child=True)
metrics = Metrics()

_repository = SatelliteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))


@app.get("/config/settings/regions/<satellite_id>")
@tracer.capture_method
def get_region(satellite_id: str):
    """Return full SatelliteRecord details for a given satellite ID."""
    metrics.add_metric(name="GetRegion", unit=MetricUnit.Count, value=1)

    ctx = get_current_context()
    tenant_id = satellite_owner(ctx, app)

    satellite = _repository.get_satellite_by_id(tenant_id, satellite_id)
    if not satellite:
        raise NotFoundError(f"Satellite '{satellite_id}' not found")

    logger.info(
        "Retrieved satellite details",
        extra={
            "tenant_id": tenant_id,
            "satellite_id": satellite_id,
        },
    )

    return json_response(
        data=SatelliteResponse.from_domain(satellite).model_dump(mode="json", by_alias=True)
    )
