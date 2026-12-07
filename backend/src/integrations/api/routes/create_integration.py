"""POST /integrations — Create a new integration."""

from aws_lambda_powertools import Logger
from domain.models import CreateIntegrationRequest
from domain.services import (
    IntegrationNameConflictError,
    LimitExceededError,
)
from domain.validation import (
    InvalidCredentialsSchemaError,
    InvalidTokenUrlError,
    mask_credentials,
)
from handler import app, integration_service, tracer

from models import IntegrationResponse
from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
)

logger = Logger(child=True)


@app.post("/integrations")
@tracer.capture_method
def create_integration():
    """Create a new integration with credentials."""
    ctx = get_current_context()

    # Enforced SERVER-side, not only by the UI gate. Other features (pipeline
    # builder, provider onboarding) create integrations inline through the shared
    # dialog; if the capability were checked only in the browser, an unauthorized
    # caller could still POST here directly.
    if not ctx.has_permission("integrations:create"):
        return error_response(
            status_code=403,
            code="FORBIDDEN",
            message="integrations:create is required to create an integration",
        )

    body = parse_request_body(app, CreateIntegrationRequest)

    try:
        integration = integration_service.create_integration(ctx, body)
    except (InvalidCredentialsSchemaError, InvalidTokenUrlError) as exc:
        return error_response(
            status_code=400,
            code="VALIDATION_ERROR",
            message=str(exc),
        )
    except IntegrationNameConflictError as exc:
        return error_response(
            status_code=409,
            code="INTEGRATION_NAME_CONFLICT",
            message=f"Integration name already exists: {exc.name}",
        )
    except LimitExceededError:
        return error_response(
            status_code=429,
            code="LIMIT_EXCEEDED",
            message="Integration limit reached (500)",
        )

    # Convert the internal snake_case Integration to the API response model.
    # Dump without by_alias so nested models (health, rotation_config) also
    # emit snake_case — the json_response() helper recursively converts keys
    # to camelCase at the API boundary.
    response_model = IntegrationResponse.model_validate(integration, from_attributes=True)
    data = response_model.model_dump(mode="json", exclude_none=True)
    # Ensure 'id' field for frontend compatibility
    if "id" not in data:
        data["id"] = integration.integration_id
    # Retrieve raw credentials for masking display
    try:
        creds = integration_service.secrets_gateway.get_secret_value(
            secret_arn=integration.secret_arn
        )
        data["credentials"] = mask_credentials(creds)
    except Exception:
        data["credentials"] = {}

    return json_response(data=data, status_code=201)
