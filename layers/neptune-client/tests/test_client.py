"""Unit tests for NeptuneClient (Neptune Database openCypher over HTTPS).

Tests cover:
- Request shape: POST /openCypher, form-encoded query + JSON parameters, port,
  HTTP/1.1
- SigV4 signing for the ``neptune-db`` service
- Retry policy: Neptune's retryable engine codes, coded-less 5xx/429 and
  connection errors are retried; non-retryable codes and other 4xx are not
- TenantIsolationError before any network request
- Timeouts and environment-based construction
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs

import httpx
import pytest
from neptune_client.client import (
    CONNECTION_TIMEOUT_SECONDS,
    MAX_RETRY_ATTEMPTS,
    READ_TIMEOUT_SECONDS,
    NeptuneClient,
    NeptuneClientError,
    TenantIsolationError,
    error_code,
    is_retryable,
)

ENDPOINT = "ml2-dev-neptune.cluster-abc.us-east-1.neptune.amazonaws.com"
SIGNED = {"Authorization": "AWS4-HMAC-SHA256 ..."}


def _neptune_error(status: int, code: str, message: str = "boom") -> httpx.Response:
    return httpx.Response(
        status,
        text=json.dumps({"requestId": "r-1", "code": code, "detailedMessage": message}),
    )


@pytest.fixture
def client() -> NeptuneClient:
    return NeptuneClient(endpoint=ENDPOINT, port=8182, region="us-east-1")


def _frozen_credentials() -> MagicMock:
    creds = MagicMock()
    creds.get_frozen_credentials.return_value = MagicMock(
        access_key="AKIAIOSFODNN7EXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        token=None,
    )
    return creds


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


class TestConstruction:
    def test_stores_endpoint_port_and_region(self, client: NeptuneClient):
        assert client.endpoint == ENDPOINT
        assert client.port == 8182
        assert client.region == "us-east-1"

    def test_requires_an_endpoint(self):
        with pytest.raises(ValueError, match="endpoint"):
            NeptuneClient(endpoint="")

    def test_from_env_reads_endpoint_and_port(self, monkeypatch):
        monkeypatch.setenv("NEPTUNE_ENDPOINT", ENDPOINT)
        monkeypatch.setenv("NEPTUNE_PORT", "8183")
        built = NeptuneClient.from_env()
        assert built.endpoint == ENDPOINT
        assert built.port == 8183

    def test_from_env_defaults_the_port(self, monkeypatch):
        monkeypatch.setenv("NEPTUNE_ENDPOINT", ENDPOINT)
        monkeypatch.delenv("NEPTUNE_PORT", raising=False)
        assert NeptuneClient.from_env().port == 8182

    def test_from_env_without_an_endpoint_fails_loudly(self, monkeypatch):
        monkeypatch.delenv("NEPTUNE_ENDPOINT", raising=False)
        with pytest.raises(KeyError):
            NeptuneClient.from_env()

    def test_region_falls_back_to_the_environment(self, monkeypatch):
        monkeypatch.setenv("AWS_REGION", "eu-west-1")
        assert NeptuneClient(endpoint=ENDPOINT).region == "eu-west-1"


# ---------------------------------------------------------------------------
# Request shape
# ---------------------------------------------------------------------------


class TestRequestShape:
    @pytest.mark.asyncio
    async def test_posts_form_encoded_query_to_opencypher(self, client: NeptuneClient):
        with (
            patch.object(
                client._client, "request", return_value=httpx.Response(200, json={"results": []})
            ) as mock_request,
            patch.object(client, "_sign_request", return_value=SIGNED) as mock_sign,
        ):
            await client.execute_query(
                "MATCH (n {tenantId: $t}) RETURN n", {"t": "tenant-1"}, tenant_id="tenant-1"
            )

        kwargs = mock_request.call_args.kwargs
        assert kwargs["method"] == "POST"
        assert kwargs["url"] == f"https://{ENDPOINT}:8182/openCypher"
        form = parse_qs(kwargs["content"].decode())
        assert form["query"] == ["MATCH (n {tenantId: $t}) RETURN n"]
        assert json.loads(form["parameters"][0]) == {"t": "tenant-1"}
        headers = mock_sign.call_args.args[2]
        assert headers["Content-Type"] == "application/x-www-form-urlencoded"
        assert headers["host"] == f"{ENDPOINT}:8182"
        await client.close()

    @pytest.mark.asyncio
    async def test_omits_parameters_when_there_are_none(self, client: NeptuneClient):
        with (
            patch.object(
                client._client, "request", return_value=httpx.Response(200, json={"results": []})
            ) as mock_request,
            patch.object(client, "_sign_request", return_value=SIGNED),
        ):
            await client.execute_query("MATCH (n) RETURN n", tenant_id="tenant-1")
        form = parse_qs(mock_request.call_args.kwargs["content"].decode())
        assert "parameters" not in form
        await client.close()

    @pytest.mark.asyncio
    async def test_a_per_request_read_timeout_replaces_the_default(self, client: NeptuneClient):
        """A caller behind API Gateway's 29 s limit shortens the read of a bounded query,
        so one hung read is retried before the gateway returns 504."""
        with (
            patch.object(
                client._client, "request", return_value=httpx.Response(200, json={"results": []})
            ) as mock_request,
            patch.object(client, "_sign_request", return_value=SIGNED),
        ):
            await client.execute_query("MATCH (n) RETURN n", tenant_id="t", read_timeout=8)
        timeout = mock_request.call_args.kwargs["timeout"]
        assert timeout.read == 8
        assert timeout.connect == CONNECTION_TIMEOUT_SECONDS
        await client.close()

    @pytest.mark.asyncio
    async def test_without_a_read_timeout_the_client_default_applies(self, client: NeptuneClient):
        with (
            patch.object(
                client._client, "request", return_value=httpx.Response(200, json={"results": []})
            ) as mock_request,
            patch.object(client, "_sign_request", return_value=SIGNED),
        ):
            await client.execute_query("MATCH (n) RETURN n", tenant_id="t")
        assert "timeout" not in mock_request.call_args.kwargs
        await client.close()

    def test_uses_http_1_1(self, client: NeptuneClient):
        """Neptune's REST endpoints do not support HTTP/2."""
        assert client._client._transport._pool._http2 is False

    def test_uses_configured_timeouts(self, client: NeptuneClient):
        timeout = client._client.timeout
        assert timeout.connect == CONNECTION_TIMEOUT_SECONDS == 5
        assert timeout.read == READ_TIMEOUT_SECONDS == 30


