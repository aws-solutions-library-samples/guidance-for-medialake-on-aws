"""POST /settings/regions/validate-trust — Validate cross-account trust.

Attempts ``sts:AssumeRole`` with the stored External ID to verify that
the customer has deployed the CloudFormation template. On success,
updates the registration status to ``validating`` and starts a PROVISION
execution for each region. On failure, returns 403 with
``CROSS_ACCOUNT_TRUST_FAILED``.

"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime

import boto3
from handler import app, tracer
from satellite_owner import satellite_owner
from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from botocore.exceptions import ClientError
from domain.satellite_models import SatelliteStatus, SatelliteType
from infra.satellite_repository import SatelliteRepository
from pydantic import Field

from shared_utilities.models import BaseRequest
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.id_utils import new_prefixed_id

logger = Logger(child=True)
metrics = Metrics()

_repository = SatelliteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))

SATELLITE_MANAGER_STATE_MACHINE_ARN = os.environ.get("SATELLITE_MANAGER_STATE_MACHINE_ARN", "")
PRIMARY_ACCOUNT_ID = os.environ.get("PRIMARY_ACCOUNT_ID", "")
PRIMARY_REGION = os.environ.get("PRIMARY_REGION") or os.environ.get("AWS_REGION", "us-east-1")


# ---------------------------------------------------------------------------
# Request model
# ---------------------------------------------------------------------------


class ValidateTrustRequest(BaseRequest):
    """Request body for POST /settings/regions/validate-trust."""

    model_config = {"populate_by_name": True}

    registration_id: str = Field(..., alias="registrationId", min_length=1)
    trust_role_arn: str = Field(..., alias="trustRoleArn", min_length=1)
    execution_role_arn: str = Field(..., alias="executionRoleArn", min_length=1)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _assume_role(role_arn: str, external_id: str) -> dict:
    """Attempt sts:AssumeRole with the given External ID.

    Returns temporary credentials on success.
    Raises ClientError on failure.
    """
    sts = boto3.client("sts")
    response = sts.assume_role(
        RoleArn=role_arn,
        RoleSessionName="ml-validate-trust",
        ExternalId=external_id,
        DurationSeconds=900,
    )
    # Audit every cross-account AssumeRole. Never log the External ID value
    # or the returned credentials — only that an assume occurred and against which role.
    logger.info(
        "cross-account AssumeRole succeeded",
        extra={"audit": "assume_role", "role_arn": role_arn, "session": "ml-validate-trust"},
    )
    return response["Credentials"]


def _start_provision_execution(
    satellite_id: str,
    region: str,
    account_id: str,
    tenant_id: str,
    provisioning_role_arn: str,
    external_id: str,
) -> None:
    """Start a Satellite Region Manager PROVISION execution for one region."""
    if not SATELLITE_MANAGER_STATE_MACHINE_ARN:
        logger.warning("SATELLITE_MANAGER_STATE_MACHINE_ARN not set, skipping provision")
        return

    sfn = boto3.client("stepfunctions")
    try:
        sfn.start_execution(
            stateMachineArn=SATELLITE_MANAGER_STATE_MACHINE_ARN,
            name=f"provision-{satellite_id}",
            input=json.dumps(
                {
                    "action": "PROVISION",
                    "satellite_id": satellite_id,
                    "region": region,
                    "account_id": account_id,
                    "tenant_id": tenant_id,
                    "provisioning_role_arn": provisioning_role_arn,
                    "external_id": external_id,
                }
            ),
        )
        logger.info(
            "Started PROVISION execution",
            extra={"satellite_id": satellite_id, "region": region},
        )
    except Exception:
        logger.exception(
            "Failed to start PROVISION execution",
            extra={"satellite_id": satellite_id, "region": region},
        )


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------


@app.post("/config/settings/regions/validate-trust")
@tracer.capture_method
def validate_trust():
    """Validate cross-account trust and start provisioning per region."""
    metrics.add_metric(name="ValidateTrust", unit=MetricUnit.Count, value=1)

    ctx = get_current_context()
    tenant_id = satellite_owner(ctx, app)
    body = parse_request_body(app, ValidateTrustRequest)

    # Look up the CrossAccountRegistration
    registration = _repository.get_registration(tenant_id, body.registration_id)
    if not registration:
        return json_response(
            data={"error": "NOT_FOUND", "message": "Registration not found"},
            status_code=404,
        )

    external_id = registration.get("external_id")
    if not external_id:
        return json_response(
            data={"error": "CONFIGURATION_ERROR", "message": "Registration missing External ID"},
            status_code=500,
        )

    # Attempt sts:AssumeRole with the stored External ID
    try:
        _assume_role(body.trust_role_arn, external_id)
    except (ClientError, Exception) as exc:
        logger.warning(
            "Cross-account trust validation failed",
            extra={
                "registration_id": body.registration_id,
                "trust_role_arn": body.trust_role_arn,
                "error": str(exc),
            },
        )
        metrics.add_metric(name="ValidateTrustFailed", unit=MetricUnit.Count, value=1)
        return json_response(
            data={
                "error": "CROSS_ACCOUNT_TRUST_FAILED",
                "message": "Failed to assume the trust role. Ensure the CloudFormation template has been deployed.",
            },
            status_code=403,
        )

    # Success — update registration status to validating
    now = datetime.now(UTC).isoformat()
    _repository.update_registration(
        tenant_id,
        body.registration_id,
        {
            "status": "validating",
            "trustRoleArn": body.trust_role_arn,
            "executionRoleArn": body.execution_role_arn,
            "validatedAt": now,
        },
    )

    # Determine satellite type and start PROVISION for each region
    regions = registration.get("regions", []) or []
    target_account_id = registration.get("target_account_id", "")
    registration_display_name = registration.get("display_name") or ""
    satellite_ids = []

    for region in regions:
        satellite_id = new_prefixed_id("sat")

        # Determine satellite type
        if region == PRIMARY_REGION:
            sat_type = SatelliteType.CROSS_ACCOUNT_SAME_REGION
        else:
            sat_type = SatelliteType.CROSS_ACCOUNT_CROSS_REGION

        # Create satellite record
        try:
            _repository.create_satellite(
                {
                    "satelliteId": satellite_id,
                    "tenantId": tenant_id,
                    "region": region,
                    "accountId": target_account_id,
                    "displayName": registration_display_name,
                    "type": sat_type.value,
                    "status": SatelliteStatus.PROVISIONING.value,
                    "managedBy": "app",
                    "provisioningRoleArn": body.trust_role_arn,
                    "executionRoleArn": body.execution_role_arn,
                    "externalId": external_id,
                    "layerSyncStatus": "current",
                    "artifactSyncStatus": "current",
                    "activeConnectors": 0,
                    "activePipelines": 0,
                    "createdBy": ctx.user_id,
                }
            )
        except Exception as exc:
            if "ConditionalCheckFailedException" in str(type(exc).__name__):
                logger.warning(
                    "Satellite already exists for region",
                    extra={"region": region, "account_id": target_account_id},
                )
                continue
            raise

        satellite_ids.append({"satelliteId": satellite_id, "region": region})

        # Start PROVISION execution
        _start_provision_execution(
            satellite_id=satellite_id,
            region=region,
            account_id=target_account_id,
            tenant_id=tenant_id,
            provisioning_role_arn=body.trust_role_arn,
            external_id=external_id,
        )

    logger.info(
        "Cross-account trust validated",
        extra={
            "registration_id": body.registration_id,
            "satellites": satellite_ids,
        },
    )

    return json_response(
        data={
            "registrationId": body.registration_id,
            "status": "validating",
            "satellites": satellite_ids,
        },
        status_code=202,
    )
