"""Rate lookup: how any domain prices its own facts without owning prices.

WHY A CLIENT AND NOT A TABLE OF RATES
-------------------------------------
A rate literal in code is a rate that needs a deploy to correct and cannot differ
per region. Rates are therefore fetched, per region, and pinned onto each fact by
``rate_ref`` so a later price change never rewrites history.

Reading rates over the API is allowed and is the point; writing another domain's
table is not. The Models domain owns rates because it already owns the AWS Price
List gateway. Every other domain reads them through this client and applies them
with :mod:`shared_utilities.cost`, so the formula exists once.

FAIL SOFT, BUT NEVER SILENTLY
-----------------------------
An unavailable rate must not fail the caller's business path — a chat turn does
not get dropped because pricing was down. So lookups return ``None`` and the
caller records a ``PRICING_UNAVAILABLE`` fact: the consumption is preserved, and
downstream can report "N invocations, cost unknown" instead of implying they were
free. That is the opposite of swallowing the error, which would record the turn
as costing zero.

CACHING
-------
A warm Lambda handling a stream batch would otherwise call the rates endpoint per
record. Rates change at most daily, so they are cached in-process against a TTL.
The cache is per execution environment, so a price change propagates within one
TTL without any invalidation machinery.

Usage:
    from shared_utilities.rates import get_rates_client
    from shared_utilities.cost import apply_token_rate

    rate = get_rates_client().token_rate(
        region="us-east-1", provider="bedrock", resource_id=model_id,
    )
    if rate is None:
        fact = CostFact.unpriced(...)      # consumption kept, cost unknown
    else:
        fact = CostFact.priced(..., amount=apply_token_rate(in_, out, rate), rate=rate)
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, Protocol
from urllib.parse import urlencode

from shared_utilities.cost import ComputeRate, CostDimension, MediaRate, TokenRate, UnitRate

__all__ = [
    "RatesClient",
    "RatesTransport",
    "get_rates_client",
    "reset_rates_client",
]

# Rates move at most daily, and a stale rate for a few minutes is far less
# harmful than hammering the endpoint from every stream record.
_DEFAULT_TTL_S = 900.0

# Caller identity, bound to the signing principal by the ServiceIdentity registry.
_SOURCE_SERVICE_HEADER = "X-Source-Service"
_TENANT_HEADER = "X-Tenant-Id"

# The Models domain owns rates and serves them under its own resource root, so
# the path carries the ``/models`` segment. It must NOT carry the ``/v1`` stage
# prefix: ``MEDIALAKE_API_ENDPOINT`` is the full stage URL
# (``https://{api}.execute-api.{region}.amazonaws.com/v1``), so a leading ``/v1``
# here composes to ``/v1/v1/...``.
#
# Getting either half wrong is silent. An unmatched API Gateway path answers 403,
# ``_request`` treats any failure as "no rate published", and every fact is then
# recorded PRICING_UNAVAILABLE — cost reporting keeps working end to end and
# reports zero, which reads as "nothing was spent" rather than "nothing could be
# priced". This was previously ``/v1/pricing/rates``, i.e. wrong in both halves
# at once: it resolved to ``/v1/v1/pricing/rates``.
_RATES_PATH = "/models/pricing/rates"


class RatesTransport(Protocol):
    """Minimal transport so tests need no network, botocore or requests."""

    def get_json(self, url: str, headers: dict[str, str], timeout: float) -> dict[str, Any]:
        """Perform a signed GET and return the decoded JSON body."""


class _SigV4Transport:
    """SigV4 (``execute-api``) signed GET using botocore + requests.

    Imports are lazy so importing this module costs nothing in a Lambda that
    never prices anything.
    """

    def get_json(self, url: str, headers: dict[str, str], timeout: float) -> dict[str, Any]:
        import boto3
        import requests
        from botocore.awsrequest import AWSRequest

        from shared_utilities.service_signing import sign_platform_request

        session = boto3.Session()
        credentials = session.get_credentials()
        region = session.region_name or os.environ.get("AWS_REGION", "us-east-1")

        from shared_utilities.caller_proof import proof_headers

        # The authorizer binds the calling service to its role (service-caller-proof).
        request = AWSRequest(method="GET", url=url, headers={**headers, **proof_headers(url)})
        if credentials is not None:
            # The URL already carries its query string. SigV4 signs a canonical
            # query string, so anything appended after signing invalidates the
            # signature — and the resulting error reads like a credential
            # problem, not a URL-construction one.
            sign_platform_request(
                request, credentials=credentials.get_frozen_credentials(), region=region
            )

        response = requests.get(url, headers=dict(request.headers), timeout=timeout)
        response.raise_for_status()
        return response.json()


class RatesClient:
    """Fetches and caches versioned rates from the pricing API.

    Args:
        base_url: Origin of the shared API. Defaults to ``MEDIALAKE_API_ENDPOINT``
            or ``API_ENDPOINT``.
        source_service: This service's registered id, sent as
            ``X-Source-Service``. Defaults to ``SERVICE_ID``.
        ttl_s: Cache lifetime.
        transport: Injectable for tests.
        timeout_s: Per-request timeout. Short by design — pricing must never be
            what makes a handler time out.
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        source_service: str | None = None,
        ttl_s: float = _DEFAULT_TTL_S,
        transport: RatesTransport | None = None,
        timeout_s: float = 3.0,
    ) -> None:
        self._base_url = (
            base_url
            or os.environ.get("MEDIALAKE_API_ENDPOINT")
            or os.environ.get("API_ENDPOINT")
            or ""
        ).rstrip("/")
        self._source_service = source_service or os.environ.get("SERVICE_ID", "")
        self._ttl_s = ttl_s
        self._transport = transport or _SigV4Transport()
        self._timeout_s = timeout_s
        # (dimension, region, provider, resource_id) -> (expires_at, payload|None)
        self._cache: dict[tuple[str, str, str, str], tuple[float, dict[str, Any] | None]] = {}
        self.last_error: str | None = None

    # -- typed lookups -----------------------------------------------------

    def token_rate(
        self, *, region: str, provider: str, resource_id: str, tenant_id: str = ""
    ) -> TokenRate | None:
        """Per-1k-token rate for a model, or ``None`` if unavailable.

        Cache-read and cache-write components default to zero when the model
        publishes none — a model without prompt caching has no such rate, which is
        different from having one of zero and is why the served row omits the
        component rather than sending ``'0'``.
        """
        payload = self._fetch(CostDimension.MODEL_TOKENS, region, provider, resource_id, tenant_id)
        if payload is None:
            return None
        try:
            return TokenRate(
                input_per_1k=payload["input_per_1k"],
                output_per_1k=payload.get("output_per_1k", 0),
                cache_read_per_1k=payload.get("cache_read_per_1k", 0),
                cache_write_per_1k=payload.get("cache_write_per_1k", 0),
                rate_version=payload["rate_version"],
                effective_from=payload["effective_from"],
                currency=payload.get("currency", "USD"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            # A malformed rate is treated as no rate. Pricing with a rate we do
            # not understand is worse than declaring it unavailable.
            self.last_error = f"malformed token rate: {exc}"
            return None

    def media_rate(
        self,
        *,
        region: str,
        dimension: CostDimension,
        provider: str,
        resource_id: str,
        tenant_id: str = "",
    ) -> MediaRate | None:
        """Per-unit model rate for a media dimension, or ``None`` if unavailable.

        Serves ``MODEL_IMAGES``, ``MODEL_AUDIO``, ``MODEL_VIDEO``,
        ``MODEL_CHARACTERS``, ``MODEL_COMPUTE`` and ``MODEL_REQUESTS``. Every
        component defaults to zero because a rate row carries only the components its
        model bills on — an image endpoint priced per image publishes no
        ``per_megapixel``, and a consumer that measured no megapixels multiplies
        nothing by it.
        """
        payload = self._fetch(dimension, region, provider, resource_id, tenant_id)
        if payload is None:
            return None
        try:
            return MediaRate(
                per_image=payload.get("per_image", 0),
                per_megapixel=payload.get("per_megapixel", 0),
                per_step=payload.get("per_step", 0),
                per_second=payload.get("per_second", 0),
                per_output=payload.get("per_output", 0),
                per_1k=payload.get("per_1k", 0),
                rate_version=payload["rate_version"],
                effective_from=payload["effective_from"],
                currency=payload.get("currency", "USD"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            self.last_error = f"malformed media rate: {exc}"
            return None

    def compute_rate(
        self,
        *,
        region: str,
        dimension: CostDimension = CostDimension.AGENTCORE_RUNTIME,
        provider: str = "bedrock",
        resource_id: str = "",
        tenant_id: str = "",
    ) -> ComputeRate | None:
        """Per-hour vCPU/GB rate for a compute dimension, or ``None``."""
        payload = self._fetch(dimension, region, provider, resource_id, tenant_id)
        if payload is None:
            return None
        try:
            return ComputeRate(
                per_vcpu_hour=payload["per_vcpu_hour"],
                per_gb_hour=payload.get("per_gb_hour", 0),
                rate_version=payload["rate_version"],
                effective_from=payload["effective_from"],
                currency=payload.get("currency", "USD"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            self.last_error = f"malformed compute rate: {exc}"
            return None

    def unit_rate(
        self,
        *,
        region: str,
        dimension: CostDimension,
        provider: str = "bedrock",
        resource_id: str = "",
        tenant_id: str = "",
    ) -> UnitRate | None:
        """Per-1000-unit rate (memory events, gateway calls), or ``None``."""
        payload = self._fetch(dimension, region, provider, resource_id, tenant_id)
        if payload is None:
            return None
        try:
            return UnitRate(
                per_1k=payload["per_1k"],
                rate_version=payload["rate_version"],
                effective_from=payload["effective_from"],
                currency=payload.get("currency", "USD"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            self.last_error = f"malformed unit rate: {exc}"
            return None

    # -- internals ---------------------------------------------------------

    def _fetch(
        self,
        dimension: CostDimension,
        region: str,
        provider: str,
        resource_id: str,
        tenant_id: str,
    ) -> dict[str, Any] | None:
        """Cached, fail-soft fetch of one rate payload.

        A miss is cached too, for a shortened lifetime: without that, a model
        with no published rate re-queries on every single record.
        """
        if not region:
            self.last_error = "region is required to resolve a rate"
            return None
        key = (str(dimension), region, provider, resource_id)
        now = time.monotonic()
        cached = self._cache.get(key)
        if cached is not None and cached[0] > now:
            return cached[1]

        payload = self._request(dimension, region, provider, resource_id, tenant_id)
        # Negative results expire sooner so a newly published rate is picked up
        # promptly, but still shield the endpoint from a hot loop.
        ttl = self._ttl_s if payload is not None else min(self._ttl_s, 60.0)
        self._cache[key] = (now + ttl, payload)
        return payload

    def _request(
        self,
        dimension: CostDimension,
        region: str,
        provider: str,
        resource_id: str,
        tenant_id: str,
    ) -> dict[str, Any] | None:
        if not self._base_url:
            self.last_error = "no API endpoint configured (MEDIALAKE_API_ENDPOINT)"
            return None

        query = {"region": region, "dimension": str(dimension)}
        if provider:
            query["provider"] = provider
        if resource_id:
            query["resourceId"] = resource_id
        # Folded into the URL before signing — see _SigV4Transport.
        url = f"{self._base_url}{_RATES_PATH}?{urlencode(query)}"

        headers = {"Accept": "application/json"}
        if self._source_service:
            headers[_SOURCE_SERVICE_HEADER] = self._source_service
        if tenant_id:
            headers[_TENANT_HEADER] = tenant_id

        try:
            body = self._transport.get_json(url, headers, self._timeout_s)
        except Exception as exc:
            self.last_error = f"rate lookup failed: {type(exc).__name__}: {exc}"
            return None

        rates = _extract_rates(body)
        if not rates:
            self.last_error = (
                f"no rate published for {dimension} {provider or ''} "
                f"{resource_id or ''} in {region}".strip()
            )
            return None
        self.last_error = None
        return rates[0]


def _extract_rates(body: Any) -> list[dict[str, Any]]:
    """Pull the rate list out of the standard ``{data, meta}`` envelope.

    Tolerates a bare list or a bare object so a transport that already unwraps
    does not need special-casing.
    """
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            return []
    if isinstance(body, list):
        return [r for r in body if isinstance(r, dict)]
    if not isinstance(body, dict):
        return []
    data = body.get("data", body)
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict):
        rates = data.get("rates")
        if isinstance(rates, list):
            return [r for r in rates if isinstance(r, dict)]
        if any(k in data for k in ("input_per_1k", "per_vcpu_hour", "per_1k")):
            return [data]
    return []


_client: RatesClient | None = None


def get_rates_client(**kwargs: Any) -> RatesClient:
    """Process-wide client, so the cache survives across warm invocations.

    Keyword arguments apply only on first construction; use
    :func:`reset_rates_client` in tests.
    """
    global _client
    if _client is None:
        _client = RatesClient(**kwargs)
    return _client


def reset_rates_client() -> None:
    """Drop the process-wide client. For tests."""
    global _client
    _client = None
