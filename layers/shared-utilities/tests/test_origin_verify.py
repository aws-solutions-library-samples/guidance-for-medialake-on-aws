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


class TestPrivateApiFrontDoor:
    """``network.private_deployment``: the execute-api VPC endpoint is the front door."""

    @staticmethod
    def _through(vpce_id):
        return {"headers": {}, "requestContext": {"identity": {"vpceId": vpce_id}}}

    def test_the_expected_endpoint_passes_without_the_header(self, monkeypatch):
        monkeypatch.setenv("ORIGIN_VPC_ENDPOINT_ID", "vpce-0abc")
        assert validate_origin_verify(self._through("vpce-0abc")) is True

    def test_another_endpoint_is_refused(self, monkeypatch):
        monkeypatch.setenv("ORIGIN_VPC_ENDPOINT_ID", "vpce-0abc")
        assert validate_origin_verify(self._through("vpce-0other")) is False

    def test_no_endpoint_in_the_request_is_refused(self, monkeypatch):
        monkeypatch.setenv("ORIGIN_VPC_ENDPOINT_ID", "vpce-0abc")
        assert validate_origin_verify({"headers": {}, "requestContext": {}}) is False

    def test_unset_variable_keeps_the_path_closed(self, monkeypatch):
        """Public mode: a request claiming any endpoint still needs the header."""
        monkeypatch.delenv("ORIGIN_VPC_ENDPOINT_ID", raising=False)
        assert validate_origin_verify(self._through("vpce-0abc")) is False
        assert validate_origin_verify(self._through("")) is False

    def test_empty_variable_is_unset(self, monkeypatch):
        monkeypatch.setenv("ORIGIN_VPC_ENDPOINT_ID", "  ")
        assert validate_origin_verify(self._through("")) is False

    @patch("shared_utilities.origin_verify._get_origin_verify_secret")
    def test_the_header_still_works_in_private_mode(self, mock_secret, monkeypatch):
        monkeypatch.setenv("ORIGIN_VPC_ENDPOINT_ID", "vpce-0abc")
        mock_secret.return_value = "s"
        assert validate_origin_verify({"headers": {"X-Origin-Verify": "s"}}) is True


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
