"""OAuth sign-in for an integration (authorization-code flow).

``POST /integrations/<id>/oauth/authorize`` starts it and answers the provider's
authorize address. ``POST /integrations/oauth/complete`` finishes it with the
``code`` and ``state`` the Media Lake web app received from the provider. Both need
a logged-in user who may update integrations; the provider redirects to a web app
page, never to an open backend address.
"""

from aws_lambda_powertools import Logger
from domain.oauth_signin import (
    OAuthAccountMismatchError,
    OAuthBusyError,
    OAuthNotSupportedError,
    OAuthProviderError,
    OAuthRedirectUriError,
    OAuthStateInvalidError,
)
from domain.services import IntegrationNotActiveError, IntegrationNotFoundError
from handler import app, oauth_sign_in_service, tracer
from infra.repositories import ConflictError
from pydantic import Field

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.models import BaseRequest

logger = Logger(child=True)


class StartSignInRequest(BaseRequest):
    redirect_uri: str = Field(min_length=1, max_length=512)


class CompleteSignInRequest(BaseRequest):
    code: str = Field(min_length=1, max_length=4096)
    state: str = Field(min_length=1, max_length=256)


def _user_context():
    ctx = get_current_context()
    # The edge authorizer enforces this too (route_permissions.py); checked here as the
    # create route does, so the capability does not rest on the gateway alone.
    if not ctx.has_permission("integrations:update"):
        return ctx, error_response(
            status_code=403,
            code="FORBIDDEN",
            message="integrations:update is required to sign in an integration",
        )
    if not (ctx.tenant_id or "").strip() or not (ctx.user_id or "").strip() or ctx.is_service:
        # A sign-in belongs to a person; a service caller has none to bind it to.
        return ctx, error_response(
            status_code=403,
            code="FORBIDDEN",
            message="Signing in to a provider needs a signed-in user",
        )
    return ctx, None


def _refused(exc: Exception):
    """The answer for a refusal common to both steps, or ``None``."""
    if isinstance(exc, IntegrationNotFoundError):
        return error_response(
            status_code=404, code="INTEGRATION_NOT_FOUND", message="Integration not found"
        )
    if isinstance(exc, IntegrationNotActiveError):
        return error_response(
            status_code=409, code="INTEGRATION_NOT_ACTIVE", message="The integration is not active"
        )
    if isinstance(exc, OAuthNotSupportedError):
        return error_response(status_code=400, code="OAUTH_NOT_SUPPORTED", message=str(exc))
    return None


@app.post("/integrations/<integration_id>/oauth/authorize")
@tracer.capture_method
def start_oauth_sign_in(integration_id: str):
    """Start a sign-in; the caller opens the returned ``authorizeUrl``."""
    ctx, denied = _user_context()
    if denied:
        return denied
    body = parse_request_body(app, StartSignInRequest)
    try:
        started = oauth_sign_in_service.start(ctx, integration_id, body.redirect_uri)
    except OAuthRedirectUriError as exc:
        return error_response(status_code=400, code="VALIDATION_ERROR", message=str(exc))
    except (IntegrationNotFoundError, IntegrationNotActiveError, OAuthNotSupportedError) as exc:
        return _refused(exc)
    return json_response(
        data={
            "authorizeUrl": started.authorize_url,
            "expiresAt": started.expires_at.isoformat(),
        }
    )


@app.post("/integrations/oauth/complete")
@tracer.capture_method
def complete_oauth_sign_in():
    """Finish a sign-in with the one-time ``code`` and the ``state`` it came with."""
    ctx, denied = _user_context()
    if denied:
        return denied
    body = parse_request_body(app, CompleteSignInRequest)
    try:
        done = oauth_sign_in_service.complete(ctx, body.code, body.state)
    except OAuthStateInvalidError as exc:
        return error_response(status_code=400, code="OAUTH_STATE_INVALID", message=str(exc))
    except OAuthAccountMismatchError as exc:
        return error_response(status_code=409, code="OAUTH_ACCOUNT_MISMATCH", message=str(exc))
    except OAuthBusyError as exc:
        return error_response(status_code=409, code="OAUTH_REFRESH_IN_PROGRESS", message=str(exc))
    except OAuthProviderError as exc:
        # The provider's own words are never passed on.
        return error_response(
            status_code=400 if exc.refused else 502,
            code="OAUTH_CODE_REFUSED" if exc.refused else "OAUTH_PROVIDER_UNAVAILABLE",
            message=str(exc),
        )
    except ConflictError:
        return error_response(
            status_code=409,
            code="CONFLICT",
            message="The integration changed while signing in; start the sign-in again",
        )
    except (IntegrationNotFoundError, IntegrationNotActiveError, OAuthNotSupportedError) as exc:
        return _refused(exc)
    return json_response(
        data={
            "integrationId": done.integration_id,
            "account": (
                {"id": done.account.id, "login": done.account.login} if done.account else None
            ),
            "tokenExpiresAt": done.token_expires_at.isoformat(),
        }
    )
