"""GET /settings/regions/{satelliteId}/health and GET /settings/regions/health.

Satellite health check endpoints.
"""

import os

from handler import app, tracer
from satellite_owner import satellite_owner
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from domain.satellite_models import SatelliteStatus
from infra.satellite_repository import SatelliteRepository
from shared_utilities import get_current_context, json_response
from shared_utilities.health import (
    HealthBand,
    HealthSubject,
    resolve_band,
    resolve_lifecycle,
    rollup_subjects,
)

logger = Logger(child=True)
metrics = Metrics()

_repository = SatelliteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))

# Statuses considered "active" for aggregate health
_ACTIVE_STATUSES = frozenset(
    {
        SatelliteStatus.ACTIVE.value,
        SatelliteStatus.DEGRADED.value,
    }
)


#: Recorded satellite statuses that are health claims rather than lifecycle states.
#: Everything else in ``SatelliteStatus`` describes where the satellite is in its
#: lifecycle, which :func:`resolve_lifecycle` handles.
_STATUS_BANDS = {
    SatelliteStatus.ACTIVE.value: HealthBand.HEALTHY,
    SatelliteStatus.DEGRADED.value: HealthBand.DEGRADED,
    SatelliteStatus.FAILED.value: HealthBand.ERROR,
}


def _build_satellite_health(satellite) -> dict:
    """Report a satellite's recorded band and lifecycle.

    This used to publish three named probe results — ``lambdaInvocation``,
    ``eventBridgeForwarding``, ``s3Access`` — none of which were ever executed. All
    three were the persisted ``status`` field restated, and a ``degraded`` satellite
    reported EventBridge as the specific failing probe purely so that the shape had
    one ``false`` in it. An operator reading "EventBridge forwarding: failing" would
    have gone looking for a rule that was never checked.

    So the probes are gone and what remains is what is actually known: the status the
    satellite last recorded, projected onto the canonical band and lifecycle. A status
    that is neither a health claim nor a recognised lifecycle state resolves to
    ``unknown`` rather than to either extreme.

    Real cross-account probes belong in the satellite manager, which can reach into
    the remote account; this read path cannot, and pretending otherwise is what made
    the old shape a lie. Until they exist, the EMF health gauge is the honest carrier
    for a measured satellite signal.
    """
    status = str(satellite.get("status", ""))
    band = _STATUS_BANDS.get(status, HealthBand.UNKNOWN)

    return {
        "satelliteId": satellite.get("satellite_id", ""),
        "region": satellite.get("region", ""),
        "accountId": satellite.get("account_id", ""),
        "status": status,
        "band": band.value,
        "lifecycle": resolve_lifecycle(status).value,
    }


@app.get("/config/settings/regions/<satellite_id>/health")
@tracer.capture_method
def get_satellite_health(satellite_id: str):
    """Return the recorded health band and lifecycle for one satellite."""
    metrics.add_metric(name="GetSatelliteHealth", unit=MetricUnit.Count, value=1)

    ctx = get_current_context()
    tenant_id = satellite_owner(ctx, app)

    satellite = _repository.get_satellite_by_id(tenant_id, satellite_id)
    if not satellite:
        raise NotFoundError(f"Satellite '{satellite_id}' not found")

    health = _build_satellite_health(satellite)

    logger.info(
        "Retrieved satellite health",
        extra={
            "tenant_id": tenant_id,
            "satellite_id": satellite_id,
            "band": health["band"],
        },
    )

    return json_response(data=health)


@app.get("/config/settings/regions/health")
@tracer.capture_method
def get_aggregate_health():
    """Return the rolled-up band across all active satellites, plus per-band counts.

    The rollup is worst-rank-wins over the canonical bands, and it EXCLUDES satellites
    whose lifecycle says health does not apply — a provisioning or decommissioning
    satellite must not colour the fleet. The shape this replaces reported only
    ``healthy`` and ``degraded`` counts, computed as ``degraded = total - healthy``, so
    a failed satellite and a satellite nobody had heard from were indistinguishable and
    both landed in the same bucket.
    """
    metrics.add_metric(name="GetAggregateHealth", unit=MetricUnit.Count, value=1)

    ctx = get_current_context()
    tenant_id = satellite_owner(ctx, app)

    all_satellites = _repository.list_satellites_by_tenant(tenant_id)

    # Only include satellites in active-ish statuses. The repository returns
    # plain dicts with snake_case business keys.
    active_satellites = [s for s in all_satellites if str(s.get("status", "")) in _ACTIVE_STATUSES]

    health_list = [_build_satellite_health(s) for s in active_satellites]

    counts = {band.value: 0 for band in HealthBand}
    for entry in health_list:
        counts[entry["band"]] += 1

    rolled_up = rollup_subjects(
        HealthSubject(
            id=entry["satelliteId"],
            band=resolve_band(entry["band"]),
            lifecycle=resolve_lifecycle(entry["lifecycle"]),
        )
        for entry in health_list
    )

    summary = {
        "totalActive": len(health_list),
        "band": rolled_up.value,
        "counts": counts,
        "satellites": health_list,
    }

    logger.info(
        "Retrieved aggregate health",
        extra={
            "tenant_id": tenant_id,
            "total_active": len(health_list),
            "band": rolled_up.value,
            "counts": counts,
        },
    )

    return json_response(data=summary)