# ---------------------------------------------------------------------------
# SigV4
# ---------------------------------------------------------------------------


class TestSigV4Signing:
    def test_signs_for_the_neptune_db_service(self, client: NeptuneClient):
        client._session = MagicMock()
        client._session.get_credentials.return_value = _frozen_credentials()
        signed = client._sign_request(
            "POST",
            f"https://{ENDPOINT}:8182/openCypher",
            {"host": f"{ENDPOINT}:8182", "x-amz-content-sha256": "abc"},
            "query=MATCH+%28n%29+RETURN+n",
        )
        assert "AWS4-HMAC-SHA256" in signed["Authorization"]
        assert "/us-east-1/neptune-db/aws4_request" in signed["Authorization"]

    def test_raises_without_credentials(self, client: NeptuneClient):
        client._session = MagicMock()
        client._session.get_credentials.return_value = None
        with pytest.raises(NeptuneClientError, match="No AWS credentials available"):
            client._sign_request("POST", f"https://{ENDPOINT}:8182/openCypher", {}, "")

    @pytest.mark.asyncio
    async def test_execute_query_signs_the_request(self, client: NeptuneClient):
        client._session = MagicMock()
        client._session.get_credentials.return_value = _frozen_credentials()
        with (
            patch.object(client, "_sign_request", wraps=client._sign_request) as mock_sign,
            patch.object(
                client._client, "request", return_value=httpx.Response(200, json={"results": []})
            ),
        ):
            await client.execute_query("MATCH (n) RETURN n", tenant_id="tenant-123")
            mock_sign.assert_called_once()
        await client.close()


# ---------------------------------------------------------------------------
# Retry policy
# ---------------------------------------------------------------------------


