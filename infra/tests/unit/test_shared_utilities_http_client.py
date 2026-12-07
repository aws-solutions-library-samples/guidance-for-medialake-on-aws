"""Tests for shared_utilities.http_client module.

Covers RetryPolicy, HttpClientConfig, HttpResponse, HttpClient initialisation,
request execution, retry behaviour, exponential backoff, Lambda time awareness,
correlation header injection, convenience methods, error classification, and
logging sanitisation.

All HTTP calls are mocked via ``unittest.mock`` — no real network traffic.
"""

from __future__ import annotations

import dataclasses
from unittest.mock import MagicMock, patch

import pytest
import requests
from hypothesis import given, settings
from hypothesis import strategies as st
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
from shared_utilities.http_exceptions import (
    HttpBadRequestError,
    HttpClientError,
    HttpConflictError,
    HttpNetworkError,
    HttpNotFoundError,
    HttpServerError,
    HttpTimeoutError,
    HttpTooManyRequestsError,
    HttpUnauthorizedError,
)
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_mock_response(
    *,
    status_code: int = 200,
    body: str = '{"ok": true}',
    headers: dict[str, str] | None = None,
    ok: bool | None = None,
    elapsed_seconds: float = 0.05,
) -> MagicMock:
    """Build a mock ``requests.Response``."""
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.text = body
    resp.headers = headers or {}
    resp.ok = ok if ok is not None else (200 <= status_code < 300)
    resp.elapsed = MagicMock()
    resp.elapsed.total_seconds.return_value = elapsed_seconds
    resp.json.return_value = {"ok": True} if body == '{"ok": true}' else {}
    return resp


def _make_client(
    *,
    base_url: str = "https://api.example.com",
    service_name: str = "test-service",
    timeout_seconds: int = 10,
    retry_policy: RetryPolicy | None = None,
    propagate_context: bool = True,
    lambda_context: MagicMock | None = None,
    default_headers: dict[str, str] | None = None,
) -> HttpClient:
    """Build an HttpClient with default test config."""
    config = HttpClientConfig(
        service_name=service_name,
        base_url=base_url,
        timeout_seconds=timeout_seconds,
        retry_policy=retry_policy or RetryPolicy(),
        propagate_context=propagate_context,
        default_headers=default_headers or {},
    )
    return HttpClient(config=config, lambda_context=lambda_context)


# ---------------------------------------------------------------------------
# RetryPolicy tests
# ---------------------------------------------------------------------------


class TestRetryPolicy:
    """Test RetryPolicy dataclass and pre-built policies."""

    def test_default_values(self) -> None:
        """Default RetryPolicy has expected values."""
        policy = RetryPolicy()
        assert policy.max_attempts == 3
        assert policy.base_delay_seconds == 0.5
        assert policy.max_delay_seconds == 10.0
        assert policy.jitter is True
        assert 429 in policy.retryable_status_codes
        assert 500 in policy.retryable_status_codes
        assert 502 in policy.retryable_status_codes
        assert 503 in policy.retryable_status_codes
        assert 504 in policy.retryable_status_codes
        assert "GET" in policy.retryable_methods
        assert "HEAD" in policy.retryable_methods
        assert "PUT" in policy.retryable_methods
        assert "DELETE" in policy.retryable_methods
        assert "OPTIONS" in policy.retryable_methods
        assert "POST" not in policy.retryable_methods
        assert policy.min_remaining_ms_for_retry == 5000

    def test_no_retry(self) -> None:
        """no_retry() creates a single-attempt policy."""
        policy = RetryPolicy.no_retry()
        assert policy.max_attempts == 1

    def test_aggressive(self) -> None:
        """aggressive() creates a 5-attempt policy with short delay."""
        policy = RetryPolicy.aggressive()
        assert policy.max_attempts == 5
        assert policy.base_delay_seconds == 0.25

    def test_conservative(self) -> None:
        """conservative() creates a 2-attempt policy with longer backoff."""
        policy = RetryPolicy.conservative()
        assert policy.max_attempts == 2
        assert policy.base_delay_seconds == 1.0
        assert policy.max_delay_seconds == 5.0

    def test_background(self) -> None:
        """background() creates a fail-fast policy for platform-retried handlers."""
        policy = RetryPolicy.background()
        assert policy.max_attempts == 2
        assert policy.base_delay_seconds == 0.5
        assert policy.max_delay_seconds == 3.0
        assert policy.min_remaining_ms_for_retry == 10_000

    def test_frozen_dataclass(self) -> None:
        """RetryPolicy is frozen — attributes cannot be modified."""
        policy = RetryPolicy()
        with pytest.raises(dataclasses.FrozenInstanceError):
            policy.max_attempts = 10  # type: ignore[misc]

    def test_custom_policy(self) -> None:
        """Custom policy with all parameters."""
        policy = RetryPolicy(
            max_attempts=4,
            base_delay_seconds=0.1,
            max_delay_seconds=2.0,
            jitter=False,
            retryable_status_codes=frozenset({500}),
            retryable_methods=frozenset({"GET", "POST"}),
            min_remaining_ms_for_retry=3000,
        )
        assert policy.max_attempts == 4
        assert policy.base_delay_seconds == 0.1
        assert policy.max_delay_seconds == 2.0
        assert policy.jitter is False
        assert policy.retryable_status_codes == frozenset({500})
        assert policy.retryable_methods == frozenset({"GET", "POST"})
        assert policy.min_remaining_ms_for_retry == 3000

    def test_module_level_constants(self) -> None:
        """Module-level retry policy constants are correct types."""
        assert isinstance(RETRY_DISABLED, RetryPolicy)
        assert isinstance(RETRY_AGGRESSIVE, RetryPolicy)
        assert isinstance(RETRY_CONSERVATIVE, RetryPolicy)
        assert isinstance(RETRY_BACKGROUND, RetryPolicy)
        assert RETRY_DISABLED.max_attempts == 1
        assert RETRY_AGGRESSIVE.max_attempts == 5


