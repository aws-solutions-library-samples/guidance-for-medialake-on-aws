"""PATCH /integrations/<integration_id> — Update integration metadata/credentials."""

from aws_lambda_powertools import Logger
from domain.models import UpdateIntegrationRequest
from domain.services import (
    IntegrationNotActiveError,
    IntegrationNotFoundError,
    RotationInProgressError,
)
from domain.validation import (
    InvalidCredentialsSchemaError,
    InvalidTokenUrlError,
    mask_credentials,
)
from handler import app, integration_service, tracer
from infra.repositories import ConflictError

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
)

logger = Logger(child=True)


@app.patch("/integrations/<integration_id>")
@tracer.capture_method
def update_integration(integration_id: str):
    """Update integration with optimistic locking."""
    ctx = get_current_context()
    body = parse_request_body(app, UpdateIntegrationRequest)

    try:
        updated = integration_service.update_integration(ctx, integration_id, body)
    except IntegrationNotFoundError:
        return error_response(
            status_code=404,
            code="INTEGRATION_NOT_FOUND",
            message=f"Integration {integration_id} not found",
        )
    except (InvalidCredentialsSchemaError, InvalidTokenUrlError) as exc:
        return error_response(
            status_code=400,
            code="VALIDATION_ERROR",
            message=str(exc),
        )
    except ConflictError:
        return error_response(
            status_code=409,
            code="CONFLICT",
            message="Version mismatch — integration was modified",
        )
    except RotationInProgressError:
        # The metadata half landed; the credential half lost a race with another
        # rotation. Nothing half-written: the secret was not touched.
        return error_response(
            status_code=409,
            code="ROTATION_IN_PROGRESS",
            message="A rotation is already in progress for this integration",
        )
    except IntegrationNotActiveError:
        return error_response(
            status_code=409,
            code="INTEGRATION_NOT_ACTIVE",
            message="This integration has been revoked and cannot be re-keyed",
        )

    # Mask credentials in response
    secret_arn = updated.get("secret_arn", "")
    if secret_arn:
        try:
            creds = integration_service.secrets_gateway.get_secret_value(secret_arn=secret_arn)
            updated["credentials"] = mask_credentials(creds)
        except Exception:
            updated["credentials"] = {}

    return json_response(data=updated)
