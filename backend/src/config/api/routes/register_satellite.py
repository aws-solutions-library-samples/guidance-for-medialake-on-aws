"""POST /settings/regions — Register a same-account satellite region."""

import json
import os
from datetime import UTC, datetime

import boto3
from handler import app, tracer
from satellite_owner import satellite_owner
from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from domain.events import SatelliteRegistered
from domain.satellite_models import (
    SatelliteRecord,
    SatelliteStatus,
    SatelliteType,
)
from infra.satellite_repository import SatelliteRepository
from pydantic import Field, field_validator

from shared_utilities.models import BaseRequest
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.id_utils import new_prefixed_id

logger = Logger(child=True)
metrics = Metrics()

_repository = SatelliteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))

SATELLITE_MANAGER_STATE_MACHINE_ARN = os.environ.get("SATELLITE_MANAGER_STATE_MACHINE_ARN", "")


# ---------------------------------------------------------------------------
# Request model
# ---------------------------------------------------------------------------


class RegisterSatelliteRequest(BaseRequest):
    """Request body for POST /settings/regions."""

    model_config = {"populate_by_name": True}

    region: str = Field(..., pattern=r"^[a-z]{2}-[a-z]+-\d+$")
    account_id: str = Field(default="", alias="accountId", max_length=12)
    display_name: str = Field(default="", alias="displayName", max_length=255)

    @field_validator("account_id")
    @classmethod
    def validate_account_id(cls, v: str) -> str:
        """Allow empty string (same-account) or 12-digit AWS account ID."""
        import re

        if v and not re.match(r"^\d{12}$", v):
            raise ValueError("account_id must be empty or a 12-digit AWS account ID")
        return v


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------


@app.post("/config/settings/regions")
@tracer.capture_method
def register_satellite():
    """Register a same-account satellite region and trigger provisioning."""
    metrics.add_metric(name="RegisterSatellite", unit=MetricUnit.Count, value=1)

    ctx = get_current_context()
    tenant_id = satellite_owner(ctx, app)
    body = parse_request_body(app, RegisterSatelliteRequest)

    # Default account_id to current account for same-account registration
    account_id = body.account_id
    if not account_id:
        # Extract from Lambda function ARN (always available at runtime)
        import re

        fn_arn = os.environ.get("AWS_LAMBDA_FUNCTION_ARN", "")
        m = re.search(r":(\d{12}):", fn_arn)
        if m:
            account_id = m.group(1)
        else:
            # Last resort: STS call
            try:
                sts = boto3.client("sts")
                account_id = sts.get_caller_identity()["Account"]
            except Exception:
                logger.exception("Failed to determine current account ID")

    if not account_id:
        return json_response(
            data={"error": "VALIDATION_ERROR", "message": "account_id is required"},
            status_code=400,
        )

    # Check for duplicate (tenant_id, region, account_id). ``existing`` is a
    # snake_case dict from the repository, so its ``status`` value is the raw
    # string — compare against the enum's ``.value`` rather than the enum.
    existing = _repository.get_satellite(tenant_id, body.region, account_id)
    if existing and existing.get("status") not in (
        SatelliteStatus.DECOMMISSIONED.value,
        SatelliteStatus.FAILED.value,
    ):
        return json_response(
            data={
                "error": "CONFLICT",
                "message": "A satellite already exists for this region and account",
            },
            status_code=409,
        )

    satellite_id = new_prefixed_id("sat")
    now = datetime.now(UTC).isoformat()

    satellite = SatelliteRecord(
        satellite_id=satellite_id,
        tenant_id=tenant_id,
        region=body.region,
        account_id=account_id,
        display_name=body.display_name,
        type=SatelliteType.SAME_ACCOUNT,
        status=SatelliteStatus.PROVISIONING,
        created_by=ctx.user_id,
        created_at=now,
        updated_at=now,
    )

    # Persist to DynamoDB
    try:
        _repository.create_satellite(
            {
                "satelliteId": satellite.satellite_id,
                "tenantId": satellite.tenant_id,
                "region": satellite.region,
                "accountId": satellite.account_id,
                "displayName": satellite.display_name,
                "type": satellite.type.value,
                "status": satellite.status.value,
                "managedBy": satellite.managed_by,
                "layerSyncStatus": satellite.layer_sync_status.value,
                "artifactSyncStatus": satellite.artifact_sync_status.value,
                "activeConnectors": 0,
                "activePipelines": 0,
                "createdBy": satellite.created_by,
                "createdAt": now,
                "updatedAt": now,
            }
        )
    except Exception as exc:
        if "ConditionalCheckFailedException" in str(type(exc).__name__):
            return json_response(
                data={
                    "error": "CONFLICT",
                    "message": "A satellite already exists for this region and account",
                },
                status_code=409,
            )
        raise

    # Start Satellite Region Manager PROVISION execution
    _start_provision_execution(satellite)

    # Emit SatelliteRegistered event
    publish_event(
        SatelliteRegistered(
            satellite_id=satellite_id,
            tenant_id=tenant_id,
            region=body.region,
            account_id=account_id,
            satellite_type=SatelliteType.SAME_ACCOUNT.value,
            registered_by=ctx.user_id,
        )
    )

    logger.info(
        "Satellite registered",
        extra={
            "satellite_id": satellite_id,
            "region": body.region,
            "account_id": account_id,
        },
    )

    return json_response(
        data={
            "satelliteId": satellite_id,
            "region": body.region,
            "accountId": account_id,
            "status": SatelliteStatus.PROVISIONING.value,
        },
        status_code=202,
    )


def _start_provision_execution(satellite: SatelliteRecord) -> None:
    """Start the Satellite Region Manager PROVISION Step Functions execution."""
    if not SATELLITE_MANAGER_STATE_MACHINE_ARN:
        logger.warning("SATELLITE_MANAGER_STATE_MACHINE_ARN not set, skipping provision execution")
        return

    sfn_client = boto3.client("stepfunctions")
    try:
        sfn_client.start_execution(
            stateMachineArn=SATELLITE_MANAGER_STATE_MACHINE_ARN,
            name=f"provision-{satellite.satellite_id}",
            input=json.dumps(
                {
                    "action": "PROVISION",
                    "satellite_id": satellite.satellite_id,
                    "region": satellite.region,
                    "account_id": satellite.account_id,
                    "tenant_id": satellite.tenant_id,
                    "provisioning_role_arn": satellite.provisioning_role_arn,
                    "external_id": satellite.external_id,
                }
            ),
        )
        logger.info(
            "Started PROVISION execution",
            extra={"satellite_id": satellite.satellite_id},
        )
    except Exception:
        logger.exception(
            "Failed to start PROVISION execution",
            extra={"satellite_id": satellite.satellite_id},
        )
