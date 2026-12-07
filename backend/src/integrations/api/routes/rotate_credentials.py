"""POST /integrations/<integration_id>/rotate — Rotate credentials."""

from aws_lambda_powertools import Logger
from domain.models import RotateCredentialsRequest
from domain.services import (
    IntegrationNotActiveError,
    IntegrationNotFoundError,
    RotationInProgressError,
)
from domain.validation import InvalidCredentialsSchemaError, InvalidTokenUrlError
from handler import app, integration_service, tracer

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
)

logger = Logger(child=True)


@app.post("/integrations/<integration_id>/rotate")
@tracer.capture_method
def rotate_credentials(integration_id: str):
    """Rotate integration credentials."""
    ctx = get_current_context()
    body = parse_request_body(app, RotateCredentialsRequest)

    try:
        result = integration_service.rotate_credentials(ctx, integration_id, body.credentials)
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
    except RotationInProgressError:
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

    return json_response(data=result.model_dump(mode="json"))
