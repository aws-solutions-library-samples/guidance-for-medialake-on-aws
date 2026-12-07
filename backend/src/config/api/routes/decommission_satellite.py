"""DELETE /settings/regions/{satelliteId} — Decommission a satellite region."""

import json
import os
import uuid

import boto3
from handler import app, tracer
from satellite_owner import satellite_owner
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from domain.satellite_models import SatelliteStatus
from infra.model_location_guard import ModelLocationAttachedError, assert_no_model_location
from infra.satellite_repository import SatelliteRepository
from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import MediaLakeError

logger = Logger(child=True)
metrics = Metrics()

_repository = SatelliteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))

SATELLITE_MANAGER_STATE_MACHINE_ARN = os.environ.get("SATELLITE_MANAGER_STATE_MACHINE_ARN", "")


@app.delete("/config/settings/regions/<satellite_id>")
@tracer.capture_method
def decommission_satellite(satellite_id: str):
    """Decommission a satellite region by starting a DECOMMISSION execution."""
    metrics.add_metric(name="DecommissionSatellite", unit=MetricUnit.Count, value=1)

    ctx = get_current_context()
    tenant_id = satellite_owner(ctx, app)

    # Look up satellite by ID
    satellite = _repository.get_satellite_by_id(tenant_id, satellite_id)
    if not satellite:
        raise NotFoundError(f"Satellite '{satellite_id}' not found")

    # Parse optional force query parameter
    force = False
    query_params = app.current_event.query_string_parameters or {}
    if query_params.get("force", "").lower() in ("true", "1", "yes"):
        force = True

    # A satellite hosting a runtime-model location is never decommissioned, with or
    # without force: the location is decommissioned first.
    try:
        assert_no_model_location(satellite)
    except ModelLocationAttachedError as exc:
        raise _attached(exc) from exc

    # Update status to decommissioning, conditional on no model location having attached
    # since the check. The repository returns plain dicts with snake_case business keys.
    started = _repository.begin_decommission(
        tenant_id=tenant_id,
        region=satellite["region"],
        account_id=satellite["account_id"],
    )
    if started is None:
        raise _attached(ModelLocationAttachedError([]))

    # Start Satellite Region Manager DECOMMISSION execution
    _start_decommission_execution(satellite, force=force)

    logger.info(
        "Satellite decommission started",
        extra={
            "satellite_id": satellite_id,
            "region": satellite["region"],
            "account_id": satellite["account_id"],
            "force": force,
        },
    )

    return json_response(
        data={
            "satelliteId": satellite_id,
            "status": SatelliteStatus.DECOMMISSIONING.value,
        },
        status_code=202,
    )


def _attached(exc: ModelLocationAttachedError) -> MediaLakeError:
    """409 MODEL_LOCATION_ATTACHED naming the blocking location(s)."""
    return MediaLakeError(
        str(exc),
        error_code=exc.code,
        status_code=409,
        details={"locations": exc.locations},
    )


def _start_decommission_execution(satellite, *, force: bool = False) -> None:
    """Start the Satellite Region Manager DECOMMISSION Step Functions execution."""
    if not SATELLITE_MANAGER_STATE_MACHINE_ARN:
        logger.warning(
            "SATELLITE_MANAGER_STATE_MACHINE_ARN not set, skipping decommission execution"
        )
        return

    sfn_client = boto3.client("stepfunctions")
    satellite_id = satellite["satellite_id"]
    try:
        sfn_client.start_execution(
            stateMachineArn=SATELLITE_MANAGER_STATE_MACHINE_ARN,
            # Unique per attempt: Step Functions refuses a reused name for 90 days, so a retry
            # after a failed decommission never started (found in satellite release testing).
            name=f"decommission-{satellite_id}-{uuid.uuid4().hex[:8]}",
            input=json.dumps(
                {
                    "action": "DECOMMISSION",
                    "satellite_id": satellite_id,
                    "region": satellite["region"],
                    "account_id": satellite["account_id"],
                    "tenant_id": satellite["tenant_id"],
                    "force": force,
                    "provisioning_role_arn": satellite.get("provisioning_role_arn"),
                    "external_id": satellite.get("external_id"),
                }
            ),
        )
        logger.info(
            "Started DECOMMISSION execution",
            extra={"satellite_id": satellite_id, "force": force},
        )
    except Exception:
        logger.exception(
            "Failed to start DECOMMISSION execution",
            extra={"satellite_id": satellite_id},
        )
