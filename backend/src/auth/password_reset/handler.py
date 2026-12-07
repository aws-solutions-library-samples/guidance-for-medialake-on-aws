"""Password reset for signed-out users: POST /password-reset/request and /confirm.

The browser never calls Cognito's password APIs; this Lambda does, with the web
app client (ForgotPassword / ConfirmForgotPassword are unauthenticated Cognito
operations). The routes are public, because the caller cannot sign in, so:

* **Same answer for every email.** ``request`` returns 202 whether or not the
  account exists or can reset, and every reply takes at least
  ``MIN_RESPONSE_SECONDS`` so timing does not tell them apart either. ``confirm``
  answers an unknown, disabled or locked account exactly like a wrong code.
* **Only through CloudFront.** A request must carry the X-Origin-Verify header
  CloudFront adds. Without it (or when the secret cannot be read) the answer is 403,
  so the per-IP WAF limit on the distribution, which sees the real client IP,
  cannot be bypassed through the execute-api URL. API Gateway also throttles both
  routes, and Cognito limits attempts per account.
* **Nothing sensitive in logs.** Email, code and password are never logged, and
  data trace is off for these routes (``ApiGateway.NO_DATA_TRACE_RESOURCE_PATHS``).

Kept in one module (no sibling imports) so it runs the same as a Lambda bundle and
as ``password_reset.handler`` in the auth domain's tests.
"""

from __future__ import annotations

import os
import re
import string
import time
from functools import lru_cache
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from shared_utilities import (
    error_response,
    json_response,
    parse_request_body,
    register_exception_handlers,
)
from shared_utilities.log_redaction import install_log_redaction
from shared_utilities.origin_verify import validate_origin_verify

logger = Logger()
tracer = Tracer()
metrics = Metrics()
install_log_redaction(logger)

app = APIGatewayRestResolver(enable_validation=True)
register_exception_handlers(app)

#: Every reply takes at least this long, so an account that exists (Cognito sends
#: an email) and one that does not (Cognito answers at once) look the same.
MIN_RESPONSE_SECONDS = 1.0

REQUEST_ACCEPTED_MESSAGE = (
    "If an account exists for that email, a password reset code has been sent to it."
)
INVALID_CODE_MESSAGE = "The code is invalid or has expired. Request a new code and try again."
TOO_MANY_MESSAGE = "Too many attempts. Wait a few minutes and try again."
POLICY_MESSAGE = "The new password does not meet the password requirements."

#: Cognito errors that, on confirm, would say something about the account. All of
#: them are answered as a wrong code.
_CONFIRM_AS_INVALID_CODE = frozenset(
    {
        "CodeMismatchException",
        "ExpiredCodeException",
        "UserNotFoundException",
        "NotAuthorizedException",
        "InvalidParameterException",
        "LimitExceededException",
        "TooManyFailedAttemptsException",
    }
)

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: str = Field(..., min_length=3, max_length=254)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        if not _EMAIL.match(value):
            raise ValueError("must be an email address")
        return value


class ResetRequest(_Body):
    """POST /password-reset/request."""


class ResetConfirm(_Body):
    """POST /password-reset/confirm. ``newPassword`` never renders (``SecretStr``)."""

    code: str = Field(..., pattern=r"^[0-9]{4,10}$")
    # Length and character rules come from the pool policy (meets_policy), so a
    # short password gets the same PASSWORD_POLICY_VIOLATION as any other.
    newPassword: SecretStr = Field(..., min_length=1, max_length=256)  # noqa: N815


# --- Cognito ---------------------------------------------------------------


@lru_cache(maxsize=1)
def _cognito() -> Any:
    import boto3

    return boto3.client("cognito-idp")


def _client_id() -> str:
    return os.environ["COGNITO_CLIENT_ID"]


@lru_cache(maxsize=1)
def _password_policy() -> dict[str, Any] | None:
    """The user pool's password policy, read once per container.

    Checked before ConfirmForgotPassword so a policy failure is reported the same
    way for every email, before Cognito looks the account up.
    """
    try:
        pool = _cognito().describe_user_pool(UserPoolId=os.environ["COGNITO_USER_POOL_ID"])
        return pool["UserPool"]["Policies"]["PasswordPolicy"]
    except (ClientError, KeyError) as exc:
        logger.warning("Password policy unavailable; Cognito will check it", extra=_err(exc))
        return None


