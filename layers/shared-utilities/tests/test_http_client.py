"""Tests for http_client module — HttpClient, RetryPolicy, HttpResponse, URL building."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import requests
from shared_utilities.http_client import (
    RETRY_AGGRESSIVE,
    RETRY_BACKGROUND,
    RETRY_CONSERVATIVE,
    RETRY_DISABLED,
    HttpClient,
    HttpClientConfig,
    HttpResponse,
    RetryPolicy,
    _sanitize_headers,
    _sanitize_url,
)


class TestRetryPolicy:
    """Test RetryPolicy configuration and presets."""

    def test_defaults(self):
        p = RetryPolicy()
        assert p.max_attempts == 3
        assert p.jitter is True

    def test_no_retry(self):
        p = RetryPolicy.no_retry()
        assert p.max_attempts == 1

    def test_aggressive(self):
        p = RetryPolicy.aggressive()
        assert p.max_attempts == 5

    def test_conservative(self):
        p = RetryPolicy.conservative()
        assert p.max_attempts == 2

    def test_background(self):
        p = RetryPolicy.background()
        assert p.min_remaining_ms_for_retry == 10_000

    def test_module_constants(self):
        assert RETRY_DISABLED.max_attempts == 1
        assert RETRY_AGGRESSIVE.max_attempts == 5
        assert RETRY_CONSERVATIVE.max_attempts == 2
        assert RETRY_BACKGROUND.max_attempts == 2


class TestHttpClientConfig:
    """Test HttpClientConfig defaults."""

    def test_defaults(self):
        cfg = HttpClientConfig(service_name="test")
        assert cfg.timeout_seconds == 10
        assert cfg.propagate_context is True
        assert cfg.pool_connections == 10


class TestHttpResponse:
    """Test HttpResponse wrapper."""

    def test_ok_property(self):
        r = HttpResponse(status_code=200, headers={}, body="", elapsed_ms=10, attempts=1)
        assert r.ok is True

    def test_not_ok(self):
        r = HttpResponse(status_code=404, headers={}, body="", elapsed_ms=10, attempts=1)
        assert r.ok is False

    def test_json_parsing(self):
        r = HttpResponse(
            status_code=200, headers={}, body='{"key": "val"}', elapsed_ms=10, attempts=1
        )
        assert r.json() == {"key": "val"}

    def test_json_invalid_raises(self):
        r = HttpResponse(status_code=200, headers={}, body="not json", elapsed_ms=10, attempts=1)
        with pytest.raises(ValueError):
            r.json()

    def test_from_requests_response(self):
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.headers = {"Content-Type": "application/json"}
        mock_resp.text = '{"ok": true}'
        result = HttpResponse.from_requests_response(mock_resp, elapsed_ms=50.0, attempts=2)
        assert result.status_code == 200
        assert result.attempts == 2


class TestSanitizeHeaders:
    """Test header sanitization for logging."""

    def test_redacts_authorization(self):
        result = _sanitize_headers({"Authorization": "Bearer secret123"})
        assert result["Authorization"] == "***REDACTED***"

    def test_preserves_safe_headers(self):
        result = _sanitize_headers({"Content-Type": "application/json"})
        assert result["Content-Type"] == "application/json"

    def test_redacts_api_key(self):
        result = _sanitize_headers({"X-Api-Key": "key123"})
        assert result["X-Api-Key"] == "***REDACTED***"

    def test_redacts_the_caller_proof(self):
        # A bearer credential until it expires: never written to a log.
        result = _sanitize_headers(
            {"X-ML-Caller-Proof": "https://sts.amazonaws.com/?X-Amz-Signature=s"}
        )
        assert result["X-ML-Caller-Proof"] == "***REDACTED***"

    def test_redacts_the_identity_proof(self):
        # A bearer credential for its lifetime: never written to a log.
        result = _sanitize_headers(
            {"X-ML-Identity-Proof": "Action=GetCallerIdentity&X-Amz-Signature=s"}
        )
        assert result["X-ML-Identity-Proof"] == "***REDACTED***"


class TestSanitizeUrl:
    """Test URL sanitization for logging."""

    def test_masks_token_param(self):
        result = _sanitize_url("https://api.example.com/path?token=secret123&page=1")
        assert "secret123" not in result
        assert "page=1" in result

    def test_no_params_unchanged(self):
        url = "https://api.example.com/path"
        assert _sanitize_url(url) == url


class TestHttpClientUrlBuilding:
    """Test HttpClient URL building."""

    def test_build_url_with_base(self):
        client = HttpClient(HttpClientConfig(service_name="test", base_url="https://api.com"))
        assert client._build_url("/items") == "https://api.com/items"

    def test_build_url_strips_trailing_slash(self):
        client = HttpClient(HttpClientConfig(service_name="test", base_url="https://api.com/"))
        assert client._build_url("/items") == "https://api.com/items"

    def test_build_url_no_base(self):
        client = HttpClient(HttpClientConfig(service_name="test", base_url=""))
        assert client._build_url("/items") == "/items"

    def test_build_url_adds_leading_slash(self):
        client = HttpClient(HttpClientConfig(service_name="test", base_url="https://api.com"))
        assert client._build_url("items") == "https://api.com/items"


class TestHttpClientHeaders:
    """Test HttpClient header building."""

    def test_merges_default_headers(self):
        client = HttpClient(
            HttpClientConfig(
                service_name="test",
                default_headers={"X-Custom": "val"},
                propagate_context=False,
            )
        )
        headers = client._build_headers(None)
        assert headers["X-Custom"] == "val"

    def test_extra_headers_override(self):
        client = HttpClient(
            HttpClientConfig(
                service_name="test",
                default_headers={"X-Custom": "default"},
                propagate_context=False,
            )
        )
        headers = client._build_headers({"X-Custom": "override"})
        assert headers["X-Custom"] == "override"


class TestHttpClientLambdaContext:
    """Test Lambda context awareness."""

    def test_set_lambda_context(self):
        client = HttpClient(HttpClientConfig(service_name="test"))
        mock_ctx = MagicMock()
        client.set_lambda_context(mock_ctx)
        assert client._lambda_context is mock_ctx

    def test_has_sufficient_time_no_context(self):
        client = HttpClient(HttpClientConfig(service_name="test"))
        assert client._has_sufficient_time(RetryPolicy()) is True

    def test_has_sufficient_time_enough(self):
        client = HttpClient(HttpClientConfig(service_name="test"))
        mock_ctx = MagicMock()
        mock_ctx.get_remaining_time_in_millis.return_value = 30_000
        client.set_lambda_context(mock_ctx)
        assert client._has_sufficient_time(RetryPolicy()) is True

    def test_has_insufficient_time(self):
        client = HttpClient(HttpClientConfig(service_name="test"))
        mock_ctx = MagicMock()
        mock_ctx.get_remaining_time_in_millis.return_value = 1_000
        client.set_lambda_context(mock_ctx)
        assert client._has_sufficient_time(RetryPolicy()) is False


class TestHttpClientClose:
    """Test session cleanup."""

    def test_close(self):
        client = HttpClient(HttpClientConfig(service_name="test"))
        client.close()
        # Should not raise


class TestHttpClientRedirects:
    """``follow_redirects`` reaches ``requests`` and an unfollowed 3xx is an error."""

    @staticmethod
    def _response(status: int) -> requests.Response:
        response = requests.Response()
        response.status_code = status
        response._content = b""
        response.headers["Location"] = "https://elsewhere.example.com/"
        return response

    def test_default_follows_redirects(self):
        client = HttpClient(HttpClientConfig(service_name="test", base_url="https://a.example.com"))
        assert client._config.follow_redirects is True
        client._session.request = MagicMock(return_value=self._response(200))
        client.get("x")
        assert client._session.request.call_args.kwargs["allow_redirects"] is True

    def test_unfollowed_redirect_raises_without_retry(self):
        from shared_utilities.http_exceptions import HttpUnexpectedError

        client = HttpClient(
            HttpClientConfig(
                service_name="test",
                base_url="https://a.example.com",
                follow_redirects=False,
                retry_policy=RetryPolicy(max_attempts=3, base_delay_seconds=0),
            )
        )
        client._session.request = MagicMock(return_value=self._response(302))
        with pytest.raises(HttpUnexpectedError) as caught:
            client.get("x")
        assert caught.value.upstream_status_code == 302
        assert client._session.request.call_count == 1
        assert client._session.request.call_args.kwargs["allow_redirects"] is False
