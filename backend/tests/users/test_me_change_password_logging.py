"""POST /me/account/change-password never writes a password or the token to the log.

Runs the real Me handler (``handler.handler``, so ``api_middleware`` and its log
redaction are in play) with sentinel values and inspects what the function's own
Powertools logger actually wrote. Cognito is stubbed; nothing leaves the process.
"""

from __future__ import annotations

import io
import json
from unittest.mock import MagicMock, patch

import pytest

NEW_PASSWORD = "N3w-Sentinel-Passw0rd!"
OLD_PASSWORD = "0ld-Sentinel-Passw0rd!"
ACCESS_TOKEN = "eyJraWQiOiJzZW50aW5lbCJ9.eyJzdWIiOiJ1LTEifQ.c2VudGluZWwtc2lnbmF0dXJl"


def _event() -> dict:
    return {
        "resource": "/me/{proxy+}",
        "path": "/me/account/change-password",
        "httpMethod": "POST",
        "headers": {"Authorization": f"Bearer {ACCESS_TOKEN}", "Content-Type": "application/json"},
        "requestContext": {
            "requestId": "r-1",
            "authorizer": {"userId": "u-1", "tenantId": "t-1", "principalType": "user"},
            "identity": {"sourceIp": "127.0.0.1"},
        },
        "body": json.dumps({"currentPassword": OLD_PASSWORD, "newPassword": NEW_PASSWORD}),
        "isBase64Encoded": False,
    }


def _lambda_context() -> MagicMock:
    ctx = MagicMock()
    ctx.function_name = "users-api"
    ctx.memory_limit_in_mb = 512
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:users-api"
    ctx.aws_request_id = "req-1"
    return ctx


@pytest.fixture
def me_handler_and_log(monkeypatch):
    import handler as me_handler
    from routes import me_account as account

    stream = io.StringIO()
    log_handler = me_handler.logger.registered_handler
    original = log_handler.setStream(stream)
    cognito = MagicMock()
    cognito.exceptions.NotAuthorizedException = type("NotAuthorized", (Exception,), {})
    cognito.exceptions.InvalidPasswordException = type("InvalidPassword", (Exception,), {})
    try:
        with patch.object(account, "_get_cognito", return_value=cognito):
            yield me_handler, stream, cognito, monkeypatch
    finally:
        log_handler.setStream(original)


def test_change_password_logs_no_credential(me_handler_and_log):
    # POWERTOOLS_LOGGER_LOG_EVENT is read when the handler is decorated (cold
    # start), so the "event logging switched on" case is covered at the middleware
    # level in layers/shared-utilities/tests/test_log_redaction.py.
    me_handler, stream, cognito, _ = me_handler_and_log

    response = me_handler.handler(_event(), _lambda_context())

    assert response["statusCode"] == 200
    # Cognito still receives the real values.
    cognito.change_password.assert_called_once_with(
        PreviousPassword=OLD_PASSWORD, ProposedPassword=NEW_PASSWORD, AccessToken=ACCESS_TOKEN
    )
    output = stream.getvalue()
    assert output, "the handler should have logged something (access record at least)"
    for secret in (NEW_PASSWORD, OLD_PASSWORD, ACCESS_TOKEN):
        assert secret not in output


def test_change_password_request_never_renders_its_secrets():
    from me_models import ChangePasswordRequest

    request = ChangePasswordRequest.model_validate(
        {"currentPassword": OLD_PASSWORD, "newPassword": NEW_PASSWORD}
    )
    rendered = " ".join(
        [
            str(request),
            repr(request),
            request.model_dump_json(),
            json.dumps(request.model_dump(mode="json")),
        ]
    )
    assert OLD_PASSWORD not in rendered and NEW_PASSWORD not in rendered
    assert request.newPassword.get_secret_value() == NEW_PASSWORD


def test_change_password_request_still_rejects_reuse_and_short_passwords():
    from me_models import ChangePasswordRequest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ChangePasswordRequest.model_validate(
            {"currentPassword": NEW_PASSWORD, "newPassword": NEW_PASSWORD}
        )
    with pytest.raises(ValidationError):
        ChangePasswordRequest.model_validate({"currentPassword": "x", "newPassword": "short"})
