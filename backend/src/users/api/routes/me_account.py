"""GET /me/account, POST /me/account/change-password — the signed-in user's account
(Users domain).

Passwords are changed here, server-side: the browser never calls Cognito's password
APIs. Cognito ChangePassword is authorized by the caller's own access token and
checks the current password itself.

Module-level imports MUST remain side-effect-free: the Cognito client is
created on first use by ``infra.account_facts.cognito_client()`` (through
``_get_cognito()``), so a cold start makes no network call.
"""

from aws_lambda_powertools.metrics import MetricUnit
from botocore.exceptions import ClientError
from domain.events import PasswordChanged
from handler import app, tracer
from infra.account_facts import cognito_client, get_account_facts
from me_models import AccountResponse, ChangePasswordRequest, ChangePasswordResponse

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.events import publish_event
from shared_utilities.request_context import require_tenant_id


def _get_cognito():
    """Kept as the seam tests patch; the client itself lives in infra.account_facts."""
    return cognito_client()


@app.get("/me/account")
@tracer.capture_method
def get_account():
    """Get account security overview."""
    ctx = get_current_context()
    user_id = ctx.user_id

    from handler import logger, metrics

    logger.info("Getting account", extra={"user_id": user_id})
    metrics.add_metric(name="GetAccount", unit=MetricUnit.Count, value=1)

    facts = get_account_facts(user_id)

    response = AccountResponse(
        status="active" if facts is None or facts.enabled else "disabled",
        mfaEnabled=bool(facts and facts.mfa_enabled),
        mfaType=facts.mfa_type if facts else None,
        # Cognito does not record sign-ins on the user; UserLastModifiedDate is
        # when the record changed, so there is no last login to report.
        lastLogin=None,
        createdAt=facts.created_at if facts else None,
        deletionRequest=None,
    )

    return json_response(response)


@app.post("/me/account/change-password")
@tracer.capture_method
def change_password():
    """Change user password."""
    ctx = get_current_context()
    user_id = ctx.user_id
    # Resolve the tenant BEFORE touching Cognito so a missing context fails
    # closed up front rather than after the password has already changed.
    tenant_id = require_tenant_id(ctx)

    from handler import logger, metrics

    logger.info("Changing password", extra={"user_id": user_id})
    metrics.add_metric(name="ChangePassword", unit=MetricUnit.Count, value=1)

    request = parse_request_body(app, ChangePasswordRequest)

    auth_header = app.current_event.get_header_value("Authorization") or ""
    access_token = auth_header.replace("Bearer ", "")

    if not access_token:
        return error_response(401, "UNAUTHORIZED", "Missing access token")

    cognito = _get_cognito()
    try:
        cognito.change_password(
            PreviousPassword=request.currentPassword.get_secret_value(),
            ProposedPassword=request.newPassword.get_secret_value(),
            AccessToken=access_token,
        )

        publish_event(PasswordChanged(user_id=user_id, tenant_id=tenant_id))

        response = ChangePasswordResponse(
            success=True,
            message="Password changed successfully",
        )
        return json_response(response)

    except cognito.exceptions.NotAuthorizedException:
        return error_response(
            400,
            "INVALID_CURRENT_PASSWORD",
            "The current password you entered is incorrect.",
            "currentPassword",
        )
    except cognito.exceptions.InvalidPasswordException as e:
        return error_response(400, "PASSWORD_POLICY_VIOLATION", str(e), "newPassword")
    except (
        cognito.exceptions.LimitExceededException,
        cognito.exceptions.TooManyRequestsException,
    ):
        return error_response(
            429, "TOO_MANY_ATTEMPTS", "Too many attempts. Wait a few minutes and try again."
        )
    except ClientError as e:
        from handler import logger as _logger

        _logger.error("Password change failed", extra={"error": str(e)})
        return error_response(500, "INTERNAL_ERROR", "Failed to change password")
