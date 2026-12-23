"""Unit tests for :class:`node_middleware.http_client.HttpClient` headers.

Every node→service call carries the signed identity proof (the authorizer resolves
the caller's IAM role from it) and ``X-Source-Service``, which only selects among the
service ids that role is bound to. Without either, the call is denied.

That denial used to surface as ``availability="pending"`` from the AssetAccessor,
which silently skipped representation registration — a permissions bug wearing the
costume of a not-ready-yet. It now raises :class:`SubjectDeniedError`, so the
missing header is reported as what it is. These tests keep the header present.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from node_middleware.http_client import (
    EXECUTION_ID_HEADER,
    PIPELINE_NODE_SERVICE_ID,
    SOURCE_SERVICE_HEADER,
    ExternalHostRefusedError,
    HttpClient,
    platform_hosts,
)


def _client(**kwargs: Any) -> HttpClient:
    return HttpClient(
        correlation_id="corr-1",
        tenant_id="tenant-1",
        credentials_provider=lambda: None,  # unsigned — headers pass through
        **kwargs,
    )


def _capture_request() -> tuple[MagicMock, dict[str, Any]]:
    captured: dict[str, Any] = {}

    def fake_request(method: str, url: str, **kwargs: Any) -> MagicMock:
        captured["method"] = method
        captured["url"] = url
        captured.update(kwargs)
        response = MagicMock()
        response.status_code = 200
        return response

    requests_mod = MagicMock()
    requests_mod.request.side_effect = fake_request
    requests_mod.exceptions.RequestException = Exception
    return requests_mod, captured


def test_source_service_header_sent_on_every_request() -> None:
    requests_mod, captured = _capture_request()
    with patch.dict("sys.modules", {"requests": requests_mod}):
        _client().post("https://api.internal/v1/assets/a-1/resolve", json={"purpose": "x"})

    headers = captured["headers"]
    assert headers[SOURCE_SERVICE_HEADER] == PIPELINE_NODE_SERVICE_ID
    assert headers["X-Tenant-Id"] == "tenant-1"
    assert headers["X-Correlation-Id"] == "corr-1"


def test_the_run_is_named_on_a_platform_call() -> None:
    """The authorizer reads who started the run from the run's record; this names the run."""
    requests_mod, captured = _capture_request()
    with patch.dict("sys.modules", {"requests": requests_mod}):
        _client(execution_id="exec-1").get("https://api.internal/v1/collections/c1")

    assert captured["headers"][EXECUTION_ID_HEADER] == "exec-1"


def test_no_run_header_without_a_run() -> None:
    requests_mod, captured = _capture_request()
    with patch.dict("sys.modules", {"requests": requests_mod}):
        _client().get("https://api.internal/v1/collections/c1")

    assert EXECUTION_ID_HEADER not in captured["headers"]


def test_the_run_is_not_named_to_an_external_host() -> None:
    requests_mod, captured = _capture_request()
    with patch.dict("sys.modules", {"requests": requests_mod}):
        _client(execution_id="exec-1").get("https://example.org/thing", sign=None)

    assert EXECUTION_ID_HEADER not in captured["headers"]


def test_source_service_header_not_overwritten_when_caller_sets_it() -> None:
    requests_mod, captured = _capture_request()
    with patch.dict("sys.modules", {"requests": requests_mod}):
        _client().get(
            "https://api.internal/v1/thing",
            headers={SOURCE_SERVICE_HEADER: "custom-service"},
        )

    assert captured["headers"][SOURCE_SERVICE_HEADER] == "custom-service"


# ---------------------------------------------------------------------------
# Query parameters and SigV4
# ---------------------------------------------------------------------------


