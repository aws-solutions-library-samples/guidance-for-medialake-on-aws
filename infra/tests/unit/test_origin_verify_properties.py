"""Property-based tests for X-Origin-Verify validation.

**X-Origin-Verify Validation**

These tests verify that:
- Missing X-Origin-Verify header returns 403
- Invalid X-Origin-Verify header returns 403
- Valid X-Origin-Verify header proceeds with request processing
"""

import json
import os
from unittest.mock import MagicMock, patch

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st


class TestOriginVerifyValidation:
    """Property tests for X-Origin-Verify header validation."""

    @pytest.fixture(autouse=True)
    def setup_environment(self):
        """Set up environment variables for tests."""
        # Clear the LRU cache before each test
        from shared_utilities.origin_verify import _get_origin_verify_secret

        _get_origin_verify_secret.cache_clear()

        # Set the environment variable
        os.environ["X_ORIGIN_VERIFY_SECRET_ARN"] = (
            "arn:aws:secretsmanager:us-east-1:123456789012:secret:test-secret"
        )
        yield
        # Clean up
        if "X_ORIGIN_VERIFY_SECRET_ARN" in os.environ:
            del os.environ["X_ORIGIN_VERIFY_SECRET_ARN"]
        _get_origin_verify_secret.cache_clear()

    @settings(max_examples=100)
    @given(
        method=st.sampled_from(["GET", "POST", "PUT", "PATCH", "DELETE"]),
        path=st.text(min_size=1, max_size=100, alphabet="abcdefghijklmnopqrstuvwxyz/"),
    )
    def test_missing_header_returns_403(self, method: str, path: str):
        """
        Missing X-Origin-Verify header returns 403.

        For any API request without the X-Origin-Verify header,
        the validation SHALL return False and the decorator SHALL
        return a 403 Forbidden response.

        """
        from shared_utilities.origin_verify import validate_origin_verify

        # Create event without X-Origin-Verify header
        event = {
            "httpMethod": method,
            "path": f"/{path}",
            "headers": {
                "Content-Type": "application/json",
                "Authorization": "Bearer token123",
            },
            "body": None,
        }

        # Validation should return False
        assert validate_origin_verify(event) is False

    @settings(max_examples=100, deadline=None)
    @given(
        method=st.sampled_from(["GET", "POST", "PUT", "PATCH", "DELETE"]),
        invalid_value=st.text(min_size=0, max_size=100).filter(
            lambda x: x != "correct_secret_value"
        ),
    )
    def test_invalid_header_returns_403(self, method: str, invalid_value: str):
        """
        Invalid X-Origin-Verify header returns 403.

        For any API request with an X-Origin-Verify header that does not
        match the expected secret value, the validation SHALL return False
        and the decorator SHALL return a 403 Forbidden response.

        """
        from shared_utilities.origin_verify import validate_origin_verify

        # Mock Secrets Manager to return a known secret
        mock_response = {
            "SecretString": json.dumps({"headerValue": "correct_secret_value"})
        }  # pragma: allowlist secret

        with patch("boto3.client") as mock_boto:
            mock_client = MagicMock()
            mock_client.get_secret_value.return_value = mock_response
            mock_boto.return_value = mock_client

            # Create event with invalid X-Origin-Verify header
            event = {
                "httpMethod": method,
                "path": "/test",
                "headers": {
                    "Content-Type": "application/json",
                    "X-Origin-Verify": invalid_value,
                },
                "body": None,
            }

            # Validation should return False for invalid values
            result = validate_origin_verify(event)
            assert result is False

    @settings(max_examples=100)
    @given(
        method=st.sampled_from(["GET", "POST", "PUT", "PATCH", "DELETE"]),
        path=st.text(min_size=1, max_size=50, alphabet="abcdefghijklmnopqrstuvwxyz/"),
    )
    def test_valid_header_proceeds(self, method: str, path: str):
        """
        Valid X-Origin-Verify header proceeds with request.

        For any API request with a valid X-Origin-Verify header that matches
        the expected secret value, the validation SHALL return True and the
        decorator SHALL proceed with request processing.

        """
        from shared_utilities.origin_verify import _get_origin_verify_secret, validate_origin_verify

        # Clear cache to ensure fresh lookup
        _get_origin_verify_secret.cache_clear()

        # Mock Secrets Manager to return a known secret
        secret_value = "test_secret_12345"  # pragma: allowlist secret
        mock_response = {"SecretString": json.dumps({"headerValue": secret_value})}

        with patch("boto3.client") as mock_boto:
            mock_client = MagicMock()
            mock_client.get_secret_value.return_value = mock_response
            mock_boto.return_value = mock_client

            # Create event with valid X-Origin-Verify header
            event = {
                "httpMethod": method,
                "path": f"/{path}",
                "headers": {
                    "Content-Type": "application/json",
                    "X-Origin-Verify": secret_value,
                },
                "body": None,
            }

            # Validation should return True
            result = validate_origin_verify(event)
            assert result is True

    @settings(max_examples=50)
    @given(
        header_case=st.sampled_from(
            ["X-Origin-Verify", "x-origin-verify", "X-ORIGIN-VERIFY", "x-Origin-Verify"]
        ),
    )
    def test_header_case_insensitive(self, header_case: str):
        """
        Header name matching is case-insensitive.

        The X-Origin-Verify header validation SHALL be case-insensitive
        as per HTTP header standards.

        """
        from shared_utilities.origin_verify import _get_origin_verify_secret, validate_origin_verify

        # Clear cache
        _get_origin_verify_secret.cache_clear()

        secret_value = "case_test_secret"  # pragma: allowlist secret
        mock_response = {"SecretString": json.dumps({"headerValue": secret_value})}

        with patch("boto3.client") as mock_boto:
            mock_client = MagicMock()
            mock_client.get_secret_value.return_value = mock_response
            mock_boto.return_value = mock_client

            # Create event with header in various cases
            event = {
                "httpMethod": "GET",
                "path": "/test",
                "headers": {
                    header_case: secret_value,
                },
                "body": None,
            }

            # Validation should succeed regardless of header case
            result = validate_origin_verify(event)
            assert result is True


