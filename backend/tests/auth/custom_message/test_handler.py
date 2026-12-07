"""Property-based tests for the custom_message Lambda handler.

Tests verify that the handler correctly includes or omits the CloudFront URL
in AdminCreateUser and ForgotPassword emails based on SSM parameter availability,
and that non-enhanced triggers remain unchanged.

Uses hypothesis for property-based testing and unittest.mock for SSM client mocking.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Valid DNS-like domain strings (e.g., "d1234abc.cloudfront.net")
domain_strategy = st.from_regex(
    r"[a-z0-9]{6,14}\.cloudfront\.net",
    fullmatch=True,
)

# Username params: email-like strings
username_strategy = st.from_regex(
    r"[a-z]{3,10}@[a-z]{3,8}\.(com|org|net)",
    fullmatch=True,
)

# Code params: alphanumeric strings (temporary passwords or reset codes)
code_strategy = st.from_regex(
    r"[A-Za-z0-9!@#]{8,20}",
    fullmatch=True,
)

# SSM failure scenarios for fallback tests
ssm_failure_strategy = st.sampled_from(["parameter_not_found", "empty_value", "pending_value"])

# Non-enhanced trigger sources
non_enhanced_trigger_strategy = st.sampled_from(
    [
        "CustomMessage_SignUp",
        "CustomMessage_ResendCode",
        "CustomMessage_UpdateUserAttribute",
        "CustomMessage_VerifyUserAttribute",
        "CustomMessage_Authentication",
    ]
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SSM_PARAM_PATH = "/medialake-test/cloudfront-domain"


def _build_event(
    trigger_source: str,
    code_param: str,
    username_param: str = "",
    email_attr: str = "",
    user_name: str = "test-user",
) -> dict:
    """Build a Cognito Custom Message trigger event."""
    user_attributes: dict = {"sub": "test-sub"}
    if email_attr:
        user_attributes["email"] = email_attr
    return {
        "version": "1",
        "triggerSource": trigger_source,
        "region": "us-east-1",
        "userPoolId": "us-east-1_test",
        "userName": user_name,
        "callerContext": {"awsSdkVersion": "3.0.0", "clientId": "test-client"},
        "request": {
            "codeParameter": code_param,
            "usernameParameter": username_param,
            "userAttributes": user_attributes,
        },
        "response": {},
    }


def _mock_ssm_success(domain: str):
    """Create a mock SSM client that returns the given domain."""
    mock_ssm = MagicMock()
    mock_ssm.get_parameter.return_value = {"Parameter": {"Value": domain}}
    return mock_ssm


def _mock_ssm_failure(failure_type: str):
    """Create a mock SSM client that simulates a failure scenario."""
    mock_ssm = MagicMock()

    if failure_type == "parameter_not_found":
        from botocore.exceptions import ClientError

        mock_ssm.get_parameter.side_effect = ClientError(
            {"Error": {"Code": "ParameterNotFound", "Message": "Parameter not found"}},
            "GetParameter",
        )
    elif failure_type == "empty_value":
        mock_ssm.get_parameter.return_value = {"Parameter": {"Value": ""}}
    elif failure_type == "pending_value":
        mock_ssm.get_parameter.return_value = {"Parameter": {"Value": "PENDING_DEPLOYMENT"}}

    return mock_ssm


def _get_handler():
    """Import handler fresh."""
    import importlib

    import auth.custom_message.handler as mod

    importlib.reload(mod)
    return mod.handler


# ---------------------------------------------------------------------------
# AdminCreateUser email includes CloudFront URL when domain is available
# ---------------------------------------------------------------------------


class TestAdminCreateUserIncludesUrl:
    """AdminCreateUser email includes CloudFront URL when domain is available.

    For any valid CloudFront domain string and any AdminCreateUser Cognito event,
    when the SSM parameter returns that domain, the Lambda's output emailMessage
    SHALL contain an HTML anchor tag with the full HTTPS URL.

    """

    @settings(max_examples=100, deadline=None)
    @given(domain=domain_strategy, username=username_strategy, code=code_strategy)
    def test_email_contains_cloudfront_url(self, domain: str, username: str, code: str):
        """AdminCreateUser email includes CloudFront URL when domain is available"""
        mock_ssm = _mock_ssm_success(domain)

        with patch.dict(os.environ, {"CLOUDFRONT_DOMAIN_SSM_PARAM": SSM_PARAM_PATH}):
            with patch("boto3.client", return_value=mock_ssm):
                handler = _get_handler()
                event = _build_event("CustomMessage_AdminCreateUser", code, username)
                result = handler(event, MagicMock())

        email_message = result["response"]["emailMessage"]
        expected_url = f"https://{domain}"
        assert f'href="{expected_url}"' in email_message, (
            f"Expected href with {expected_url} in email, got: {email_message[:200]}"
        )


# ---------------------------------------------------------------------------
# AdminCreateUser email always contains credentials
# ---------------------------------------------------------------------------


class TestAdminCreateUserContainsCredentials:
    """AdminCreateUser email always contains credentials.

    For any AdminCreateUser Cognito event (regardless of whether CloudFront URL
    is available or not), the Lambda's output emailMessage SHALL contain both
    the username parameter value and the code parameter value (temporary password).

    """

    @settings(max_examples=100, deadline=None)
    @given(domain=domain_strategy, username=username_strategy, code=code_strategy)
    def test_email_contains_credentials_with_url(self, domain: str, username: str, code: str):
        """AdminCreateUser email always contains credentials


        When SSM returns a valid domain, credentials are still present.
        """
        mock_ssm = _mock_ssm_success(domain)

        with patch.dict(os.environ, {"CLOUDFRONT_DOMAIN_SSM_PARAM": SSM_PARAM_PATH}):
            with patch("boto3.client", return_value=mock_ssm):
                handler = _get_handler()
                event = _build_event("CustomMessage_AdminCreateUser", code, username)
                result = handler(event, MagicMock())

        email_message = result["response"]["emailMessage"]
        assert username in email_message, f"Expected username '{username}' in email message"
        assert code in email_message, f"Expected code '{code}' in email message"

    @settings(max_examples=100, deadline=None)
    @given(
        username=username_strategy,
        code=code_strategy,
        failure_type=ssm_failure_strategy,
    )
    def test_email_contains_credentials_without_url(
        self, username: str, code: str, failure_type: str
    ):
        """AdminCreateUser email always contains credentials


        When SSM is unavailable, credentials are still present.
        """
        mock_ssm = _mock_ssm_failure(failure_type)

        with patch.dict(os.environ, {"CLOUDFRONT_DOMAIN_SSM_PARAM": SSM_PARAM_PATH}):
            with patch("boto3.client", return_value=mock_ssm):
                handler = _get_handler()
                event = _build_event("CustomMessage_AdminCreateUser", code, username)
                result = handler(event, MagicMock())

        email_message = result["response"]["emailMessage"]
        assert username in email_message, f"Expected username '{username}' in email message"
        assert code in email_message, f"Expected code '{code}' in email message"


# ---------------------------------------------------------------------------
# AdminCreateUser fallback omits URL when SSM is unavailable
# ---------------------------------------------------------------------------


class TestAdminCreateUserFallbackOmitsUrl:
    """AdminCreateUser fallback omits URL when SSM is unavailable.

    For any AdminCreateUser Cognito event, when the SSM parameter does not exist,
    is empty, or starts with "PENDING", the Lambda's output emailMessage SHALL NOT
    contain any https:// URL link, while still containing the username and password.

    """

    @settings(max_examples=100, deadline=None)
    @given(
        username=username_strategy,
        code=code_strategy,
        failure_type=ssm_failure_strategy,
    )
    def test_fallback_email_omits_url(self, username: str, code: str, failure_type: str):
        mock_ssm = _mock_ssm_failure(failure_type)

        with patch.dict(os.environ, {"CLOUDFRONT_DOMAIN_SSM_PARAM": SSM_PARAM_PATH}):
            with patch("boto3.client", return_value=mock_ssm):
                handler = _get_handler()
                event = _build_event("CustomMessage_AdminCreateUser", code, username)
                result = handler(event, MagicMock())

        email_message = result["response"]["emailMessage"]
        assert "https://" not in email_message, (
            f"Expected no https:// URL in fallback email, got: {email_message[:200]}"
        )
        assert username in email_message, f"Expected username '{username}' in fallback email"
        assert code in email_message, f"Expected code '{code}' in fallback email"


# ---------------------------------------------------------------------------
# ForgotPassword email includes CloudFront URL when domain is available
# ---------------------------------------------------------------------------


class TestForgotPasswordIncludesUrl:
    """ForgotPassword email includes CloudFront URL when domain is available.

    For any valid CloudFront domain string and any ForgotPassword Cognito event,
    when the SSM parameter returns that domain, the Lambda's output emailMessage
    SHALL contain an HTML anchor tag with the full HTTPS URL.

    """

    @settings(max_examples=100, deadline=None)
    @given(domain=domain_strategy, code=code_strategy)
    def test_email_contains_cloudfront_url(self, domain: str, code: str):
        mock_ssm = _mock_ssm_success(domain)

        with patch.dict(os.environ, {"CLOUDFRONT_DOMAIN_SSM_PARAM": SSM_PARAM_PATH}):
            with patch("boto3.client", return_value=mock_ssm):
                handler = _get_handler()
                event = _build_event("CustomMessage_ForgotPassword", code)
                result = handler(event, MagicMock())

        email_message = result["response"]["emailMessage"]
        # The reset email now deep-links to the password-reset screen
        # (login route in mode=reset) rather than the bare site root, so the
        # user lands on the code + new-password form.
        expected_url = f"https://{domain}/login?mode=reset"
        assert f'href="{expected_url}' in email_message, (
            f"Expected reset deep-link {expected_url} in email, got: {email_message[:200]}"
        )


# ---------------------------------------------------------------------------
# ForgotPassword fallback omits URL when SSM is unavailable
# ---------------------------------------------------------------------------


class TestForgotPasswordFallbackOmitsUrl:
    """ForgotPassword fallback omits URL when SSM is unavailable.

    For any ForgotPassword Cognito event, when the SSM parameter does not exist,
    is empty, or starts with "PENDING", the Lambda's output emailMessage SHALL NOT
    contain any https:// URL link, while still containing the reset code.

    """

    @settings(max_examples=100, deadline=None)
    @given(code=code_strategy, failure_type=ssm_failure_strategy)
    def test_fallback_email_omits_url(self, code: str, failure_type: str):
        """ForgotPassword fallback omits URL when SSM is unavailable"""
        mock_ssm = _mock_ssm_failure(failure_type)

        with patch.dict(os.environ, {"CLOUDFRONT_DOMAIN_SSM_PARAM": SSM_PARAM_PATH}):
            with patch("boto3.client", return_value=mock_ssm):
                handler = _get_handler()
                event = _build_event("CustomMessage_ForgotPassword", code)
                result = handler(event, MagicMock())

        email_message = result["response"]["emailMessage"]
        assert "https://" not in email_message, (
            f"Expected no https:// URL in fallback email, got: {email_message[:200]}"
        )
        assert code in email_message, f"Expected code '{code}' in fallback email"


# ---------------------------------------------------------------------------
# Non-enhanced triggers produce unchanged output
# ---------------------------------------------------------------------------


class TestNonEnhancedTriggersUnchanged:
    """Non-enhanced triggers produce unchanged output.

    For any Cognito Custom Message event whose trigger source is NOT
    CustomMessage_AdminCreateUser or CustomMessage_ForgotPassword, the Lambda's
    output SHALL match the existing static template for that trigger source with
    placeholders replaced — no SSM lookup, no URL injection.

    """

    @settings(max_examples=100, deadline=None)
    @given(
        trigger=non_enhanced_trigger_strategy,
        code=code_strategy,
        username=username_strategy,
    )
    def test_static_template_used_no_ssm_call(self, trigger: str, code: str, username: str):
        mock_ssm = MagicMock()

        with patch.dict(os.environ, {"CLOUDFRONT_DOMAIN_SSM_PARAM": SSM_PARAM_PATH}):
            with patch("boto3.client", return_value=mock_ssm):
                handler = _get_handler()
                event = _build_event(trigger, code, username)
                result = handler(event, MagicMock())

        # SSM should NOT have been called for non-enhanced triggers
        mock_ssm.get_parameter.assert_not_called()

        # Import the MESSAGES dict and _code_block helper to verify output matches static template
        from auth.custom_message.handler import MESSAGES, _code_block

        expected_messages = MESSAGES[trigger]
        response = result["response"]

        expected_email = (
            expected_messages["email_message"]
            .replace("{_code_block_}", _code_block(code))
            .replace("{####}", code)
            .replace("{username}", username)
        )
        expected_sms = (
            expected_messages["sms_message"].replace("{####}", code).replace("{username}", username)
        )

        assert response["emailSubject"] == expected_messages["email_subject"], (
            f"Email subject mismatch for trigger {trigger}"
        )
        assert response["emailMessage"] == expected_email, (
            f"Email message mismatch for trigger {trigger}"
        )
        assert response["smsMessage"] == expected_sms, f"SMS message mismatch for trigger {trigger}"


# ---------------------------------------------------------------------------
# Emails show the user's EMAIL, never the internal UUID username
# ---------------------------------------------------------------------------

# Cognito internal usernames in an email-alias pool are opaque UUIDs
uuid_username_strategy = st.uuids().map(str)


class TestEmailsShowEmailNotUuid:
    """Emails display the email attribute, never the UUID username.

    This pool uses sign_in_aliases(email=True, username=False), so Cognito's
    internal ``Username`` (event["userName"]) is an opaque UUID. Invitation
    emails must show the email attribute as the sign-in identifier, and the
    ForgotPassword reset deep-link must prefill the email attribute — not the
    UUID.

    ⚠️ Constraint: for AdminCreateUser, Cognito requires the returned
    emailMessage to contain BOTH the code placeholder and the raw username
    placeholder (request.usernameParameter, e.g. "{username}") or it silently
    falls back to the plain pool invitation template. The handler satisfies
    this by embedding the placeholder in a hidden span while displaying the
    email visibly.
    """

    @settings(max_examples=50, deadline=None)
    @given(
        domain=domain_strategy,
        email=username_strategy,
        code=code_strategy,
        uuid_name=uuid_username_strategy,
    )
    def test_admin_create_user_shows_email_and_keeps_placeholder(
        self, domain: str, email: str, code: str, uuid_name: str
    ):
        """AdminCreateUser email shows the email attribute AND retains the
        Cognito-mandated username placeholder (hidden) so the custom message
        is not discarded."""
        mock_ssm = _mock_ssm_success(domain)

        with patch.dict(os.environ, {"CLOUDFRONT_DOMAIN_SSM_PARAM": SSM_PARAM_PATH}):
            with patch("boto3.client", return_value=mock_ssm):
                handler = _get_handler()
                event = _build_event(
                    "CustomMessage_AdminCreateUser",
                    code,
                    username_param="{username}",  # raw Cognito placeholder token
                    email_attr=email,
                    user_name=uuid_name,  # internal UUID username
                )
                result = handler(event, MagicMock())

        email_message = result["response"]["emailMessage"]
        sms_message = result["response"]["smsMessage"]
        assert email in email_message, "Expected email attribute as the displayed username"
        assert uuid_name not in email_message, "UUID username must not appear in the email"
        # Cognito validation: both placeholders MUST survive in the message
        assert "{username}" in email_message, "Username placeholder required by Cognito"
        assert code in email_message, "Code placeholder required by Cognito"
        # The placeholder must be inside a hidden span, not visibly rendered
        assert 'style="display:none' in email_message, "Placeholder must be hidden"
        # SMS keeps both placeholders too (cannot hide content in SMS)
        assert "{username}" in sms_message and code in sms_message

    @settings(max_examples=25, deadline=None)
    @given(domain=domain_strategy, code=code_strategy, uuid_name=uuid_username_strategy)
    def test_admin_create_user_without_email_falls_back_to_placeholder(
        self, domain: str, code: str, uuid_name: str
    ):
        """Without an email attribute, the visible username falls back to the
        placeholder (Cognito substitutes) rather than fabricating a value."""
        mock_ssm = _mock_ssm_success(domain)

        with patch.dict(os.environ, {"CLOUDFRONT_DOMAIN_SSM_PARAM": SSM_PARAM_PATH}):
            with patch("boto3.client", return_value=mock_ssm):
                handler = _get_handler()
                event = _build_event(
                    "CustomMessage_AdminCreateUser",
                    code,
                    username_param="{username}",
                    user_name=uuid_name,
                )
                result = handler(event, MagicMock())

        email_message = result["response"]["emailMessage"]
        assert "{username}" in email_message
        assert uuid_name not in email_message

    @settings(max_examples=50, deadline=None)
    @given(
        domain=domain_strategy,
        email=username_strategy,
        code=code_strategy,
        uuid_name=uuid_username_strategy,
    )
    def test_forgot_password_prefills_email_not_uuid(
        self, domain: str, email: str, code: str, uuid_name: str
    ):
        """ForgotPassword reset deep-link prefills the email attribute, not the UUID."""
        from urllib.parse import quote

        mock_ssm = _mock_ssm_success(domain)

        with patch.dict(os.environ, {"CLOUDFRONT_DOMAIN_SSM_PARAM": SSM_PARAM_PATH}):
            with patch("boto3.client", return_value=mock_ssm):
                handler = _get_handler()
                event = _build_event(
                    "CustomMessage_ForgotPassword",
                    code,
                    email_attr=email,
                    user_name=uuid_name,  # internal UUID username
                )
                result = handler(event, MagicMock())

        email_message = result["response"]["emailMessage"]
        expected_prefill = f"email={quote(email)}"
        assert expected_prefill in email_message, "Reset link must prefill the email attribute"
        assert uuid_name not in email_message, "UUID username must not appear in the reset email"

    @settings(max_examples=25, deadline=None)
    @given(domain=domain_strategy, code=code_strategy, uuid_name=uuid_username_strategy)
    def test_forgot_password_without_email_attr_omits_prefill(
        self, domain: str, code: str, uuid_name: str
    ):
        """Without an email attribute, the reset link omits the prefill rather than using the UUID."""
        mock_ssm = _mock_ssm_success(domain)

        with patch.dict(os.environ, {"CLOUDFRONT_DOMAIN_SSM_PARAM": SSM_PARAM_PATH}):
            with patch("boto3.client", return_value=mock_ssm):
                handler = _get_handler()
                event = _build_event(
                    "CustomMessage_ForgotPassword",
                    code,
                    user_name=uuid_name,
                )
                result = handler(event, MagicMock())

        email_message = result["response"]["emailMessage"]
        assert "email=" not in email_message, "No email attr → no prefill param"
        assert uuid_name not in email_message, "UUID username must not appear in the reset email"
