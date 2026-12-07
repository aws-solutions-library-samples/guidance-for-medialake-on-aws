"""POST /settings/regions/update-template — Regenerate CF template with updated regions.

Allows updating the regions for an existing cross-account registration
and regenerating the CloudFormation template with the new region set.

"""

from __future__ import annotations

import os
from datetime import UTC, datetime

from cf_generator_client import CfTemplateGeneratorError, invoke_cf_template_generator
from handler import app, tracer
from satellite_owner import satellite_owner
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from infra.satellite_repository import SatelliteRepository
from pydantic import Field, field_validator

from shared_utilities.models import BaseRequest
from shared_utilities import get_current_context, json_response, parse_request_body

logger = Logger(child=True)
metrics = Metrics()

_repository = SatelliteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))

STACK_VERSION = "1.1.0"


# ---------------------------------------------------------------------------
# Request model
# ---------------------------------------------------------------------------


class UpdateTemplateRequest(BaseRequest):
    """Request body for POST /settings/regions/update-template."""

    model_config = {"populate_by_name": True}

    registration_id: str = Field(..., alias="registrationId", min_length=1)
    regions: list[str] = Field(..., min_length=1)
    enabled_services: list[str] = Field(
        default_factory=lambda: ["connectors", "pipelines"], alias="enabledServices"
    )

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


@app.post("/config/settings/regions/update-template")
@tracer.capture_method
def update_template():
    """Regenerate a CF template with updated regions for an existing registration."""
    metrics.add_metric(name="UpdateTemplate", unit=MetricUnit.Count, value=1)

    ctx = get_current_context()
    tenant_id = satellite_owner(ctx, app)
    body = parse_request_body(app, UpdateTemplateRequest)

    # Look up existing registration
    registration = _repository.get_registration(tenant_id, body.registration_id)
    if not registration:
        raise NotFoundError(f"Registration '{body.registration_id}' not found")

    target_account_id = registration.get("target_account_id", "")
    external_id = registration.get("external_id")
    display_name = ""

    if not external_id:
        return json_response(
            data={"error": "CONFIGURATION_ERROR", "message": "Registration missing External ID"},
            status_code=500,
        )

    # Regenerate the template via the single canonical generator worker.
    try:
        result = invoke_cf_template_generator(
            {
                "target_account_id": target_account_id,
                "regions": body.regions,
                "enabled_services": body.enabled_services,
                "display_name": display_name,
                "tenant_id": tenant_id,
                "registration_id": body.registration_id,
                "external_id": external_id,
            }
        )
    except CfTemplateGeneratorError:
        logger.exception("CF template regeneration failed")
        return json_response(
            data={
                "error": "TEMPLATE_GENERATION_FAILED",
                "message": "Unable to regenerate the onboarding template. Please try again.",
            },
            status_code=502,
        )

    template_yaml = result.get("template", "")
    template_url = result.get("template_url", "")
    console_url = result.get("console_url", "")
    expires_at = result.get("expires_at", "")

    # Update the registration record with new regions and template URL
    now = datetime.now(UTC).isoformat()
    _repository.update_registration(
        tenant_id,
        body.registration_id,
        {
            "regions": body.regions,
            "enabledServices": body.enabled_services,
            "templateUrl": template_url,
            "templateExpiresAt": expires_at,
            "templateGeneratedAt": now,
            "templateVersion": STACK_VERSION,
        },
    )

    logger.info(
        "CF template regenerated with updated regions",
        extra={
            "registration_id": body.registration_id,
            "target_account_id": target_account_id,
            "regions": body.regions,
        },
    )

    return json_response(
        data={
            "registrationId": body.registration_id,
            "targetAccountId": target_account_id,
            "template": template_yaml,
            "templateUrl": template_url,
            "consoleUrl": console_url,
            "externalId": external_id,
            "expiresAt": expires_at,
            "stackVersion": STACK_VERSION,
            "regions": body.regions,
        },
        status_code=200,
    )
