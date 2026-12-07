"""PricingClient tests: price by reported model, fallback, unpriced."""

from __future__ import annotations

from decimal import Decimal

import infra.pricing_client as pc  # noqa: E402


class _FakeRate:
    def __init__(self, inp, out, currency="USD", rate_version="v1"):
        self.input_per_1k = Decimal(str(inp))
        self.output_per_1k = Decimal(str(out))
        self.currency = currency
        self.rate_version = rate_version


class _FakeRatesClient:
    """Returns a rate only for the model ids it knows."""

    def __init__(self, known):
        self._known = known
        self.calls: list[str] = []

    def token_rate(self, *, region, provider, resource_id, tenant_id=""):
        self.calls.append(resource_id)
        return self._known.get(resource_id)


def test_prices_by_reported_model():
    rates = _FakeRatesClient({"anthropic.claude": _FakeRate("0.003", "0.015")})
    client = pc.PricingClient(rates_client=rates, region="us-east-1")
    out = client.price_call(
        provider_model_id="anthropic.claude",
        input_tokens=1000,
        output_tokens=1000,
    )
    assert out["currency"] == "USD"
    # (1000*0.003 + 1000*0.015)/1000 = 0.018
    assert out["cost"] == Decimal("0.018")
    assert isinstance(out["cost"], Decimal)


def test_falls_back_in_order_R12():
    rates = _FakeRatesClient({"fallback-model": _FakeRate("0.001", "0.002")})
    client = pc.PricingClient(rates_client=rates, region="us-east-1")
    price = client.token_price(
        provider_model_id="retired-model",
        fallback_provider_model_ids=["fallback-model"],
    )
    assert price is not None
    assert price.input_per_1k == Decimal("0.001")
    # it tried the pinned model first, then the fallback
    assert rates.calls == ["retired-model", "fallback-model"]


def test_unpriced_returns_none_never_raises():
    rates = _FakeRatesClient({})
    client = pc.PricingClient(rates_client=rates, region="us-east-1")
    assert client.token_price(provider_model_id="unknown") is None
    assert client.price_call(provider_model_id="unknown", input_tokens=10, output_tokens=5) is None
