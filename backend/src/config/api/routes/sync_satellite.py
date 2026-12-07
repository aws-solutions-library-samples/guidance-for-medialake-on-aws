"""POST /settings/regions/{satelliteId}/sync — Trigger layer + artifact sync."""

import json
import os
from typing import Literal

import boto3
from handler import app, tracer
from satellite_owner import satellite_owner
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from infra.satellite_repository import SatelliteRepository
from pydantic import Field

from shared_utilities.models import BaseRequest
from shared_utilities import get_current_context, json_response, parse_request_body

logger = Logger(child=True)
metrics = Metrics()

_repository = SatelliteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))

SATELLITE_MANAGER_STATE_MACHINE_ARN = os.environ.get("SATELLITE_MANAGER_STATE_MACHINE_ARN", "")


# ---------------------------------------------------------------------------
# Request model
# ---------------------------------------------------------------------------


class SyncSatelliteRequest(BaseRequest):
    """Optional request body for POST /settings/regions/{satelliteId}/sync."""

    model_config = {"populate_by_name": True}

    sync_type: Literal["layers", "artifacts", "all"] = Field(default="all", alias="syncType")


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------


@app.post("/config/settings/regions/<satellite_id>/sync")
@tracer.capture_method
def sync_satellite(satellite_id: str):
    """Trigger a layer + artifact sync for a satellite region."""
    metrics.add_metric(name="SyncSatellite", unit=MetricUnit.Count, value=1)

    ctx = get_current_context()
    tenant_id = satellite_owner(ctx, app)

    # Look up satellite by ID
    satellite = _repository.get_satellite_by_id(tenant_id, satellite_id)
    if not satellite:
        raise NotFoundError(f"Satellite '{satellite_id}' not found")

    # Parse optional body — default to sync_type="all"
    body = _parse_sync_body()

    # Start Satellite Region Manager SYNC execution
    _start_sync_execution(satellite, sync_type=body.sync_type)

    logger.info(
        "Satellite sync started",
        extra={
            "satellite_id": satellite_id,
            "region": satellite["region"],
            "account_id": satellite["account_id"],
            "sync_type": body.sync_type,
        },
    )

    return json_response(
        data={
            "satelliteId": satellite_id,
            "syncType": body.sync_type,
            "status": "syncing",
        },
        status_code=202,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_sync_body() -> SyncSatelliteRequest:
    """Parse the request body, defaulting to sync_type='all' if body is empty."""
    raw_body = app.current_event.body
    if not raw_body or raw_body.strip() in ("", "{}"):
        return SyncSatelliteRequest()
    return parse_request_body(app, SyncSatelliteRequest)


def _start_sync_execution(satellite, *, sync_type: str = "all") -> None:
    """Start the Satellite Region Manager SYNC Step Functions execution."""
    if not SATELLITE_MANAGER_STATE_MACHINE_ARN:
        logger.warning("SATELLITE_MANAGER_STATE_MACHINE_ARN not set, skipping sync execution")
        return

    sfn_client = boto3.client("stepfunctions")
    satellite_id = satellite["satellite_id"]
    try:
        sfn_client.start_execution(
            stateMachineArn=SATELLITE_MANAGER_STATE_MACHINE_ARN,
            name=f"sync-{satellite_id}-{sync_type}",
            input=json.dumps(
                {
                    "action": "SYNC",
                    "satellite_id": satellite_id,
                    "region": satellite["region"],
                    "account_id": satellite["account_id"],
                    "tenant_id": satellite["tenant_id"],
                    "sync_type": sync_type,
                    "provisioning_role_arn": satellite.get("provisioning_role_arn"),
                    "external_id": satellite.get("external_id"),
                }
            ),
        )
        logger.info(
            "Started SYNC execution",
            extra={"satellite_id": satellite_id, "sync_type": sync_type},
        )
    except Exception:
        logger.exception(
            "Failed to start SYNC execution",
            extra={"satellite_id": satellite_id},
        )