# ---------------------------------------------------------------------------
# HttpClientConfig tests
# ---------------------------------------------------------------------------


class TestHttpClientConfig:
    """Test HttpClientConfig dataclass."""

    def test_default_values(self) -> None:
        """HttpClientConfig has sensible defaults."""
        cfg = HttpClientConfig(service_name="my-svc")
        assert cfg.service_name == "my-svc"
        assert cfg.base_url == ""
        assert cfg.timeout_seconds == 10
        assert cfg.default_headers == {}
        assert isinstance(cfg.retry_policy, RetryPolicy)
        assert cfg.propagate_context is True
        assert cfg.pool_connections == 10
        assert cfg.pool_maxsize == 50

    def test_custom_values(self) -> None:
        """HttpClientConfig accepts custom values."""
        policy = RetryPolicy.aggressive()
        cfg = HttpClientConfig(
            service_name="custom",
            base_url="https://custom.api.com",
            timeout_seconds=30,
            default_headers={"X-Custom": "val"},
            retry_policy=policy,
            propagate_context=False,
            pool_connections=5,
            pool_maxsize=20,
        )
        assert cfg.base_url == "https://custom.api.com"
        assert cfg.timeout_seconds == 30
        assert cfg.default_headers == {"X-Custom": "val"}
        assert cfg.retry_policy is policy
        assert cfg.propagate_context is False
        assert cfg.pool_connections == 5
        assert cfg.pool_maxsize == 20

    def test_frozen_dataclass(self) -> None:
        """HttpClientConfig is frozen."""
        cfg = HttpClientConfig(service_name="x")
        with pytest.raises(dataclasses.FrozenInstanceError):
            cfg.service_name = "y"  # type: ignore[misc]

    def test_service_name_propagation(self) -> None:
        """service_name is used throughout the client lifecycle."""
        client = _make_client(service_name="prop-test")
        assert client._config.service_name == "prop-test"


# ---------------------------------------------------------------------------
# HttpResponse tests
# ---------------------------------------------------------------------------


class TestHttpResponse:
    """Test HttpResponse dataclass."""

    def test_from_requests_response(self) -> None:
        """from_requests_response wraps a requests.Response."""
        raw = _make_mock_response(status_code=201, body='{"id": "abc"}')
        resp = HttpResponse.from_requests_response(raw, elapsed_ms=42.5, attempts=2)
        assert resp.status_code == 201
        assert resp.body == '{"id": "abc"}'
        assert resp.elapsed_ms == 42.5
        assert resp.attempts == 2
        assert resp._raw is raw

    def test_json_parsing(self) -> None:
        """json() parses the body as JSON."""
        resp = HttpResponse(
            status_code=200,
            headers={},
            body='{"key": "value"}',
            elapsed_ms=10.0,
            attempts=1,
        )
        assert resp.json() == {"key": "value"}

    def test_json_invalid_raises_value_error(self) -> None:
        """json() raises ValueError on invalid JSON."""
        resp = HttpResponse(
            status_code=200,
            headers={},
            body="not json",
            elapsed_ms=10.0,
            attempts=1,
        )
        with pytest.raises(ValueError):
            resp.json()

    def test_ok_property_2xx(self) -> None:
        """ok is True for 2xx status codes."""
        for code in (200, 201, 204, 299):
            resp = HttpResponse(status_code=code, headers={}, body="", elapsed_ms=0, attempts=1)
            assert resp.ok is True

    def test_ok_property_non_2xx(self) -> None:
        """ok is False for non-2xx status codes."""
        for code in (100, 301, 400, 500):
            resp = HttpResponse(status_code=code, headers={}, body="", elapsed_ms=0, attempts=1)
            assert resp.ok is False


# ---------------------------------------------------------------------------
# HttpClient initialisation
# ---------------------------------------------------------------------------


