"""GET /integrations/<integration_id> — Retrieve a single integration."""

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.models import IntegrationStatus
from domain.validation import mask_credentials
from handler import app, integration_service, tracer

from shared_utilities import get_current_context, json_response

logger = Logger(child=True)


@app.get("/integrations/<integration_id>")
@tracer.capture_method
def get_integration(integration_id: str):
    """Get integration by ID with masked credentials."""
    ctx = get_current_context()

    record = integration_service.repository.get_by_id(ctx.tenant_id, integration_id)
    if record is None:
        raise NotFoundError(f"Integration {integration_id} not found")

    # Check soft-deleted
    status = record.get("status", "")
    if status == IntegrationStatus.DELETED.value:
        raise NotFoundError(f"Integration {integration_id} not found")

    # Mask credentials in response
    secret_arn = record.get("secret_arn", "")
    try:
        creds = integration_service.secrets_gateway.get_secret_value(secret_arn=secret_arn)
        record["credentials"] = mask_credentials(creds)
    except Exception:
        record["credentials"] = {}

    # Ensure 'id' field for frontend compatibility
    if "id" not in record:
        record["id"] = record.get("integration_id", integration_id)

    return json_response(data=record)