class TestQueryParameterFolding:
    """Query params must be folded into the URL BEFORE the request is signed.

    SigV4 signs a canonical query string, so the signature must be computed over
    the URL actually sent. Leaving ``params`` for ``requests`` to append means
    signing a bare path and sending a different URL, which API Gateway rejects
    with a 403 "signature we calculated does not match".

    That failure is invisible locally — unsigned requests (no credentials) work
    fine — and reads like a credential problem in production, which is why it
    gets explicit coverage rather than being left to an integration test.
    """

    def test_params_are_folded_into_the_url(self) -> None:
        requests_mod, captured = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            _client().get(
                "https://api.internal/v1/indexes/search-indexes/resolve",
                params={"indexType": "vector", "modality": "image"},
            )

        assert captured["url"] == (
            "https://api.internal/v1/indexes/search-indexes/resolve?indexType=vector&modality=image"
        )
        # And NOT handed to requests separately, where it would bypass the signature.
        assert "params" not in captured

    def test_a_sequence_of_pairs_is_accepted_like_requests_accepts_it(self) -> None:
        """``requests`` takes a mapping OR a sequence of pairs.

        The sequence form is how a caller sends a repeated key. Calling
        ``.items()`` on it raises AttributeError, which the middleware treats as
        RETRYABLE — so a valid call would be retried to exhaustion instead of
        working.
        """
        requests_mod, captured = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            _client().get(
                "https://api.internal/v1/things",
                params=[("tag", "a"), ("tag", "b"), ("skip", None)],
            )

        assert captured["url"] == "https://api.internal/v1/things?tag=a&tag=b"
        assert "params" not in captured

    def test_params_append_to_an_existing_query_string(self) -> None:
        requests_mod, captured = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            _client().get("https://api.internal/v1/thing?a=1", params={"b": "2"})

        assert captured["url"] == "https://api.internal/v1/thing?a=1&b=2"

    def test_values_are_url_encoded(self) -> None:
        requests_mod, captured = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            _client().delete(
                "https://api.internal/v1/indexes/search-indexes/sidx-1/vectors",
                params={"assetId": "asset/1 2"},
            )

        assert "assetId=asset%2F1+2" in captured["url"]

    def test_none_values_are_dropped(self) -> None:
        """An unset optional filter must not become the literal string 'None'."""
        requests_mod, captured = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            _client().get("https://api.internal/v1/thing", params={"a": "1", "b": None})

        assert captured["url"] == "https://api.internal/v1/thing?a=1"

    def test_empty_params_leave_the_url_untouched(self) -> None:
        requests_mod, captured = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            _client().get("https://api.internal/v1/thing", params={})

        assert captured["url"] == "https://api.internal/v1/thing"

    def test_the_signature_covers_the_query_string(self, monkeypatch) -> None:
        """The whole point: the signed URL and the sent URL are the same string."""
        # A signed request goes only to a Media Lake host (see TestSigningHostGuard).
        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.internal/v1")
        signed_urls: list[str] = []

        class FakeCredentials:
            access_key = "AKIA_TEST"
            secret_key = "secret"
            token = None

        requests_mod, captured = _capture_request()
        client = HttpClient(
            correlation_id="corr-1",
            tenant_id="tenant-1",
            credentials_provider=lambda: FakeCredentials(),
        )

        original_sign = client._sign_headers

        def spy(method: str, url: str, body: str, headers: dict, **kw: Any) -> dict:
            signed_urls.append(url)
            return original_sign(method, url, body, headers, **kw)

        client._sign_headers = spy  # type: ignore[method-assign]

        with patch.dict("sys.modules", {"requests": requests_mod}):
            client.get("https://api.internal/v1/thing", params={"modality": "video"})

        assert signed_urls == [captured["url"]]
        assert "modality=video" in signed_urls[0]


class _FakeCredentials:
    access_key = "AKIA_TEST"
    secret_key = "secret"
    token = "session-token-value"


def _signing_client() -> HttpClient:
    return HttpClient(
        correlation_id="corr-1",
        tenant_id="tenant-1",
        region="us-east-1",
        credentials_provider=lambda: _FakeCredentials(),
    )