class TestHttpClientInit:
    """Test HttpClient construction and session setup."""

    def test_creates_session(self) -> None:
        """HttpClient creates a requests.Session."""
        client = _make_client()
        assert isinstance(client._session, requests.Session)

    def test_mounts_adapters(self) -> None:
        """Session has adapters mounted for https:// and http://."""
        client = _make_client()
        # requests.Session stores adapters in an OrderedDict
        assert "https://" in client._session.adapters
        assert "http://" in client._session.adapters

    def test_close_closes_session(self) -> None:
        """close() closes the underlying session."""
        client = _make_client()
        with patch.object(client._session, "close") as mock_close:
            client.close()
            mock_close.assert_called_once()

    def test_insecure_base_url_warning(self) -> None:
        """Logs a warning when base_url uses http://."""
        with patch("shared_utilities.http_client.logger") as mock_logger:
            _make_client(base_url="http://insecure.api.com")
            mock_logger.warning.assert_called_once()

    def test_set_lambda_context(self) -> None:
        """set_lambda_context updates the Lambda context."""
        client = _make_client()
        assert client._lambda_context is None
        ctx = MagicMock()
        client.set_lambda_context(ctx)
        assert client._lambda_context is ctx


# ---------------------------------------------------------------------------
# URL building
# ---------------------------------------------------------------------------


class TestUrlBuilding:
    """Test _build_url joins base_url and path correctly."""

    def test_base_url_with_path(self) -> None:
        client = _make_client(base_url="https://api.example.com")
        assert client._build_url("/items") == "https://api.example.com/items"

    def test_base_url_trailing_slash(self) -> None:
        client = _make_client(base_url="https://api.example.com/")
        assert client._build_url("/items") == "https://api.example.com/items"

    def test_path_without_leading_slash(self) -> None:
        client = _make_client(base_url="https://api.example.com")
        assert client._build_url("items") == "https://api.example.com/items"

    def test_empty_base_url(self) -> None:
        client = _make_client(base_url="")
        assert client._build_url("/items") == "/items"

    def test_empty_path(self) -> None:
        client = _make_client(base_url="https://api.example.com")
        assert client._build_url("") == "https://api.example.com"


# ---------------------------------------------------------------------------
# Successful requests
# ---------------------------------------------------------------------------


class TestSuccessfulRequests:
    """Test successful HTTP requests."""

    def test_get_returns_response(self) -> None:
        """Successful GET returns HttpResponse."""
        client = _make_client()
        mock_resp = _make_mock_response(status_code=200, body='{"items": []}')
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp):
            result = client.get("/items")

        assert isinstance(result, HttpResponse)
        assert result.status_code == 200
        assert result.attempts == 1

    def test_post_returns_response(self) -> None:
        """Successful POST returns HttpResponse."""
        client = _make_client()
        mock_resp = _make_mock_response(status_code=201, body='{"id": "new"}')
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp):
            result = client.post("/items", json_body={"name": "test"})

        assert result.status_code == 201

    def test_timeout_applied(self) -> None:
        """Timeout is passed to the underlying session request."""
        client = _make_client(timeout_seconds=15)
        mock_resp = _make_mock_response()
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp) as mock_req:
            client.get("/items")

        _, kwargs = mock_req.call_args
        assert kwargs["timeout"] == 15

    def test_timeout_override(self) -> None:
        """Per-request timeout overrides config."""
        client = _make_client(timeout_seconds=10)
        mock_resp = _make_mock_response()
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp) as mock_req:
            client.get("/items", timeout=30)

        _, kwargs = mock_req.call_args
        assert kwargs["timeout"] == 30

    def test_custom_headers_merged(self) -> None:
        """Custom headers are merged with defaults."""
        client = _make_client(default_headers={"X-Default": "yes"}, propagate_context=False)
        mock_resp = _make_mock_response()
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp) as mock_req:
            client.get("/items", headers={"X-Custom": "val"})

        _, kwargs = mock_req.call_args
        assert kwargs["headers"]["X-Default"] == "yes"
        assert kwargs["headers"]["X-Custom"] == "val"


# ---------------------------------------------------------------------------
# Retry behaviour
# ---------------------------------------------------------------------------


