"""Agent Fabric — models pricing client.

The RunService cost ledger (at ingest) and the pricing worker (re-pricing
unpriced facts) price a fact by the **provider model actually reported in
usage** — the run's pinned ``providerModelId`` or one of its
``fallbackProviderModelIds``, whatever the profile's current status, so a
profile retired mid-run still prices (``scope``). Pricing must never
be what makes a handler fail: when rates are unavailable or the model has no
rate, the fact is stored **unpriced** (``failure.at_ingest``).

This adapter wraps the shared, cached, SigV4-signed rates client
(``shared_utilities.rates``), which is the existing edge (``GET
/models/pricing/rates``, cached 900 s). It exposes the two prices RunService
needs — per-1k-token in and out — and never raises for a missing rate.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from shared_utilities.rates import RatesClient, get_rates_client

#: The models-service rates response is cached in-process for 900 s.
RATES_CACHE_TTL_SECONDS = 900


class TokenPrice:
    """A per-1k-token price for one provider model."""

    __slots__ = ("input_per_1k", "output_per_1k", "currency", "rate_version")

    def __init__(
        self,
        *,
        input_per_1k: Decimal,
        output_per_1k: Decimal,
        currency: str,
        rate_version: str,
    ) -> None:
        self.input_per_1k = input_per_1k
        self.output_per_1k = output_per_1k
        self.currency = currency
        self.rate_version = rate_version


class PricingClient:
    """Price a model call from the cached models-service rates.

    Args:
        rates_client: A ``shared_utilities.rates.RatesClient`` (SigV4, cached).
            Defaults to the shared module-level client, so every warm worker
            shares one in-process cache.
        region / provider: Dimensions the rates lookup is keyed by. ``provider``
            defaults to ``"bedrock"`` because the current models are Bedrock.
    """

    def __init__(
        self,
        *,
        rates_client: RatesClient | None = None,
        region: str | None = None,
        provider: str = "bedrock",
    ) -> None:
        self._rates = rates_client or get_rates_client()
        self._region = region or ""
        self._provider = provider

    def token_price(
        self,
        *,
        provider_model_id: str,
        fallback_provider_model_ids: list[str] | None = None,
        tenant_id: str = "",
        region: str | None = None,
    ) -> TokenPrice | None:
        """Price by the reported provider model, falling back in order.

        Returns ``None`` when no rate is available for the pinned model or any
        fallback, so the caller stores the fact unpriced — it never raises.
        """
        reg = region or self._region
        candidates = [provider_model_id, *(fallback_provider_model_ids or [])]
        for resource_id in candidates:
            if not resource_id:
                continue
            rate = self._rates.token_rate(
                region=reg,
                provider=self._provider,
                resource_id=resource_id,
                tenant_id=tenant_id,
            )
            if rate is not None:
                return _to_token_price(rate)
        return None

    def price_call(
        self,
        *,
        provider_model_id: str,
        input_tokens: int,
        output_tokens: int,
        fallback_provider_model_ids: list[str] | None = None,
        tenant_id: str = "",
        region: str | None = None,
    ) -> dict[str, Any] | None:
        """Cost one model call, or ``None`` if unpriced (``failure``).

        ``cost = (input_tokens * input_per_1k + output_tokens * output_per_1k)
        / 1000``, as a ``Decimal`` (money is never a float).
        """
        price = self.token_price(
            provider_model_id=provider_model_id,
            fallback_provider_model_ids=fallback_provider_model_ids,
            tenant_id=tenant_id,
            region=region,
        )
        if price is None:
            return None
        cost = (
            Decimal(input_tokens) * price.input_per_1k
            + Decimal(output_tokens) * price.output_per_1k
        ) / Decimal(1000)
        return {
            "cost": cost,
            "currency": price.currency,
            "rate_version": price.rate_version,
        }


def _to_token_price(rate: Any) -> TokenPrice:
    """Adapt a ``shared_utilities.rates.TokenRate`` to a ``TokenPrice``.

    The shared rate carries ``input_per_1k`` / ``output_per_1k`` as strings or
    numbers; coerce to ``Decimal`` without going through ``float`` (money).
    """
    return TokenPrice(
        input_per_1k=_decimal(getattr(rate, "input_per_1k", 0)),
        output_per_1k=_decimal(getattr(rate, "output_per_1k", 0)),
        currency=getattr(rate, "currency", "USD") or "USD",
        rate_version=str(getattr(rate, "rate_version", "")),
    )


def _decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))
