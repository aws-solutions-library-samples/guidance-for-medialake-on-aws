"""GET /settings/regions — List primary region + all satellite regions for the tenant."""

import os

from handler import app, tracer
from satellite_owner import satellite_owner
from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from models import SatelliteResponse
from infra.satellite_repository import SatelliteRepository
from shared_utilities import get_current_context, json_response

logger = Logger(child=True)
metrics = Metrics()

_repository = SatelliteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))


def _get_primary_region() -> str:
    """Return the primary region from environment variables."""
    return (
        os.environ.get("PRIMARY_REGION")
        or os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
    )


@app.get("/config/settings/regions")
@tracer.capture_method
def list_regions():
    """List all regions: primary region + satellite regions for the tenant."""
    metrics.add_metric(name="ListRegions", unit=MetricUnit.Count, value=1)

    ctx = get_current_context()
    tenant_id = satellite_owner(ctx, app)
    primary_region = _get_primary_region()

    # Build primary region entry
    primary_entry = {
        "type": "primary",
        "region": primary_region,
        "status": "active",
    }

    # Fetch all satellite regions for the tenant
    satellites = _repository.list_satellites_by_tenant(tenant_id)

    # Convert domain models to response dicts
    satellite_dicts = []
    for sat in satellites:
        sat_resp = SatelliteResponse.from_domain(sat).model_dump(mode="json", by_alias=True)
        # Map satelliteId to id for frontend compatibility
        if "satelliteId" in sat_resp and "id" not in sat_resp:
            sat_resp["id"] = sat_resp["satelliteId"]
        satellite_dicts.append(sat_resp)

    regions = [primary_entry, *satellite_dicts]

    logger.info(
        "Listed regions",
        extra={
            "tenant_id": tenant_id,
            "satellite_count": len(satellites),
        },
    )

    return json_response(data=regions)