class TestRetryBehaviour:
    """Test retry logic with mocked responses."""

    def test_500_retries_up_to_max_attempts(self) -> None:
        """500 triggers retries up to max_attempts then raises HttpServerError."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=3, jitter=False))
        mock_resp = _make_mock_response(status_code=500, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp),
            patch("shared_utilities.http_client.time.sleep"),
            pytest.raises(HttpServerError),
        ):
            client.get("/items")

    def test_502_retries(self) -> None:
        """502 triggers retries."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=2, jitter=False))
        mock_resp = _make_mock_response(status_code=502, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp),
            patch("shared_utilities.http_client.time.sleep"),
            pytest.raises(HttpServerError),
        ):
            client.get("/items")

    def test_503_retries(self) -> None:
        """503 triggers retries."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=2, jitter=False))
        mock_resp = _make_mock_response(status_code=503, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp),
            patch("shared_utilities.http_client.time.sleep"),
            pytest.raises(HttpServerError),
        ):
            client.get("/items")

    def test_504_retries(self) -> None:
        """504 triggers retries."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=2, jitter=False))
        mock_resp = _make_mock_response(status_code=504, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp),
            patch("shared_utilities.http_client.time.sleep"),
            pytest.raises(HttpServerError),
        ):
            client.get("/items")

    def test_429_retries_with_retry_after(self) -> None:
        """429 respects Retry-After header for delay calculation."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=2, jitter=False))
        mock_resp = _make_mock_response(
            status_code=429,
            ok=False,
            headers={"Retry-After": "2"},
        )

        with (
            patch.object(client._session, "request", return_value=mock_resp),
            patch("shared_utilities.http_client.time.sleep") as mock_sleep,
            pytest.raises(HttpTooManyRequestsError),
        ):
            client.get("/items")

        # First retry should use Retry-After value
        if mock_sleep.call_count > 0:
            delay = mock_sleep.call_args_list[0][0][0]
            assert delay == 2.0

    def test_400_does_not_retry(self) -> None:
        """400 raises HttpBadRequestError immediately without retrying."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=3))
        mock_resp = _make_mock_response(status_code=400, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp) as mock_req,
            pytest.raises(HttpBadRequestError),
        ):
            client.get("/items")

        assert mock_req.call_count == 1

    def test_401_does_not_retry(self) -> None:
        """401 does not retry."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=3))
        mock_resp = _make_mock_response(status_code=401, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp) as mock_req,
            pytest.raises(HttpUnauthorizedError),
        ):
            client.get("/items")

        assert mock_req.call_count == 1

    def test_404_does_not_retry(self) -> None:
        """404 does not retry."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=3))
        mock_resp = _make_mock_response(status_code=404, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp) as mock_req,
            pytest.raises(HttpNotFoundError),
        ):
            client.get("/items")

        assert mock_req.call_count == 1

    def test_post_not_retried_by_default(self) -> None:
        """POST is not in default retryable_methods — no retry on 500."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=3))
        mock_resp = _make_mock_response(status_code=500, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp) as mock_req,
            pytest.raises(HttpServerError),
        ):
            client.post("/items", json_body={"x": 1})

        assert mock_req.call_count == 1

    def test_get_retries_on_500(self) -> None:
        """GET is in retryable_methods — retries on 500."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=3, jitter=False))
        mock_resp = _make_mock_response(status_code=500, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp) as mock_req,
            patch("shared_utilities.http_client.time.sleep"),
            pytest.raises(HttpServerError),
        ):
            client.get("/items")

        assert mock_req.call_count == 3

    def test_connection_error_retries_then_raises_network_error(self) -> None:
        """ConnectionError triggers retries then raises HttpNetworkError."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=2, jitter=False))

        with (
            patch.object(
                client._session,
                "request",
                side_effect=requests.ConnectionError("Connection refused"),
            ) as mock_req,
            patch("shared_utilities.http_client.time.sleep"),
            pytest.raises(HttpNetworkError),
        ):
            client.get("/items")

        assert mock_req.call_count == 2

    def test_timeout_error_retries_then_raises(self) -> None:
        """Timeout triggers retries then raises HttpTimeoutError."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=2, jitter=False))

        with (
            patch.object(
                client._session,
                "request",
                side_effect=requests.Timeout("Read timed out"),
            ) as mock_req,
            patch("shared_utilities.http_client.time.sleep"),
            pytest.raises(HttpTimeoutError),
        ):
            client.get("/items")

        assert mock_req.call_count == 2

    def test_custom_retry_policy_per_call(self) -> None:
        """Per-call retry_policy overrides the client default."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=5))
        mock_resp = _make_mock_response(status_code=500, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp) as mock_req,
            patch("shared_utilities.http_client.time.sleep"),
            pytest.raises(HttpServerError),
        ):
            client.get("/items", retry_policy=RetryPolicy.no_retry())

        # Only 1 attempt because no_retry policy
        assert mock_req.call_count == 1

    def test_no_retry_makes_exactly_one_attempt(self) -> None:
        """RetryPolicy.no_retry() makes exactly 1 attempt."""
        client = _make_client(retry_policy=RetryPolicy.no_retry())
        mock_resp = _make_mock_response(status_code=500, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp) as mock_req,
            pytest.raises(HttpServerError),
        ):
            client.get("/items")

        assert mock_req.call_count == 1

    def test_retry_then_success(self) -> None:
        """Request succeeds on retry after initial failure."""
        client = _make_client(retry_policy=RetryPolicy(max_attempts=3, jitter=False))
        fail_resp = _make_mock_response(status_code=500, ok=False)
        ok_resp = _make_mock_response(status_code=200, body='{"ok": true}')
        ok_resp._attempt_count = 2

        with (
            patch.object(
                client._session,
                "request",
                side_effect=[fail_resp, ok_resp],
            ),
            patch("shared_utilities.http_client.time.sleep"),
        ):
            result = client.get("/items")

        assert result.status_code == 200
        assert result.attempts == 2


# ---------------------------------------------------------------------------
# Exponential backoff
# ---------------------------------------------------------------------------


class TestExponentialBackoff:
    """Test delay calculation with exponential backoff."""

    def test_delay_increases_with_attempts(self) -> None:
        """Delay grows exponentially with attempt number (no jitter)."""
        client = _make_client()
        policy = RetryPolicy(base_delay_seconds=1.0, max_delay_seconds=100.0, jitter=False)

        delay_1 = client._calculate_delay(1, policy)  # first request: 1.0 * 2^0 = 1.0
        delay_2 = client._calculate_delay(2, policy)  # first retry: 1.0 * 2^1 = 2.0
        delay_3 = client._calculate_delay(3, policy)  # second retry: 1.0 * 2^2 = 4.0

        assert delay_1 == 1.0
        assert delay_2 == 2.0
        assert delay_3 == 4.0
        assert delay_1 < delay_2 < delay_3

    def test_delay_capped_at_max(self) -> None:
        """Delay never exceeds max_delay_seconds."""
        client = _make_client()
        policy = RetryPolicy(base_delay_seconds=1.0, max_delay_seconds=5.0, jitter=False)

        delay = client._calculate_delay(10, policy)  # 1.0 * 2^9 = 512, capped at 5.0
        assert delay == 5.0

    def test_jitter_within_range(self) -> None:
        """With jitter, delay is in [0, calculated_exponential]."""
        client = _make_client()
        policy = RetryPolicy(base_delay_seconds=1.0, max_delay_seconds=100.0, jitter=True)

        for _ in range(50):
            delay = client._calculate_delay(2, policy)  # exponential = 2.0
            assert 0 <= delay <= 2.0

    def test_no_jitter_exact_value(self) -> None:
        """Without jitter, delay is the exact exponential value."""
        client = _make_client()
        policy = RetryPolicy(base_delay_seconds=0.5, max_delay_seconds=100.0, jitter=False)

        assert client._calculate_delay(1, policy) == 0.5
        assert client._calculate_delay(2, policy) == 1.0
        assert client._calculate_delay(3, policy) == 2.0

    def test_retry_after_header_respected(self) -> None:
        """Retry-After header value used for 429 responses."""
        client = _make_client()
        policy = RetryPolicy(base_delay_seconds=0.5, max_delay_seconds=10.0, jitter=False)
        mock_resp = _make_mock_response(status_code=429, headers={"Retry-After": "3"})

        delay = client._get_retry_delay(1, policy, mock_resp)
        assert delay == 3.0

    def test_retry_after_capped_at_max_delay(self) -> None:
        """Retry-After value is capped at max_delay_seconds."""
        client = _make_client()
        policy = RetryPolicy(base_delay_seconds=0.5, max_delay_seconds=5.0, jitter=False)
        mock_resp = _make_mock_response(status_code=429, headers={"Retry-After": "60"})

        delay = client._get_retry_delay(1, policy, mock_resp)
        assert delay == 5.0

    def test_retry_after_invalid_falls_back(self) -> None:
        """Invalid Retry-After value falls back to calculated backoff."""
        client = _make_client()
        policy = RetryPolicy(base_delay_seconds=0.5, max_delay_seconds=100.0, jitter=False)
        mock_resp = _make_mock_response(
            status_code=429,
            headers={"Retry-After": "not-a-number"},
        )

        delay = client._get_retry_delay(1, policy, mock_resp)
        assert delay == 0.5  # base_delay * 2^0

    @given(st.integers(min_value=1, max_value=20))
    @settings(max_examples=20)
    def test_delay_never_negative(self, attempt: int) -> None:
        """Delay is never negative regardless of attempt number."""
        client = _make_client()
        policy = RetryPolicy(base_delay_seconds=0.1, max_delay_seconds=10.0, jitter=True)
        delay = client._calculate_delay(attempt, policy)
        assert delay >= 0


# ---------------------------------------------------------------------------
# Lambda time awareness
# ---------------------------------------------------------------------------


class TestLambdaTimeAwareness:
    """Test Lambda timeout-aware retry behaviour."""

    def test_low_remaining_time_stops_retry(self) -> None:
        """When Lambda has insufficient time, retrying is aborted."""
        mock_ctx = MagicMock()
        mock_ctx.get_remaining_time_in_millis.return_value = 1000  # 1s left

        client = _make_client(
            retry_policy=RetryPolicy(max_attempts=3, min_remaining_ms_for_retry=5000),
            lambda_context=mock_ctx,
        )
        mock_resp = _make_mock_response(status_code=500, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp) as mock_req,
            patch("shared_utilities.http_client.time.sleep"),
            pytest.raises(HttpServerError),
        ):
            client.get("/items")

        # Only 1 attempt because Lambda time is too low for retry
        assert mock_req.call_count == 1

    def test_no_context_retries_normally(self) -> None:
        """When lambda_context is None, retries proceed normally."""
        client = _make_client(
            retry_policy=RetryPolicy(max_attempts=3, jitter=False),
            lambda_context=None,
        )
        mock_resp = _make_mock_response(status_code=500, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp) as mock_req,
            patch("shared_utilities.http_client.time.sleep"),
            pytest.raises(HttpServerError),
        ):
            client.get("/items")

        assert mock_req.call_count == 3

    def test_sufficient_time_allows_retry(self) -> None:
        """When Lambda has plenty of time, retries proceed."""
        mock_ctx = MagicMock()
        mock_ctx.get_remaining_time_in_millis.return_value = 60_000  # 60s

        client = _make_client(
            retry_policy=RetryPolicy(max_attempts=3, jitter=False, min_remaining_ms_for_retry=5000),
            lambda_context=mock_ctx,
        )
        mock_resp = _make_mock_response(status_code=500, ok=False)

        with (
            patch.object(client._session, "request", return_value=mock_resp) as mock_req,
            patch("shared_utilities.http_client.time.sleep"),
            pytest.raises(HttpServerError),
        ):
            client.get("/items")

        assert mock_req.call_count == 3

    def test_has_sufficient_time_handles_exception(self) -> None:
        """_has_sufficient_time returns True if get_remaining_time_in_millis raises."""
        mock_ctx = MagicMock()
        mock_ctx.get_remaining_time_in_millis.side_effect = AttributeError("no such method")

        client = _make_client(lambda_context=mock_ctx)
        policy = RetryPolicy(min_remaining_ms_for_retry=5000)
        assert client._has_sufficient_time(policy) is True

    def test_connection_error_aborts_on_low_time(self) -> None:
        """ConnectionError path checks Lambda time before retrying."""
        mock_ctx = MagicMock()
        mock_ctx.get_remaining_time_in_millis.return_value = 1000

        client = _make_client(
            retry_policy=RetryPolicy(max_attempts=3, min_remaining_ms_for_retry=5000),
            lambda_context=mock_ctx,
        )

        with (
            patch.object(
                client._session,
                "request",
                side_effect=requests.ConnectionError("refused"),
            ) as mock_req,
            pytest.raises(HttpNetworkError),
        ):
            client.get("/items")

        assert mock_req.call_count == 1


# ---------------------------------------------------------------------------
# Correlation header injection
# ---------------------------------------------------------------------------


class TestCorrelationHeaderInjection:
    """Test RequestContext-based correlation header injection."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_correlation_id_injected(self) -> None:
        """X-Correlation-Id header injected from RequestContext."""
        set_request_context(
            RequestContext(
                correlation_id="corr-123",
                request_id="req-456",
                tenant_id="t-789",
            )
        )
        client = _make_client(propagate_context=True)
        mock_resp = _make_mock_response()
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp) as mock_req:
            client.get("/items")

        _, kwargs = mock_req.call_args
        assert kwargs["headers"]["X-Correlation-Id"] == "corr-123"

    def test_request_id_injected(self) -> None:
        """X-Request-Id header injected from RequestContext."""
        set_request_context(RequestContext(request_id="req-abc"))
        client = _make_client(propagate_context=True)
        mock_resp = _make_mock_response()
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp) as mock_req:
            client.get("/items")

        _, kwargs = mock_req.call_args
        assert kwargs["headers"]["X-Request-Id"] == "req-abc"

    def test_tenant_id_injected_when_present(self) -> None:
        """X-Tenant-Id header injected when context has tenant_id.

        Note: the implementation always injects tenant_id when propagate_context
        is True and the context has a tenant_id value.
        """
        set_request_context(RequestContext(tenant_id="tenant-xyz"))
        client = _make_client(propagate_context=True)
        mock_resp = _make_mock_response()
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp) as mock_req:
            client.get("/items")

        _, kwargs = mock_req.call_args
        assert kwargs["headers"]["X-Tenant-Id"] == "tenant-xyz"

    def test_no_tenant_id_when_empty(self) -> None:
        """X-Tenant-Id NOT injected when context tenant_id is empty."""
        set_request_context(RequestContext(tenant_id=""))
        client = _make_client(propagate_context=True)
        mock_resp = _make_mock_response()
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp) as mock_req:
            client.get("/items")

        _, kwargs = mock_req.call_args
        assert "X-Tenant-Id" not in kwargs["headers"]

    def test_no_context_no_errors(self) -> None:
        """When no RequestContext is set, no errors occur."""
        clear_request_context()
        client = _make_client(propagate_context=True)
        mock_resp = _make_mock_response()
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp):
            result = client.get("/items")

        assert result.status_code == 200

    def test_propagate_context_false_skips_injection(self) -> None:
        """When propagate_context=False, no correlation headers injected."""
        set_request_context(
            RequestContext(
                correlation_id="corr-123",
                request_id="req-456",
                tenant_id="t-789",
            )
        )
        client = _make_client(propagate_context=False)
        mock_resp = _make_mock_response()
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp) as mock_req:
            client.get("/items")

        _, kwargs = mock_req.call_args
        assert "X-Correlation-Id" not in kwargs["headers"]
        assert "X-Request-Id" not in kwargs["headers"]
        assert "X-Tenant-Id" not in kwargs["headers"]

    def test_custom_headers_override_context_headers(self) -> None:
        """Explicitly-passed headers override auto-injected context headers."""
        set_request_context(RequestContext(correlation_id="auto-corr"))
        client = _make_client(propagate_context=True)
        mock_resp = _make_mock_response()
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp) as mock_req:
            client.get("/items", headers={"X-Correlation-Id": "explicit-corr"})

        _, kwargs = mock_req.call_args
        assert kwargs["headers"]["X-Correlation-Id"] == "explicit-corr"


