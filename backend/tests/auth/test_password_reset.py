"""Public password reset (POST /password-reset/request and /confirm).

The routes answer every email the same way, only accept traffic that came through
CloudFront, and never write an email, code or password to the log.
"""

from __future__ import annotations

import json
import logging

import pytest
from botocore.exceptions import ClientError

EMAIL = "someone@example.com"
SENTINEL_PASSWORD = "Sentinel-Pa55word!"


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": f"{code} message"}}, "Op")


class FakeCognito:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.raise_on: dict[str, ClientError] = {}

    def _call(self, name, kwargs):
        self.calls.append((name, kwargs))
        if name in self.raise_on:
            raise self.raise_on[name]
        return {}

    def forgot_password(self, **kwargs):
        return self._call("forgot_password", kwargs)

    def confirm_forgot_password(self, **kwargs):
        return self._call("confirm_forgot_password", kwargs)

    def describe_user_pool(self, **kwargs):
        self.calls.append(("describe_user_pool", kwargs))
        return {
            "UserPool": {
                "Policies": {
                    "PasswordPolicy": {
                        "MinimumLength": 8,
                        "RequireLowercase": True,
                        "RequireUppercase": True,
                        "RequireNumbers": True,
                        "RequireSymbols": True,
                    }
                }
            }
        }


@pytest.fixture
def reset(monkeypatch):
    monkeypatch.setenv("COGNITO_CLIENT_ID", "web-client")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "us-east-1_pool")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
    from password_reset import handler as module

    cognito = FakeCognito()
    monkeypatch.setattr(module, "_cognito", lambda: cognito)
    module._password_policy.cache_clear()
    monkeypatch.setattr(module, "validate_origin_verify", lambda event: True)
    monkeypatch.setattr(module, "MIN_RESPONSE_SECONDS", 0)
    module.cognito = cognito
    return module


def _event(path: str, body: dict | str) -> dict:
    return {
        "resource": path,
        "path": path,
        "httpMethod": "POST",
        "headers": {"Content-Type": "application/json", "X-Origin-Verify": "x"},
        "requestContext": {"requestId": "r-1", "identity": {"sourceIp": "203.0.113.9"}},
        "body": body if isinstance(body, str) else json.dumps(body),
        "isBase64Encoded": False,
    }


class _Ctx:
    function_name = "password-reset"
    memory_limit_in_mb = 128
    invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:password-reset"
    aws_request_id = "req-1"


def _call(module, path: str, body: dict | str) -> tuple[int, dict]:
    response = module.handler(_event(path, body), _Ctx())
    return response["statusCode"], json.loads(response["body"])


def _confirm_body(**overrides) -> dict:
    return {"email": EMAIL, "code": "123456", "newPassword": SENTINEL_PASSWORD, **overrides}


class TestRequest:
    def test_sends_the_code_through_cognito(self, reset):
        status, body = _call(reset, "/password-reset/request", {"email": EMAIL})
        assert status == 202
        assert body["data"]["message"] == reset.REQUEST_ACCEPTED_MESSAGE
        assert reset.cognito.calls == [
            ("forgot_password", {"ClientId": "web-client", "Username": EMAIL})
        ]

    @pytest.mark.parametrize(
        "code",
        [
            "UserNotFoundException",
            "NotAuthorizedException",  # disabled account
            "InvalidParameterException",  # no verified email
            "LimitExceededException",  # per-account attempt limit
            "CodeDeliveryFailureException",
            "SomethingNewException",
        ],
    )
    def test_answers_every_account_the_same(self, reset, code):
        _, sent = _call(reset, "/password-reset/request", {"email": EMAIL})
        reset.cognito.raise_on["forgot_password"] = _client_error(code)
        status, body = _call(reset, "/password-reset/request", {"email": EMAIL})
        assert status == 202
        assert body["data"] == sent["data"]

    def test_pool_wide_throttling_is_reported(self, reset):
        reset.cognito.raise_on["forgot_password"] = _client_error("TooManyRequestsException")
        status, body = _call(reset, "/password-reset/request", {"email": EMAIL})
        assert status == 429
        assert body["error"]["code"] == "TOO_MANY_ATTEMPTS"

    @pytest.mark.parametrize("payload", [{}, {"email": "not-an-email"}, {"email": EMAIL, "x": 1}])
    def test_rejects_a_malformed_body_without_calling_cognito(self, reset, payload):
        status, _ = _call(reset, "/password-reset/request", payload)
        assert status == 400
        assert reset.cognito.calls == []