class TestRetryClassification:
    @pytest.mark.parametrize(
        ("status", "code"),
        [
            (500, "ConcurrentModificationException"),
            (400, "ConstraintViolationException"),
            (500, "ThrottlingException"),
            (429, "TooManyRequestsException"),
            (500, "MemoryLimitExceededException"),
            (500, "QueryLimitExceededException"),
        ],
    )
    def test_neptune_retryable_codes_are_retried(self, status, code):
        assert is_retryable(status, _neptune_error(status, code).text)

    @pytest.mark.parametrize(
        ("status", "code"),
        [
            (400, "MalformedQueryException"),
            (400, "ReadOnlyViolationException"),
            (400, "UnsupportedOperationException"),
            (403, "AccessDeniedException"),
            (500, "InternalFailureException"),
            (500, "TimeLimitExceededException"),
        ],
    )
    def test_non_retryable_codes_are_not(self, status, code):
        assert not is_retryable(status, _neptune_error(status, code).text)

    @pytest.mark.parametrize(
        "code", ["CancelledByUserException", "FailureByQueryException", "SomeNewException"]
    )
    def test_an_unlisted_code_on_a_5xx_falls_back_to_the_status(self, code):
        """Neptune documents CancelledByUserException (500) as retryable; an unknown
        code must not turn a transient server error into a permanent failure."""
        assert is_retryable(500, _neptune_error(500, code).text)
        assert not is_retryable(400, _neptune_error(400, code).text)

    @pytest.mark.parametrize("status", [500, 502, 503, 504, 429])
    def test_codeless_server_errors_are_retried(self, status):
        assert is_retryable(status, "Service Unavailable")

    @pytest.mark.parametrize("status", [400, 403, 404, 409])
    def test_codeless_client_errors_are_not(self, status):
        assert not is_retryable(status, "nope")

    def test_error_code_parsing(self):
        assert error_code(_neptune_error(500, "ThrottlingException").text) == "ThrottlingException"
        assert error_code("not json") is None
        assert error_code("") is None
        assert error_code("[1, 2]") is None