# ---------------------------------------------------------------------------
# Convenience methods
# ---------------------------------------------------------------------------


class TestConvenienceMethods:
    """Test convenience HTTP methods delegate to request()."""

    def setup_method(self) -> None:
        self.client = _make_client()

    def test_get_delegates(self) -> None:
        """client.get() calls request('GET', ...)."""
        with patch.object(self.client, "request") as mock:
            mock.return_value = HttpResponse(200, {}, "", 0, 1)
            self.client.get("/path", params={"q": "1"})
        mock.assert_called_once_with(
            "GET",
            "/path",
            params={"q": "1"},
            headers=None,
            timeout=None,
            retry_policy=None,
        )

    def test_post_delegates(self) -> None:
        """client.post() calls request('POST', ...)."""
        with patch.object(self.client, "request") as mock:
            mock.return_value = HttpResponse(201, {}, "", 0, 1)
            self.client.post("/path", json_body={"k": "v"})
        mock.assert_called_once_with(
            "POST",
            "/path",
            json_body={"k": "v"},
            data=None,
            headers=None,
            timeout=None,
            retry_policy=None,
        )

    def test_put_delegates(self) -> None:
        """client.put() calls request('PUT', ...)."""
        with patch.object(self.client, "request") as mock:
            mock.return_value = HttpResponse(200, {}, "", 0, 1)
            self.client.put("/path", json_body={"k": "v"})
        mock.assert_called_once_with(
            "PUT",
            "/path",
            json_body={"k": "v"},
            data=None,
            headers=None,
            timeout=None,
            retry_policy=None,
        )

    def test_patch_delegates(self) -> None:
        """client.patch() calls request('PATCH', ...)."""
        with patch.object(self.client, "request") as mock:
            mock.return_value = HttpResponse(200, {}, "", 0, 1)
            self.client.patch("/path", json_body={"k": "v"})
        mock.assert_called_once_with(
            "PATCH",
            "/path",
            json_body={"k": "v"},
            data=None,
            headers=None,
            timeout=None,
            retry_policy=None,
        )

    def test_delete_delegates(self) -> None:
        """client.delete() calls request('DELETE', ...)."""
        with patch.object(self.client, "request") as mock:
            mock.return_value = HttpResponse(200, {}, "", 0, 1)
            self.client.delete("/path")
        mock.assert_called_once_with(
            "DELETE",
            "/path",
            headers=None,
            timeout=None,
            retry_policy=None,
        )


# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------


class TestErrorClassification:
    """Test that HTTP error responses raise correctly-typed exceptions."""

    def _assert_raises_for_status(
        self,
        status_code: int,
        expected_exc: type[HttpClientError],
    ) -> None:
        client = _make_client(retry_policy=RetryPolicy.no_retry())
        mock_resp = _make_mock_response(status_code=status_code, ok=False, body="error body")

        with (
            patch.object(client._session, "request", return_value=mock_resp),
            pytest.raises(expected_exc) as exc_info,
        ):
            client.get("/items")

        exc = exc_info.value
        assert exc.service_name == "test-service"
        assert exc.endpoint == "https://api.example.com/items"

    def test_400_raises_bad_request(self) -> None:
        self._assert_raises_for_status(400, HttpBadRequestError)

    def test_401_raises_unauthorized(self) -> None:
        self._assert_raises_for_status(401, HttpUnauthorizedError)

    def test_403_raises_unauthorized(self) -> None:
        self._assert_raises_for_status(403, HttpUnauthorizedError)

    def test_404_raises_not_found(self) -> None:
        self._assert_raises_for_status(404, HttpNotFoundError)

    def test_409_raises_conflict(self) -> None:
        self._assert_raises_for_status(409, HttpConflictError)

    def test_429_raises_too_many_requests(self) -> None:
        client = _make_client(retry_policy=RetryPolicy.no_retry())
        mock_resp = _make_mock_response(
            status_code=429,
            ok=False,
            headers={"Retry-After": "10"},
        )

        with (
            patch.object(client._session, "request", return_value=mock_resp),
            pytest.raises(HttpTooManyRequestsError) as exc_info,
        ):
            client.get("/items")

        assert exc_info.value.retry_after == 10.0

    def test_500_raises_server_error(self) -> None:
        self._assert_raises_for_status(500, HttpServerError)

    def test_exception_carries_context(self) -> None:
        """Exception carries status_code, response_body, endpoint, service_name."""
        client = _make_client(retry_policy=RetryPolicy.no_retry())
        mock_resp = _make_mock_response(
            status_code=404,
            ok=False,
            body='{"error": "not found"}',
        )

        with (
            patch.object(client._session, "request", return_value=mock_resp),
            pytest.raises(HttpNotFoundError) as exc_info,
        ):
            client.get("/items/123")

        exc = exc_info.value
        assert exc.upstream_status_code == 404
        assert exc.response_body == '{"error": "not found"}'
        assert "items/123" in exc.endpoint
        assert exc.service_name == "test-service"