class TestConfirm:
    def test_sets_the_new_password(self, reset):
        status, _ = _call(reset, "/password-reset/confirm", _confirm_body())
        assert status == 200
        assert reset.cognito.calls[-1] == (
            "confirm_forgot_password",
            {
                "ClientId": "web-client",
                "Username": EMAIL,
                "ConfirmationCode": "123456",
                "Password": SENTINEL_PASSWORD,
            },
        )

    @pytest.mark.parametrize(
        "code",
        [
            "CodeMismatchException",
            "ExpiredCodeException",
            "UserNotFoundException",
            "NotAuthorizedException",
            "InvalidParameterException",
            "LimitExceededException",
            "TooManyFailedAttemptsException",
        ],
    )
    def test_an_account_problem_reads_as_a_wrong_code(self, reset, code):
        reset.cognito.raise_on["confirm_forgot_password"] = _client_error(code)
        status, body = _call(reset, "/password-reset/confirm", _confirm_body())
        assert status == 400
        assert body["error"]["code"] == "INVALID_CODE"
        assert body["error"]["message"] == reset.INVALID_CODE_MESSAGE

    @pytest.mark.parametrize("weak", ["alllowercase1!", "NoDigits!!", "NoSymbol123", "Sh0rt!"])
    def test_checks_the_password_policy_before_cognito(self, reset, weak):
        status, body = _call(reset, "/password-reset/confirm", _confirm_body(newPassword=weak))
        assert status == 400
        assert body["error"]["code"] == "PASSWORD_POLICY_VIOLATION"
        assert not any(name == "confirm_forgot_password" for name, _ in reset.cognito.calls)

    def test_a_policy_cognito_alone_knows_is_still_a_policy_error(self, reset):
        reset.cognito.raise_on["confirm_forgot_password"] = _client_error(
            "InvalidPasswordException"
        )
        status, body = _call(reset, "/password-reset/confirm", _confirm_body())
        assert (status, body["error"]["code"]) == (400, "PASSWORD_POLICY_VIOLATION")

    def test_pool_wide_throttling_is_reported(self, reset):
        reset.cognito.raise_on["confirm_forgot_password"] = _client_error(
            "TooManyRequestsException"
        )
        status, _ = _call(reset, "/password-reset/confirm", _confirm_body())
        assert status == 429

    @pytest.mark.parametrize("code", ["12ab56", "", "1" * 11])
    def test_rejects_a_malformed_code(self, reset, code):
        status, _ = _call(reset, "/password-reset/confirm", _confirm_body(code=code))
        assert status == 400
        assert reset.cognito.calls == []


class TestEdge:
    def test_requires_the_cloudfront_origin_header(self, reset, monkeypatch):
        monkeypatch.setattr(reset, "validate_origin_verify", lambda event: False)
        status, body = _call(reset, "/password-reset/request", {"email": EMAIL})
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"
        assert reset.cognito.calls == []

    def test_origin_check_fails_closed_without_the_secret(self, monkeypatch):
        """No X_ORIGIN_VERIFY_SECRET_ARN (or an unreadable secret) rejects the request."""
        monkeypatch.delenv("X_ORIGIN_VERIFY_SECRET_ARN", raising=False)
        from shared_utilities import origin_verify

        origin_verify._get_origin_verify_secret.cache_clear()
        assert origin_verify.validate_origin_verify({"headers": {"X-Origin-Verify": "x"}}) is False

    def test_every_reply_takes_the_minimum_time(self, reset, monkeypatch):
        slept: list[float] = []
        monkeypatch.setattr(reset, "MIN_RESPONSE_SECONDS", 1.0)
        monkeypatch.setattr(reset.time, "sleep", slept.append)
        _call(reset, "/password-reset/request", {"email": EMAIL})
        reset.cognito.raise_on["forgot_password"] = _client_error("UserNotFoundException")
        _call(reset, "/password-reset/request", {"email": EMAIL})
        assert len(slept) == 2
        assert all(0.5 < s <= 1.0 for s in slept)

    def test_never_logs_the_email_code_or_password(self, reset, caplog):
        caplog.set_level(logging.DEBUG)
        reset.cognito.raise_on["confirm_forgot_password"] = _client_error("CodeMismatchException")
        _call(reset, "/password-reset/confirm", _confirm_body(code="987654"))
        _call(reset, "/password-reset/confirm", _confirm_body(newPassword="weak"))
        reset.cognito.raise_on["forgot_password"] = _client_error("UserNotFoundException")
        _call(reset, "/password-reset/request", {"email": EMAIL})
        logged = caplog.text
        for secret in (EMAIL, "987654", SENTINEL_PASSWORD, "weak"):
            assert secret not in logged


def test_policy_check_matches_the_pool_policy():
    from password_reset.handler import meets_policy

    policy = FakeCognito().describe_user_pool()["UserPool"]["Policies"]["PasswordPolicy"]
    assert meets_policy("Good-Pa55word", policy)
    assert not meets_policy("good-pa55word", policy)
    assert meets_policy("anything", None)


def test_an_inner_space_counts_as_a_symbol_like_cognito():
    from password_reset.handler import meets_policy

    policy = FakeCognito().describe_user_pool()["UserPool"]["Policies"]["PasswordPolicy"]
    assert meets_policy("Good Pa55word", policy)
    # Leading or trailing spaces are not special characters for Cognito.
    assert not meets_policy(" GoodPa55word ", policy)
