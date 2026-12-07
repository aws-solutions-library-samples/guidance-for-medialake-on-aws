"""Tests for the rates client.

Two properties matter most: an unavailable rate returns ``None`` rather than
raising into the caller's business path (so a chat turn is never dropped by a
pricing outage), and a returned rate is exact (no float anywhere).
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from shared_utilities.cost import CostDimension, to_decimal
from shared_utilities.rates import RatesClient, get_rates_client, reset_rates_client

TOKEN_BODY = {
    "data": {
        "rates": [
            {
                "dimension": "model_tokens",
                "region": "us-east-1",
                "provider": "bedrock",
                "resource_id": "anthropic.claude-sonnet-4-5-20250929-v1:0",
                "input_per_1k": "0.003",
                "output_per_1k": "0.015",
                "currency": "USD",
                "rate_version": "2026-08-01#1",
                "effective_from": "2026-08-01T00:00:00Z",
            }
        ]
    },
    "meta": {"requestId": "r-1"},
}

RUNTIME_BODY = {
    "data": {
        "rates": [
            {
                "dimension": "agentcore_runtime",
                "per_vcpu_hour": "0.0895",
                "per_gb_hour": "0.00945",
                "rate_version": "2026-08-01#1",
                "effective_from": "2026-08-01T00:00:00Z",
            }
        ]
    }
}

UNIT_BODY = {
    "data": {
        "rates": [
            {
                "dimension": "agentcore_memory_events",
                "per_1k": "0.25",
                "rate_version": "2026-08-01#1",
                "effective_from": "2026-08-01T00:00:00Z",
            }
        ]
    }
}


class FakeTransport:
    def __init__(self, body=None, error: Exception | None = None):
        self.body = body
        self.error = error
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get_json(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        if self.error is not None:
            raise self.error
        return self.body


def _client(transport, **overrides) -> RatesClient:
    kwargs = dict(
        # Deliberately stage-suffixed, matching the real
        # ``MEDIALAKE_API_ENDPOINT`` (".../v1"). A bare host here is what let a
        # doubled stage prefix ("/v1/v1/models/pricing/rates") pass every test
        # while 403ing in every environment.
        base_url="https://api.example.com/v1",
        source_service="agents-runtime",
        transport=transport,
    )
    kwargs.update(overrides)
    return RatesClient(**kwargs)


@pytest.fixture(autouse=True)
def _reset():
    reset_rates_client()
    yield
    reset_rates_client()


class TestTokenRates:
    def test_returns_an_exact_rate(self) -> None:
        rate = _client(FakeTransport(TOKEN_BODY)).token_rate(
            region="us-east-1", provider="bedrock", resource_id="m"
        )
        assert rate is not None
        assert rate.input_per_1k == Decimal("0.003")
        assert rate.output_per_1k == Decimal("0.015")

    def test_carries_provenance_for_pinning(self) -> None:
        """Without rate_version the fact cannot explain its own amount later."""
        rate = _client(FakeTransport(TOKEN_BODY)).token_rate(
            region="us-east-1", provider="bedrock", resource_id="m"
        )
        assert rate.as_ref() == {
            "rate_version": "2026-08-01#1",
            "effective_from": "2026-08-01T00:00:00Z",
        }

    def test_missing_output_rate_defaults_to_zero(self) -> None:
        """Embedding models have no output tokens."""
        body = {"data": {"rates": [{**TOKEN_BODY["data"]["rates"][0]}]}}
        del body["data"]["rates"][0]["output_per_1k"]
        rate = _client(FakeTransport(body)).token_rate(
            region="us-east-1", provider="bedrock", resource_id="m"
        )
        assert rate.output_per_1k == Decimal(0)


class TestComputeAndUnitRates:
    def test_compute_rate(self) -> None:
        rate = _client(FakeTransport(RUNTIME_BODY)).compute_rate(region="us-east-1")
        assert rate.per_vcpu_hour == Decimal("0.0895")
        assert rate.per_gb_hour == Decimal("0.00945")

    def test_unit_rate(self) -> None:
        rate = _client(FakeTransport(UNIT_BODY)).unit_rate(
            region="us-east-1", dimension=CostDimension.AGENTCORE_MEMORY_EVENTS
        )
        assert rate.per_1k == Decimal("0.25")


class TestFailSoftNeverRaises:
    def test_transport_failure_returns_none(self) -> None:
        """A pricing outage must not drop a chat turn."""
        client = _client(FakeTransport(error=RuntimeError("connection reset")))
        assert client.token_rate(region="us-east-1", provider="bedrock", resource_id="m") is None
        assert "connection reset" in client.last_error

    def test_no_published_rate_returns_none(self) -> None:
        client = _client(FakeTransport({"data": {"rates": []}}))
        assert client.token_rate(region="us-east-1", provider="bedrock", resource_id="m") is None
        assert "no rate published" in client.last_error

    def test_malformed_rate_returns_none_rather_than_a_wrong_price(self) -> None:
        """Pricing with a rate we do not understand is worse than declaring it
        unavailable."""
        client = _client(FakeTransport({"data": {"rates": [{"input_per_1k": "0.003"}]}}))
        assert client.token_rate(region="us-east-1", provider="bedrock", resource_id="m") is None
        assert "malformed token rate" in client.last_error

    def test_garbage_rate_value_returns_none(self) -> None:
        body = {
            "data": {
                "rates": [
                    {
                        "input_per_1k": "free",
                        "output_per_1k": "0",
                        "rate_version": "v",
                        "effective_from": "d",
                    }
                ]
            }
        }
        client = _client(FakeTransport(body))
        assert client.token_rate(region="us-east-1", provider="bedrock", resource_id="m") is None

    def test_no_endpoint_configured_returns_none(self) -> None:
        client = _client(FakeTransport(TOKEN_BODY), base_url="")
        assert client.token_rate(region="us-east-1", provider="bedrock", resource_id="m") is None
        assert "no API endpoint" in client.last_error

    def test_missing_region_returns_none(self) -> None:
        """Rates are per-region; a region-less lookup would silently price a
        eu-west-1 invocation with us-east-1 rates."""
        client = _client(FakeTransport(TOKEN_BODY))
        assert client.token_rate(region="", provider="bedrock", resource_id="m") is None
        assert "region is required" in client.last_error


class TestCaching:
    def test_repeated_lookups_hit_the_endpoint_once(self) -> None:
        """A warm Lambda processing a stream batch would otherwise call per record."""
        transport = FakeTransport(TOKEN_BODY)
        client = _client(transport)
        for _ in range(5):
            client.token_rate(region="us-east-1", provider="bedrock", resource_id="m")
        assert len(transport.calls) == 1

    def test_different_regions_are_cached_separately(self) -> None:
        """The whole point of regional rates."""
        transport = FakeTransport(TOKEN_BODY)
        client = _client(transport)
        client.token_rate(region="us-east-1", provider="bedrock", resource_id="m")
        client.token_rate(region="eu-west-1", provider="bedrock", resource_id="m")
        assert len(transport.calls) == 2

    def test_different_models_are_cached_separately(self) -> None:
        transport = FakeTransport(TOKEN_BODY)
        client = _client(transport)
        client.token_rate(region="us-east-1", provider="bedrock", resource_id="a")
        client.token_rate(region="us-east-1", provider="bedrock", resource_id="b")
        assert len(transport.calls) == 2

    def test_different_dimensions_are_cached_separately(self) -> None:
        transport = FakeTransport(UNIT_BODY)
        client = _client(transport)
        client.unit_rate(region="us-east-1", dimension=CostDimension.AGENTCORE_MEMORY_EVENTS)
        client.unit_rate(region="us-east-1", dimension=CostDimension.GATEWAY_INVOCATIONS)
        assert len(transport.calls) == 2

    def test_a_miss_is_cached_too(self) -> None:
        """An unpriced model must not re-query on every record."""
        transport = FakeTransport({"data": {"rates": []}})
        client = _client(transport)
        for _ in range(4):
            client.token_rate(region="us-east-1", provider="bedrock", resource_id="m")
        assert len(transport.calls) == 1

    def test_expiry_refetches(self) -> None:
        transport = FakeTransport(TOKEN_BODY)
        client = _client(transport, ttl_s=0)
        client.token_rate(region="us-east-1", provider="bedrock", resource_id="m")
        client.token_rate(region="us-east-1", provider="bedrock", resource_id="m")
        assert len(transport.calls) == 2


class TestRequestShape:
    def test_query_carries_region_and_dimension(self) -> None:
        transport = FakeTransport(TOKEN_BODY)
        _client(transport).token_rate(region="eu-west-1", provider="bedrock", resource_id="m-1")
        url = transport.calls[0][0]
        # The Models domain owns rates and serves them under its own resource
        # root, so the path carries the ``/models`` segment — and exactly one
        # ``/v1``, which comes from the base URL. This assertion read
        # ``/v1/pricing/rates`` until the path was corrected: it pinned this
        # module's own constant rather than the contract with the server, so the
        # test and the code agreed with each other while both disagreed with the
        # only API that exists. ``test_route_permission_coverage`` now closes
        # that gap from the other side by asserting this path is a route the API
        # actually serves.
        assert url.startswith("https://api.example.com/v1/models/pricing/rates?")
        assert "region=eu-west-1" in url
        assert "dimension=model_tokens" in url
        assert "resourceId=m-1" in url

    def test_does_not_double_the_stage_prefix(self) -> None:
        """Regression: the composed URL was ``/v1/v1/models/pricing/rates``.

        ``MEDIALAKE_API_ENDPOINT`` is the full stage URL, so a leading ``/v1`` on
        the path composes to a doubled prefix. API Gateway 403s it, the client
        reports "no rate published", and every fact is priced at zero — the exact
        failure mode this whole module is supposed to make impossible.
        """
        transport = FakeTransport(TOKEN_BODY)
        _client(transport).token_rate(region="us-east-1", provider="bedrock", resource_id="m")
        url = transport.calls[0][0]
        assert "/v1/v1/" not in url
        assert url.count("/v1/") == 1

    def test_works_when_the_base_url_has_a_trailing_slash(self) -> None:
        """The env var is written both ways across environments."""
        transport = FakeTransport(TOKEN_BODY)
        _client(transport, base_url="https://api.example.com/v1/").token_rate(
            region="us-east-1", provider="bedrock", resource_id="m"
        )
        assert transport.calls[0][0].startswith("https://api.example.com/v1/models/pricing/rates?")

    def test_caller_identity_is_sent(self) -> None:
        """Bound to the signing principal by the ServiceIdentity registry."""
        transport = FakeTransport(TOKEN_BODY)
        _client(transport).token_rate(region="us-east-1", provider="bedrock", resource_id="m")
        assert transport.calls[0][1]["X-Source-Service"] == "agents-runtime"

    def test_tenant_is_forwarded_when_given(self) -> None:
        transport = FakeTransport(TOKEN_BODY)
        _client(transport).token_rate(
            region="us-east-1", provider="bedrock", resource_id="m", tenant_id="t-1"
        )
        assert transport.calls[0][1]["X-Tenant-Id"] == "t-1"

    def test_the_query_is_in_the_url_before_signing(self) -> None:
        """SigV4 signs a canonical query string; appending after signing produces
        a signature mismatch that reads like a credential problem."""
        transport = FakeTransport(TOKEN_BODY)
        _client(transport).token_rate(region="us-east-1", provider="bedrock", resource_id="m")
        assert "?" in transport.calls[0][0]


class TestEnvelopeTolerance:
    @pytest.mark.parametrize(
        "body",
        [
            TOKEN_BODY,
            {"data": [TOKEN_BODY["data"]["rates"][0]]},
            [TOKEN_BODY["data"]["rates"][0]],
            TOKEN_BODY["data"]["rates"][0],
        ],
    )
    def test_accepts_wrapped_and_bare_shapes(self, body) -> None:
        rate = _client(FakeTransport(body)).token_rate(
            region="us-east-1", provider="bedrock", resource_id="m"
        )
        assert rate is not None

    def test_a_non_json_body_is_treated_as_no_rate(self) -> None:
        assert (
            _client(FakeTransport("<html>gateway timeout</html>")).token_rate(
                region="us-east-1", provider="bedrock", resource_id="m"
            )
            is None
        )


class TestProcessWideClient:
    def test_cache_is_shared_across_calls(self) -> None:
        transport = FakeTransport(TOKEN_BODY)
        first = get_rates_client(base_url="https://api.example.com", transport=transport)
        second = get_rates_client()
        assert first is second
        first.token_rate(region="us-east-1", provider="bedrock", resource_id="m")
        second.token_rate(region="us-east-1", provider="bedrock", resource_id="m")
        assert len(transport.calls) == 1

    def test_reset_drops_it(self) -> None:
        first = get_rates_client(base_url="https://api.example.com", transport=FakeTransport())
        reset_rates_client()
        assert get_rates_client(base_url="https://x", transport=FakeTransport()) is not first


AUDIO_BODY = {
    "data": {
        "rates": [
            {
                "dimension": "model_audio",
                "per_second": "0.0010833",
                "rate_version": "2026-08-01#1",
                "effective_from": "2026-08-01T00:00:00Z",
            }
        ]
    }
}

IMAGE_BODY = {
    "data": {
        "rates": [
            {
                "dimension": "model_images",
                "per_image": "0.04",
                "rate_version": "2026-08-01#1",
                "effective_from": "2026-08-01T00:00:00Z",
            }
        ]
    }
}

CACHED_TOKEN_BODY = {
    "data": {
        "rates": [
            {
                "dimension": "model_tokens",
                "input_per_1k": "0.003",
                "output_per_1k": "0.015",
                "cache_read_per_1k": "0.0003",
                "cache_write_per_1k": "0.00375",
                "rate_version": "2026-08-01#1",
                "effective_from": "2026-08-01T00:00:00Z",
            }
        ]
    }
}


class TestMediaRates:
    """A model priced per image or per second must be fetchable at all.

    While this endpoint served model_tokens alone, a media model's rate could not
    leave the Models domain, so every other domain recorded media consumption as
    PRICING_UNAVAILABLE even when the catalog held the rate.
    """

    def test_fetches_a_per_second_rate(self) -> None:
        rate = _client(FakeTransport(AUDIO_BODY)).media_rate(
            region="us-east-1",
            dimension=CostDimension.MODEL_AUDIO,
            provider="bedrock",
            resource_id="twelvelabs.marengo-embed-2-7-v1:0",
        )
        assert rate is not None
        assert rate.per_second == to_decimal("0.0010833")
        # A component the model does not bill on is absent and defaults to zero, so a
        # caller multiplying by it adds nothing.
        assert rate.per_image == to_decimal("0")

    def test_fetches_a_per_image_rate(self) -> None:
        rate = _client(FakeTransport(IMAGE_BODY)).media_rate(
            region="us-east-1",
            dimension=CostDimension.MODEL_IMAGES,
            provider="bedrock",
            resource_id="amazon.titan-image-generator-v2:0",
        )
        assert rate is not None
        assert rate.per_image == to_decimal("0.04")

    def test_asks_for_the_dimension_it_was_given(self) -> None:
        transport = FakeTransport(AUDIO_BODY)
        _client(transport).media_rate(
            region="us-east-1",
            dimension=CostDimension.MODEL_VIDEO,
            provider="bedrock",
            resource_id="amazon.nova-reel-v1:0",
        )
        assert "dimension=model_video" in transport.calls[0][0]

    def test_a_missing_rate_is_none_not_zero(self) -> None:
        client = _client(FakeTransport({"data": {"rates": []}}))
        assert (
            client.media_rate(
                region="us-east-1",
                dimension=CostDimension.MODEL_IMAGES,
                provider="bedrock",
                resource_id="m",
            )
            is None
        )


class TestCachedTokenRates:
    def test_parses_the_cache_components(self) -> None:
        rate = _client(FakeTransport(CACHED_TOKEN_BODY)).token_rate(
            region="us-east-1", provider="bedrock", resource_id="m"
        )
        assert rate is not None
        assert rate.cache_read_per_1k == to_decimal("0.0003")
        assert rate.cache_write_per_1k == to_decimal("0.00375")

    def test_defaults_the_cache_components_when_a_model_has_none(self) -> None:
        # A model without prompt caching publishes no cache component at all, which is
        # different from publishing a rate of zero.
        rate = _client(FakeTransport(TOKEN_BODY)).token_rate(
            region="us-east-1", provider="bedrock", resource_id="m"
        )
        assert rate is not None
        assert rate.cache_read_per_1k == to_decimal("0")