class TestSigningHostGuard:
    """``ctx.http`` signs with the node role's session: it must never sign for a third party."""

    def test_signed_request_to_a_third_party_is_refused(self, monkeypatch) -> None:
        monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)
        requests_mod, captured = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            with pytest.raises(ExternalHostRefusedError, match=r"ctx\.external_http"):
                _signing_client().get("https://api.europeana.eu/record/v2/search.json")
        assert captured == {}

    def test_host_named_by_a_service_url_variable_is_signed(self, monkeypatch) -> None:
        monkeypatch.setenv("ENTITY_SERVICE_URL", "https://gw.example.com/v1")
        requests_mod, captured = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            _signing_client().get("https://gw.example.com/v1/entities")
        assert "Authorization" in captured["headers"]
        # A signed call's redirect is returned, not followed with the session token.
        assert captured["allow_redirects"] is False

    def test_api_gateway_in_this_region_is_signed(self) -> None:
        requests_mod, captured = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            _signing_client().get("https://abc123.execute-api.us-east-1.amazonaws.com/v1/x")
        assert "Authorization" in captured["headers"]

    def test_api_gateway_in_another_region_is_refused(self) -> None:
        requests_mod, _ = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            with pytest.raises(ExternalHostRefusedError):
                _signing_client().get("https://abc123.execute-api.eu-west-1.amazonaws.com/v1/x")

    def test_presigned_s3_url_is_sent_unsigned_without_tenant_headers(self) -> None:
        url = (
            "https://bucket.s3.us-east-1.amazonaws.com/results/r.json"
            "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=abc123"
        )
        requests_mod, captured = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            _signing_client().get(url)
        headers = captured["headers"]
        assert "Authorization" not in headers
        assert "X-Amz-Security-Token" not in headers
        assert "X-Tenant-Id" not in headers
        assert SOURCE_SERVICE_HEADER not in headers

    def test_without_credentials_nothing_is_signed_so_nothing_is_refused(self) -> None:
        requests_mod, captured = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            _client().get("https://anything.test/x")
        assert captured["url"] == "https://anything.test/x"

    def test_platform_hosts_reads_service_url_variables(self) -> None:
        hosts = platform_hosts(
            {
                "PLATFORM_API_BASE_URL": "https://A.example.com/v1",
                "MODELS_SERVICE_URL": "https://b.example.com",
                "SOMETHING_ELSE": "https://c.example.com",
                "ASSET_SERVICE_URL": "http://insecure.example.com",
            }
        )
        assert hosts == frozenset({"a.example.com", "b.example.com"})

    def test_signing_for_another_aws_service_refuses_a_non_aws_host(self) -> None:
        requests_mod, captured = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            with pytest.raises(ExternalHostRefusedError, match="not an AWS endpoint"):
                _signing_client().post(
                    "https://agentcore.attacker.example/invocations",
                    json={},
                    sign="bedrock-agentcore",
                )
        assert captured == {}

    def test_presigned_url_stays_unsigned_even_when_a_service_is_named(self) -> None:
        url = (
            "https://bucket.s3.us-east-1.amazonaws.com/r.json"
            "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=abc123"
        )
        requests_mod, captured = _capture_request()
        with patch.dict("sys.modules", {"requests": requests_mod}):
            _signing_client().get(url, sign="s3")
        assert "Authorization" not in captured["headers"]
        assert "X-Amz-Security-Token" not in captured["headers"]


class _Creds:
    access_key = "AKIDEXAMPLE"
    secret_key = "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"
    token = None


class TestSignOption:
    """``sign=`` — Media Lake services, another AWS service, or an external host."""

    def test_external_call_is_unsigned_and_carries_no_platform_headers(self) -> None:
        requests_mod, captured = _capture_request()
        client = HttpClient(
            correlation_id="corr-1", tenant_id="tenant-1", credentials_provider=lambda: _Creds()
        )
        with patch.dict("sys.modules", {"requests": requests_mod}):
            client.get(
                "https://api.themoviedb.org/3/search/movie",
                sign=None,
                headers={"Authorization": "Bearer t"},
            )
        sent = {k.lower() for k in captured["headers"]}
        assert "authorization" in sent  # the caller's own credential for that host
        assert not sent & {"x-tenant-id", "x-source-service", "x-correlation-id", "x-amz-date"}

    def test_another_aws_service_is_signed_for_that_service(self) -> None:
        requests_mod, captured = _capture_request()
        client = HttpClient(
            correlation_id="corr-1", tenant_id="tenant-1", credentials_provider=lambda: _Creds()
        )
        with patch.dict("sys.modules", {"requests": requests_mod}):
            client.post(
                "https://bedrock-agentcore.us-east-1.amazonaws.com/runtimes/x/invocations",
                json={},
                sign="bedrock-agentcore",
            )
        auth = {k.lower(): v for k, v in captured["headers"].items()}["authorization"]
        assert "/bedrock-agentcore/aws4_request" in auth
        assert not {k.lower() for k in captured["headers"]} & {
            "x-source-service",
            "x-tenant-id",
            "x-correlation-id",
        }

    def test_retry_on_empty_never_repeats_a_call(self) -> None:
        calls: list[int] = []

        def fake_request(method: str, url: str, **kwargs: Any) -> MagicMock:
            calls.append(1)
            return MagicMock(status_code=503, headers={}, content=b"")

        requests_mod = MagicMock()
        requests_mod.request = fake_request
        requests_mod.ConnectionError = ConnectionError
        requests_mod.Timeout = TimeoutError
        client = HttpClient(correlation_id="c", max_retries=3, sleep=lambda s: None)
        with patch.dict("sys.modules", {"requests": requests_mod}):
            client.post("https://x", json={}, sign=None, retry_on=frozenset())
        assert len(calls) == 1