class TestRetryLogic:
    @pytest.mark.asyncio
    async def test_retries_a_concurrent_modification_then_succeeds(self, client: NeptuneClient):
        """Two MERGEs of one shared vertex collide under fan-in; Neptune asks the client
        to retry with ConcurrentModificationException, and the client does instead of
        handing the record to the SQS redrive."""
        responses = [
            _neptune_error(500, "ConcurrentModificationException"),
            httpx.Response(200, json={"results": []}),
        ]
        with (
            patch.object(client._client, "request", side_effect=responses) as mock_request,
            patch.object(client, "_sign_request", return_value=SIGNED),
            patch("neptune_client.client.asyncio.sleep", return_value=None) as mock_sleep,
        ):
            assert await client.execute_query("MERGE (n) RETURN n", tenant_id="t") == {
                "results": []
            }
        assert mock_request.call_count == 2
        assert mock_sleep.call_count == 1
        await client.close()

    @pytest.mark.asyncio
    async def test_gives_up_after_max_attempts_with_the_code(self, client: NeptuneClient):
        responses = [_neptune_error(500, "ThrottlingException")] * MAX_RETRY_ATTEMPTS
        with (
            patch.object(client._client, "request", side_effect=responses),
            patch.object(client, "_sign_request", return_value=SIGNED),
            patch("neptune_client.client.asyncio.sleep", return_value=None) as mock_sleep,
        ):
            with pytest.raises(NeptuneClientError) as exc_info:
                await client.execute_query("MATCH (n) RETURN n", tenant_id="t")
        assert exc_info.value.status_code == 500
        assert exc_info.value.code == "ThrottlingException"
        assert mock_sleep.call_count == MAX_RETRY_ATTEMPTS - 1
        await client.close()

    @pytest.mark.asyncio
    async def test_malformed_query_is_raised_immediately(self, client: NeptuneClient):
        with (
            patch.object(
                client._client,
                "request",
                return_value=_neptune_error(400, "MalformedQueryException"),
            ) as mock_request,
            patch.object(client, "_sign_request", return_value=SIGNED),
        ):
            with pytest.raises(NeptuneClientError) as exc_info:
                await client.execute_query("MATC (n)", tenant_id="t")
        assert exc_info.value.status_code == 400
        assert exc_info.value.code == "MalformedQueryException"
        assert mock_request.call_count == 1
        await client.close()

    @pytest.mark.asyncio
    async def test_a_write_on_a_reader_is_not_retried(self, client: NeptuneClient):
        """A write sent to the reader endpoint fails the same way every time."""
        with (
            patch.object(
                client._client,
                "request",
                return_value=_neptune_error(400, "ReadOnlyViolationException"),
            ) as mock_request,
            patch.object(client, "_sign_request", return_value=SIGNED),
        ):
            with pytest.raises(NeptuneClientError, match="400"):
                await client.execute_query("CREATE (n)", tenant_id="t")
        assert mock_request.call_count == 1
        await client.close()

    @pytest.mark.asyncio
    async def test_retries_connection_timeouts(self, client: NeptuneClient):
        side_effects = [
            httpx.ConnectTimeout("timed out"),
            httpx.ReadTimeout("timed out"),
            httpx.Response(200, json={"results": []}),
        ]
        with (
            patch.object(client._client, "request", side_effect=side_effects),
            patch.object(client, "_sign_request", return_value=SIGNED),
            patch("neptune_client.client.asyncio.sleep", return_value=None),
        ):
            assert await client.execute_query("MATCH (n) RETURN n", tenant_id="t") == {
                "results": []
            }
        await client.close()

    @pytest.mark.asyncio
    async def test_exponential_backoff_delays(self, client: NeptuneClient):
        responses = [httpx.Response(503, text="Error")] * MAX_RETRY_ATTEMPTS
        with (
            patch.object(client._client, "request", side_effect=responses),
            patch.object(client, "_sign_request", return_value=SIGNED),
            patch("neptune_client.client.asyncio.sleep", return_value=None) as mock_sleep,
        ):
            with pytest.raises(NeptuneClientError):
                await client.execute_query("MATCH (n) RETURN n", tenant_id="t")
        delays = [call.args[0] for call in mock_sleep.call_args_list]
        assert delays == [pytest.approx(0.2), pytest.approx(0.4)]
        await client.close()

    @pytest.mark.asyncio
    async def test_an_unreadable_200_is_an_error_not_a_retry(self, client: NeptuneClient):
        """A 200 that is not JSON means Neptune failed mid-stream; raise, don't loop."""
        with (
            patch.object(
                client._client, "request", return_value=httpx.Response(200, text='{"results": [')
            ) as mock_request,
            patch.object(client, "_sign_request", return_value=SIGNED),
        ):
            with pytest.raises(NeptuneClientError, match="unreadable"):
                await client.execute_query("MATCH (n) RETURN n", tenant_id="t")
        assert mock_request.call_count == 1
        await client.close()


# ---------------------------------------------------------------------------
# Tenant isolation
# ---------------------------------------------------------------------------


class TestTenantIsolation:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("tenant_id", [None, ""])
    async def test_execute_query_requires_a_tenant(self, client: NeptuneClient, tenant_id):
        with pytest.raises(TenantIsolationError):
            await client.execute_query("MATCH (n) RETURN n", tenant_id=tenant_id)

    @pytest.mark.asyncio
    async def test_no_network_request_without_a_tenant(self, client: NeptuneClient):
        with patch.object(client._client, "request") as mock_request:
            with pytest.raises(TenantIsolationError):
                await client.execute_query("MATCH (n) RETURN n", tenant_id="")
        mock_request.assert_not_called()
        await client.close()


class TestExceptionClasses:
    def test_tenant_isolation_error_default_message(self):
        assert "tenant_id is required" in str(TenantIsolationError())

    def test_client_error_carries_status_body_and_code(self):
        err = NeptuneClientError(
            "x", status_code=500, response_body="b", code="ThrottlingException"
        )
        assert (err.status_code, err.response_body, err.code) == (500, "b", "ThrottlingException")

    def test_client_error_fields_are_optional(self):
        err = NeptuneClientError("x")
        assert err.status_code is None and err.response_body is None and err.code is None