# ---------------------------------------------------------------------------
# Logging and sanitisation
# ---------------------------------------------------------------------------


class TestLoggingSanitisation:
    """Test structured logging and sensitive data sanitisation."""

    def test_logger_info_called_on_request(self) -> None:
        """Structured log emitted on request completion."""
        client = _make_client()
        mock_resp = _make_mock_response()
        mock_resp._attempt_count = 1

        with (
            patch.object(client._session, "request", return_value=mock_resp),
            patch("shared_utilities.http_client.logger") as mock_logger,
        ):
            client.get("/test")

        mock_logger.info.assert_called()
        # First info call should be "HTTP request completed"
        first_call = mock_logger.info.call_args_list[0]
        assert "HTTP request completed" in first_call[0][0]

    def test_sensitive_headers_redacted(self) -> None:
        """Authorization and X-Api-Key headers are redacted in log output."""
        headers = {
            "Authorization": "Bearer secret-token",
            "X-Api-Key": "my-api-key",
            "Content-Type": "application/json",
            "Cookie": "session=abc",
        }
        sanitized = _sanitize_headers(headers)
        assert sanitized["Authorization"] == "***REDACTED***"
        assert sanitized["X-Api-Key"] == "***REDACTED***"
        assert sanitized["Cookie"] == "***REDACTED***"
        assert sanitized["Content-Type"] == "application/json"

    def test_sensitive_url_params_redacted(self) -> None:
        """Sensitive query parameters are masked in URLs."""
        url = "https://api.example.com/items?token=secret123&page=1&key=apikey456"
        sanitized = _sanitize_url(url)
        assert "secret123" not in sanitized
        assert "apikey456" not in sanitized
        assert "page=1" in sanitized
        assert "token=***" in sanitized
        assert "key=***" in sanitized

    def test_password_param_redacted(self) -> None:
        """Password query parameter is masked."""
        url = "https://api.example.com?password=hunter2&user=bob"
        sanitized = _sanitize_url(url)
        assert "hunter2" not in sanitized
        assert "user=bob" in sanitized

    def test_no_sensitive_params_unchanged(self) -> None:
        """URL without sensitive params is returned unchanged."""
        url = "https://api.example.com/items?page=1&limit=20"
        assert _sanitize_url(url) == url

    def test_case_insensitive_header_redaction(self) -> None:
        """Header redaction is case-insensitive."""
        headers = {"AUTHORIZATION": "Bearer x", "x-api-key": "y"}
        sanitized = _sanitize_headers(headers)
        assert sanitized["AUTHORIZATION"] == "***REDACTED***"
        assert sanitized["x-api-key"] == "***REDACTED***"


