"""POST /settings/regions/generate-template — Generate CF template for cross-account onboarding."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

from cf_generator_client import CfTemplateGeneratorError, invoke_cf_template_generator
from handler import app, tracer
from satellite_owner import satellite_owner
from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from domain.satellite_models import CrossAccountRegistration
from infra.satellite_repository import SatelliteRepository
from pydantic import Field, field_validator

from shared_utilities.models import BaseRequest
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.id_utils import new_prefixed_id

logger = Logger(child=True)
metrics = Metrics()

_repository = SatelliteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))

STACK_VERSION = "1.1.0"

# ---------------------------------------------------------------------------
# Request model
# ---------------------------------------------------------------------------


class GenerateTemplateRequest(BaseRequest):
    """Request body for POST /settings/regions/generate-template."""

    model_config = {"populate_by_name": True}

    target_account_id: str = Field(..., alias="targetAccountId", pattern=r"^\d{12}$")
    regions: list[str] = Field(..., min_length=1)
    enabled_services: list[str] = Field(
        default_factory=lambda: ["connectors", "pipelines"], alias="enabledServices"
    )
    display_name: str = Field(default="", alias="displayName", max_length=255)

    @field_validator("regions")
    @classmethod
    def validate_regions(cls, v: list[str]) -> list[str]:
        """Every region must match the AWS region pattern."""
        import re

        for region in v:
            if not re.match(r"^[a-z]{2}-[a-z]+-\d+$", region):
                raise ValueError(f"Invalid AWS region format: {region}")
        return v


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------


@app.post("/config/settings/regions/generate-template")
@tracer.capture_method
def generate_template():
    """Generate a CloudFormation template for cross-account onboarding."""
    metrics.add_metric(name="GenerateTemplate", unit=MetricUnit.Count, value=1)

    ctx = get_current_context()
    tenant_id = satellite_owner(ctx, app)
    body = parse_request_body(app, GenerateTemplateRequest)

    # Check for existing active registration for (tenant_id, target_account_id)
    existing = _repository.get_registration_by_account(tenant_id, body.target_account_id)
    if existing and existing.get("status") in ("active", "pending", "validating"):
        return json_response(
            data={
                "error": "CONFLICT",
                "message": "A registration already exists for this account",
            },
            status_code=409,
        )

    registration_id = new_prefixed_id("reg")
    now = datetime.now(UTC).isoformat()
    external_id = f"ml-ext-{tenant_id}-{uuid.uuid4().hex[:12]}"

    # Validate the registration model
    CrossAccountRegistration(
        registration_id=registration_id,
        tenant_id=tenant_id,
        target_account_id=body.target_account_id,
        regions=body.regions,
        enabled_services=body.enabled_services,
        external_id=external_id,
        template_generated_at=now,
        status="pending",
    )

    # Generate the template via the single canonical generator worker.
    try:
        result = invoke_cf_template_generator(
            {
                "target_account_id": body.target_account_id,
                "regions": body.regions,
                "enabled_services": body.enabled_services,
                "display_name": body.display_name,
                "tenant_id": tenant_id,
                "registration_id": registration_id,
                "external_id": external_id,
            }
        )
    except CfTemplateGeneratorError:
        logger.exception("CF template generation failed")
        return json_response(
            data={
                "error": "TEMPLATE_GENERATION_FAILED",
                "message": "Unable to generate the onboarding template. Please try again.",
            },
            status_code=502,
        )

    template_yaml = result.get("template", "")
    template_url = result.get("template_url", "")
    console_url = result.get("console_url", "")
    expires_at = result.get("expires_at", "")
    external_id = result.get("external_id", external_id)
    media_lake_principal = result.get("media_lake_principal", "")
    trust_policy = result.get("trust_policy", "")

    # Persist CrossAccountRegistration record
    _repository.create_registration(
        {
            "tenantId": tenant_id,
            "registrationId": registration_id,
            "targetAccountId": body.target_account_id,
            "regions": body.regions,
            "enabledServices": body.enabled_services,
            "externalId": external_id,
            "templateVersion": STACK_VERSION,
            "templateGeneratedAt": now,
            "templateUrl": template_url,
            "templateExpiresAt": expires_at,
            "displayName": body.display_name,
            "status": "pending",
        }
    )

    logger.info(
        "CF template generated via API",
        extra={
            "registration_id": registration_id,
            "target_account_id": body.target_account_id,
        },
    )

    return json_response(
        data={
            "registrationId": registration_id,
            "targetAccountId": body.target_account_id,
            "template": template_yaml,
            "templateUrl": template_url,
            "consoleUrl": console_url,
            "externalId": external_id,
            "mediaLakePrincipal": media_lake_principal,
            "trustPolicy": trust_policy,
            "expiresAt": expires_at,
            "stackVersion": STACK_VERSION,
            "regions": body.regions,
            "status": "pending",
        },
        status_code=202,
    )
