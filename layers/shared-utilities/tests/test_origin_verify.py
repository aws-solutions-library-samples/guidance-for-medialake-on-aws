"""Tests for origin_verify module — X-Origin-Verify header validation."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from shared_utilities.origin_verify import (
    _get_origin_verify_secret,
    require_origin_verify,
    validate_origin_verify,
)


@pytest.fixture(autouse=True)
def _clear_secret_cache():
    """Clear the LRU cache between tests."""
    _get_origin_verify_secret.cache_clear()
    yield
    _get_origin_verify_secret.cache_clear()


class TestValidateOriginVerify:
    """Test validate_origin_verify function."""

    @patch("shared_utilities.origin_verify._get_origin_verify_secret")
    def test_valid_header(self, mock_secret):
        mock_secret.return_value = "my-secret-value"
        event = {"headers": {"X-Origin-Verify": "my-secret-value"}}
        assert validate_origin_verify(event) is True

    @patch("shared_utilities.origin_verify._get_origin_verify_secret")
    def test_invalid_header(self, mock_secret):
        mock_secret.return_value = "my-secret-value"
        event = {"headers": {"X-Origin-Verify": "wrong-value"}}
        assert validate_origin_verify(event) is False

    def test_missing_header(self):
        event = {"headers": {"Content-Type": "application/json"}}
        assert validate_origin_verify(event) is False

    def test_no_headers(self):
        event = {"headers": None}
        assert validate_origin_verify(event) is False

    @patch("shared_utilities.origin_verify._get_origin_verify_secret")
    def test_case_insensitive_header(self, mock_secret):
        mock_secret.return_value = "secret"
        event = {"headers": {"x-origin-verify": "secret"}}
        assert validate_origin_verify(event) is True

    @patch("shared_utilities.origin_verify._get_origin_verify_secret", side_effect=Exception("err"))
    def test_exception_returns_false(self, mock_secret):
        event = {"headers": {"X-Origin-Verify": "anything"}}
        assert validate_origin_verify(event) is False


class TestRequireOriginVerify:
    """Test require_origin_verify decorator."""

    @patch("shared_utilities.origin_verify._get_origin_verify_secret")
    def test_allows_valid_request(self, mock_secret):
        mock_secret.return_value = "secret"

        @require_origin_verify
        def handler(event, context):
            return {"statusCode": 200}

        event = {"headers": {"X-Origin-Verify": "secret"}}
        result = handler(event, None)
        assert result["statusCode"] == 200

    @patch("shared_utilities.origin_verify._get_origin_verify_secret")
    def test_blocks_invalid_request(self, mock_secret):
        mock_secret.return_value = "secret"

        @require_origin_verify
        def handler(event, context):
            return {"statusCode": 200}

        event = {"headers": {}}
        result = handler(event, None)
        assert result["statusCode"] == 403
        body = json.loads(result["body"])
        assert body["error"]["code"] == "FORBIDDEN"

    @patch("shared_utilities.origin_verify._get_origin_verify_secret")
    def test_preserves_function_name(self, mock_secret):
        mock_secret.return_value = "secret"

        @require_origin_verify
        def my_handler(event, context):
            return {"statusCode": 200}

        assert my_handler.__name__ == "my_handler"