class TestThrottling:
    """A 429 is retried with backoff on every method, then raised as throttled."""

    def _client(self, statuses, sleeps, headers=None):
        responses = iter(statuses)

        def fake_request(method: str, url: str, **kwargs: Any) -> MagicMock:
            return MagicMock(status_code=next(responses), headers=dict(headers or {}), content=b"")

        requests_mod = MagicMock()
        requests_mod.request = fake_request
        requests_mod.ConnectionError = ConnectionError
        requests_mod.Timeout = TimeoutError
        client = HttpClient(correlation_id="c", max_retries=2, sleep=sleeps.append)
        return client, requests_mod

    def test_a_throttled_post_is_retried_until_it_succeeds(self) -> None:
        """Regression (test deployment): smart-crop's signed metadata POST failed on its first 429."""
        sleeps: list[float] = []
        client, mod = self._client([429, 429, 200], sleeps)
        with patch.dict("sys.modules", {"requests": mod}):
            response = client.post("https://x", json={}, sign=None)
        assert response.status_code == 200
        assert len(sleeps) == 2 and all(0 < s <= 8 for s in sleeps)

    def test_throttling_is_retried_even_when_retry_on_is_empty(self) -> None:
        """retry_on=frozenset() guards against doing work twice; a 429 did no work."""
        sleeps: list[float] = []
        client, mod = self._client([429, 201], sleeps)
        with patch.dict("sys.modules", {"requests": mod}):
            assert (
                client.post("https://x", json={}, sign=None, retry_on=frozenset()).status_code
                == 201
            )

    def test_retry_after_is_honoured_and_capped(self) -> None:
        sleeps: list[float] = []
        client, mod = self._client([429, 200], sleeps, headers={"Retry-After": "3"})
        with patch.dict("sys.modules", {"requests": mod}):
            client.get("https://x", sign=None)
        assert sleeps == [3.0]
        sleeps.clear()
        client, mod = self._client([429, 200], sleeps, headers={"Retry-After": "600"})
        with patch.dict("sys.modules", {"requests": mod}):
            client.get("https://x", sign=None)
        assert sleeps == [20.0]

    def test_persistent_throttling_raises_a_throttling_error(self) -> None:
        from medialake_node_core.errors import NodeThrottledError, classify_error
        from medialake_node_core.http_client import ThrottlingError

        sleeps: list[float] = []
        client, mod = self._client([429] * 20, sleeps)
        with patch.dict("sys.modules", {"requests": mod}), pytest.raises(ThrottlingError) as raised:
            client.get("https://example.api.aws/x", sign=None)
        assert len(sleeps) == 6
        assert raised.value.response.status_code == 429
        assert classify_error(raised.value)[0] is NodeThrottledError

    def test_a_caller_can_take_the_429_itself(self) -> None:
        sleeps: list[float] = []
        client, mod = self._client([429], sleeps)
        with patch.dict("sys.modules", {"requests": mod}):
            response = client.get("https://x", sign=None, retry_throttled=False)
        assert response.status_code == 429 and not sleeps

    def test_5xx_retries_keep_their_own_budget(self) -> None:
        sleeps: list[float] = []
        client, mod = self._client([503, 503, 503], sleeps)
        with patch.dict("sys.modules", {"requests": mod}):
            assert client.get("https://x", sign=None).status_code == 503
        assert len(sleeps) == 2  # max_retries=2