class TestOriginVerifyDecorator:
    """Tests for the require_origin_verify decorator."""

    @pytest.fixture(autouse=True)
    def setup_environment(self):
        """Set up environment variables for tests."""
        from shared_utilities.origin_verify import _get_origin_verify_secret

        _get_origin_verify_secret.cache_clear()
        os.environ["X_ORIGIN_VERIFY_SECRET_ARN"] = (
            "arn:aws:secretsmanager:us-east-1:123456789012:secret:test-secret"
        )
        yield
        if "X_ORIGIN_VERIFY_SECRET_ARN" in os.environ:
            del os.environ["X_ORIGIN_VERIFY_SECRET_ARN"]
        _get_origin_verify_secret.cache_clear()

    def test_decorator_returns_403_for_missing_header(self):
        """Decorator returns 403 when X-Origin-Verify header is missing."""
        from shared_utilities.origin_verify import require_origin_verify

        @require_origin_verify
        def handler(event, context):
            return {"statusCode": 200, "body": "success"}

        event = {"headers": {"Content-Type": "application/json"}}
        context = MagicMock()

        response = handler(event, context)

        assert response["statusCode"] == 403
        body = json.loads(response["body"])
        assert body["error"]["code"] == "FORBIDDEN"

    def test_decorator_proceeds_for_valid_header(self):
        """Decorator proceeds when X-Origin-Verify header is valid."""
        from shared_utilities.origin_verify import _get_origin_verify_secret, require_origin_verify

        _get_origin_verify_secret.cache_clear()

        secret_value = "valid_secret"  # pragma: allowlist secret
        mock_response = {"SecretString": json.dumps({"headerValue": secret_value})}

        with patch("boto3.client") as mock_boto:
            mock_client = MagicMock()
            mock_client.get_secret_value.return_value = mock_response
            mock_boto.return_value = mock_client

            @require_origin_verify
            def handler(event, context):
                return {"statusCode": 200, "body": json.dumps({"data": True})}

            event = {"headers": {"X-Origin-Verify": secret_value}}
            context = MagicMock()

            response = handler(event, context)

            assert response["statusCode"] == 200
            body = json.loads(response["body"])
            assert body["data"] is True

    def test_decorator_handles_null_headers(self):
        """Decorator handles events with null headers gracefully."""
        from shared_utilities.origin_verify import require_origin_verify

        @require_origin_verify
        def handler(event, context):
            return {"statusCode": 200, "body": "success"}

        event = {"headers": None}
        context = MagicMock()

        response = handler(event, context)

        assert response["statusCode"] == 403

    def test_decorator_handles_missing_headers_key(self):
        """Decorator handles events without headers key gracefully."""
        from shared_utilities.origin_verify import require_origin_verify

        @require_origin_verify
        def handler(event, context):
            return {"statusCode": 200, "body": "success"}

        event = {}
        context = MagicMock()

        response = handler(event, context)

        assert response["statusCode"] == 403


class TestSecretCaching:
    """Tests for secret caching behavior."""

    @pytest.fixture(autouse=True)
    def setup_environment(self):
        """Set up environment variables for tests."""
        from shared_utilities.origin_verify import _get_origin_verify_secret

        _get_origin_verify_secret.cache_clear()
        os.environ["X_ORIGIN_VERIFY_SECRET_ARN"] = (
            "arn:aws:secretsmanager:us-east-1:123456789012:secret:test-secret"
        )
        yield
        if "X_ORIGIN_VERIFY_SECRET_ARN" in os.environ:
            del os.environ["X_ORIGIN_VERIFY_SECRET_ARN"]
        _get_origin_verify_secret.cache_clear()

    def test_secret_is_cached(self):
        """Secret is fetched once and cached for subsequent calls."""
        from shared_utilities.origin_verify import _get_origin_verify_secret, validate_origin_verify

        _get_origin_verify_secret.cache_clear()

        secret_value = "cached_secret"  # pragma: allowlist secret
        mock_response = {"SecretString": json.dumps({"headerValue": secret_value})}

        with patch("boto3.client") as mock_boto:
            mock_client = MagicMock()
            mock_client.get_secret_value.return_value = mock_response
            mock_boto.return_value = mock_client

            # First call
            event1 = {"headers": {"X-Origin-Verify": secret_value}}
            validate_origin_verify(event1)

            # Second call
            event2 = {"headers": {"X-Origin-Verify": secret_value}}
            validate_origin_verify(event2)

            # Third call
            event3 = {"headers": {"X-Origin-Verify": secret_value}}
            validate_origin_verify(event3)

            # Secrets Manager should only be called once due to caching
            assert mock_client.get_secret_value.call_count == 1

    def test_missing_env_var_raises_error(self):
        """Missing environment variable raises ValueError."""
        from shared_utilities.origin_verify import _get_origin_verify_secret

        _get_origin_verify_secret.cache_clear()

        # Remove the environment variable
        del os.environ["X_ORIGIN_VERIFY_SECRET_ARN"]

        with pytest.raises(ValueError, match="X_ORIGIN_VERIFY_SECRET_ARN"):
            _get_origin_verify_secret()