def meets_policy(password: str, policy: dict[str, Any] | None) -> bool:
    if not policy:
        return True
    checks = (
        (policy.get("RequireLowercase"), any(c.islower() for c in password)),
        (policy.get("RequireUppercase"), any(c.isupper() for c in password)),
        (policy.get("RequireNumbers"), any(c.isdigit() for c in password)),
        # Cognito's special characters are exactly string.punctuation plus a space
        # that is neither leading nor trailing.
        (
            policy.get("RequireSymbols"),
            any(c in string.punctuation for c in password) or " " in password.strip(),
        ),
    )
    return len(password) >= int(policy.get("MinimumLength", 8)) and all(
        ok for required, ok in checks if required
    )


def _err(exc: Exception) -> dict[str, str]:
    """Log fields for a failure: the error code only, never request values."""
    if isinstance(exc, ClientError):
        return {"error_code": exc.response.get("Error", {}).get("Code", "")}
    return {"error_type": type(exc).__name__}


def _code(exc: ClientError) -> str:
    return exc.response.get("Error", {}).get("Code", "")


def _count(name: str) -> None:
    metrics.add_metric(name=name, unit=MetricUnit.Count, value=1)


# --- Routes ----------------------------------------------------------------


@app.post("/password-reset/request")
@tracer.capture_method
def request_reset():
    # parse_request_body reports field and message only, never the submitted value.
    body = parse_request_body(app, ResetRequest)
    try:
        _cognito().forgot_password(ClientId=_client_id(), Username=body.email)
        _count("PasswordResetRequested")
    except ClientError as exc:
        if _code(exc) == "TooManyRequestsException":
            # The user pool's request-rate quota: about load, not about this account.
            _count("PasswordResetThrottled")
            return error_response(429, "TOO_MANY_ATTEMPTS", TOO_MANY_MESSAGE)
        # Unknown, disabled, unverified or federated account, or per-account
        # attempt limit: all answered as if the code was sent.
        logger.info("Password reset request not sent", extra=_err(exc))
        _count("PasswordResetNotSent")
    return json_response({"message": REQUEST_ACCEPTED_MESSAGE}, status_code=202)


@app.post("/password-reset/confirm")
@tracer.capture_method
def confirm_reset():
    body = parse_request_body(app, ResetConfirm)
    password = body.newPassword.get_secret_value()
    if not meets_policy(password, _password_policy()):
        return error_response(400, "PASSWORD_POLICY_VIOLATION", POLICY_MESSAGE, "newPassword")
    try:
        _cognito().confirm_forgot_password(
            ClientId=_client_id(),
            Username=body.email,
            ConfirmationCode=body.code,
            Password=password,
        )
    except ClientError as exc:
        code = _code(exc)
        logger.info("Password reset rejected", extra=_err(exc))
        if code in _CONFIRM_AS_INVALID_CODE:
            _count("PasswordResetInvalidCode")
            return error_response(400, "INVALID_CODE", INVALID_CODE_MESSAGE, "code")
        if code == "InvalidPasswordException":
            # A policy the pre-check cannot see (e.g. password reuse).
            return error_response(400, "PASSWORD_POLICY_VIOLATION", POLICY_MESSAGE, "newPassword")
        if code == "TooManyRequestsException":
            return error_response(429, "TOO_MANY_ATTEMPTS", TOO_MANY_MESSAGE)
        raise
    _count("PasswordResetCompleted")
    return json_response({"message": "Password reset."})


# --- Entry point -----------------------------------------------------------


def _forbidden() -> dict[str, Any]:
    response = error_response(403, "FORBIDDEN", "Access denied")
    return {
        "statusCode": 403,
        "headers": {"Content-Type": "application/json", "Access-Control-Allow-Origin": "*"},
        "body": response.body,
    }


@logger.inject_lambda_context(log_event=False)
@tracer.capture_lambda_handler
@metrics.log_metrics
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    started = time.monotonic()
    try:
        if not validate_origin_verify(event):
            logger.warning("Rejected password reset request without CloudFront origin header")
            _count("PasswordResetOriginRejected")
            return _forbidden()
        return app.resolve(event, context)
    finally:
        remaining = MIN_RESPONSE_SECONDS - (time.monotonic() - started)
        if remaining > 0:
            time.sleep(remaining)