# ---------------------------------------------------------------------------
# Request body handling
# ---------------------------------------------------------------------------


class TestRequestBodyHandling:
    """Test json_body and data parameters."""

    def test_json_body_passed_to_session(self) -> None:
        """json_body is passed as 'json' kwarg to session.request."""
        client = _make_client()
        mock_resp = _make_mock_response(status_code=201)
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp) as mock_req:
            client.post("/items", json_body={"name": "test"})

        _, kwargs = mock_req.call_args
        assert kwargs["json"] == {"name": "test"}

    def test_data_passed_to_session(self) -> None:
        """data is passed as 'data' kwarg to session.request."""
        client = _make_client()
        mock_resp = _make_mock_response(status_code=200)
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp) as mock_req:
            client.post("/upload", data=b"raw bytes")

        _, kwargs = mock_req.call_args
        assert kwargs["data"] == b"raw bytes"

    def test_params_passed_to_session(self) -> None:
        """Query params are passed to session.request."""
        client = _make_client()
        mock_resp = _make_mock_response()
        mock_resp._attempt_count = 1

        with patch.object(client._session, "request", return_value=mock_resp) as mock_req:
            client.get("/items", params={"page": "2", "limit": "10"})

        _, kwargs = mock_req.call_args
        assert kwargs["params"] == {"page": "2", "limit": "10"}
