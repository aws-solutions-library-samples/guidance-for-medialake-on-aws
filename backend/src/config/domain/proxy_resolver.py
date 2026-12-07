"""Four-tier Proxy Resolver — pure domain module (no AWS imports).

Determines how a satellite Lambda reaches an AWS service by evaluating
tiers in strict order:

  Tier 1  (LOCAL)              — service available in satellite region
  Tier 1b (INFERENCE_PROFILE)  — Bedrock cross-region inference profile (sync-only)
  Tier 2  (ACCOUNT_LOCAL_PROXY)— proxy Lambda in same account, different region
  Tier 3  (PRIMARY_PROXY)      — route through primary API Gateway
  Tier 4  (NEAREST_PROXY)      — nearest available proxy region

Returns an ``ExecutionStrategy`` on first match.  Raises
``ServiceUnavailableError`` if no tier can satisfy the request.

Capability lookups are cached with a 5-minute TTL.

"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

# ---------------------------------------------------------------------------
# Public types
# ---------------------------------------------------------------------------


class ProxyTier(StrEnum):
    """Proxy resolution tier — evaluated in strict order."""

    LOCAL = "LOCAL"
    INFERENCE_PROFILE = "INFERENCE_PROFILE"
    ACCOUNT_LOCAL_PROXY = "ACCOUNT_LOCAL_PROXY"
    PRIMARY_PROXY = "PRIMARY_PROXY"
    NEAREST_PROXY = "NEAREST_PROXY"


@dataclass(frozen=True)
class ExecutionStrategy:
    """Result of proxy resolution — describes how to reach a service."""

    tier: ProxyTier
    region: str
    account_id: str
    proxy_lambda_arn: str | None = None
    api_gateway_url: str | None = None
    profile_arn: str | None = None


class ServiceUnavailableError(Exception):
    """Raised when no tier can satisfy the service request."""

    def __init__(self, service: str, capability: str, tiers_attempted: list[str]) -> None:
        self.service = service
        self.capability = capability
        self.tiers_attempted = tiers_attempted
        super().__init__(
            f"Service '{service}' capability '{capability}' unavailable. "
            f"Tiers attempted: {', '.join(tiers_attempted)}"
        )


# ---------------------------------------------------------------------------
# Capability record protocol (matches RegionalCapability shape)
# ---------------------------------------------------------------------------


class CapabilityRecord(Protocol):
    """Minimal interface for a capability record."""

    service: str
    capability: str
    region: str
    available: bool
    async_supported: bool
    inference_profile: str | None
    category: str


# ---------------------------------------------------------------------------
# Capability cache
# ---------------------------------------------------------------------------

_CACHE_TTL_SECONDS = 300  # 5 minutes


@dataclass
class _CacheEntry:
    value: Any
    expires_at: float


class CapabilityCache:
    """Simple dict + timestamp cache for capability lookups."""

    def __init__(self, ttl: int = _CACHE_TTL_SECONDS) -> None:
        self._store: dict[str, _CacheEntry] = {}
        self._ttl = ttl

    def get(self, key: str) -> Any | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        if time.monotonic() > entry.expires_at:
            del self._store[key]
            return None
        return entry.value

    def put(self, key: str, value: Any) -> None:
        self._store[key] = _CacheEntry(value=value, expires_at=time.monotonic() + self._ttl)

    def clear(self) -> None:
        self._store.clear()


# Module-level cache instance
_capability_cache = CapabilityCache()


def get_capability_cache() -> CapabilityCache:
    """Return the module-level capability cache (for testing)."""
    return _capability_cache


# ---------------------------------------------------------------------------
# Proxy configuration types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProxyRegionInfo:
    """Describes a proxy region available in the same account."""

    region: str
    proxy_lambda_arn: str
    available_services: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Core resolution logic
# ---------------------------------------------------------------------------


# Type alias for the capability lookup callback
GetCapabilityFn = Callable[[str, str, str], CapabilityRecord | None]


def resolve_execution_strategy(
    service: str,
    capability: str,
    satellite_region: str,
    satellite_account_id: str,
    requires_async: bool,
    *,
    get_capability: GetCapabilityFn,
    proxy_regions: list[ProxyRegionInfo] | None = None,
    primary_region: str = "us-east-1",
    primary_api_gateway_url: str | None = None,
) -> ExecutionStrategy:
    """Four-tier resolution: Local → Inference Profile → Account-Local Proxy → Primary Proxy → Nearest.

    Parameters
    ----------
    service:
        AWS service name (e.g. "textract", "bedrock").
    capability:
        Specific capability (e.g. "document-analysis", "invoke-model").
    satellite_region:
        The region where the calling Lambda runs.
    satellite_account_id:
        The account where the calling Lambda runs.
    requires_async:
        Whether the operation needs async support.
    get_capability:
        Callback ``(service, capability, region) -> CapabilityRecord | None``.
        The resolver uses this to query the capability registry.
    proxy_regions:
        List of proxy regions deployed in the same account.
    primary_region:
        The primary control-plane region.
    primary_api_gateway_url:
        URL of the primary API Gateway for Tier 3.

    Returns
    -------
    ExecutionStrategy with the resolved tier and routing info.

    Raises
    ------
    ServiceUnavailableError
        If no tier can satisfy the request.
    """
    tiers_attempted: list[str] = []

    # --- Tier 1: LOCAL ---------------------------------------------------
    cap = _get_cached_capability(get_capability, service, capability, satellite_region)
    tiers_attempted.append(ProxyTier.LOCAL)
    if cap is not None and cap.available and (not requires_async or cap.async_supported):
        return ExecutionStrategy(
            tier=ProxyTier.LOCAL,
            region=satellite_region,
            account_id=satellite_account_id,
        )

    # --- Tier 1b: INFERENCE_PROFILE (sync-only, Bedrock-only) -----------
    tiers_attempted.append(ProxyTier.INFERENCE_PROFILE)
    if not requires_async and service == "bedrock":
        cap_ip = _get_cached_capability(get_capability, service, capability, satellite_region)
        if cap_ip is not None and cap_ip.inference_profile:
            return ExecutionStrategy(
                tier=ProxyTier.INFERENCE_PROFILE,
                region=satellite_region,
                account_id=satellite_account_id,
                profile_arn=cap_ip.inference_profile,
            )

    # --- Tier 2: ACCOUNT_LOCAL_PROXY ------------------------------------
    tiers_attempted.append(ProxyTier.ACCOUNT_LOCAL_PROXY)
    if proxy_regions:
        for proxy in proxy_regions:
            proxy_cap = _get_cached_capability(get_capability, service, capability, proxy.region)
            if (
                proxy_cap is not None
                and proxy_cap.available
                and (not requires_async or proxy_cap.async_supported)
            ):
                return ExecutionStrategy(
                    tier=ProxyTier.ACCOUNT_LOCAL_PROXY,
                    region=proxy.region,
                    account_id=satellite_account_id,
                    proxy_lambda_arn=proxy.proxy_lambda_arn,
                )

    # --- Tier 3: PRIMARY_PROXY ------------------------------------------
    tiers_attempted.append(ProxyTier.PRIMARY_PROXY)
    primary_cap = _get_cached_capability(get_capability, service, capability, primary_region)
    if (
        primary_cap is not None
        and primary_cap.available
        and (not requires_async or primary_cap.async_supported)
    ):
        return ExecutionStrategy(
            tier=ProxyTier.PRIMARY_PROXY,
            region=primary_region,
            account_id=satellite_account_id,
            api_gateway_url=primary_api_gateway_url,
        )

    # --- Tier 4: NEAREST_PROXY ------------------------------------------
    tiers_attempted.append(ProxyTier.NEAREST_PROXY)
    if proxy_regions:
        for proxy in proxy_regions:
            nearest_cap = _get_cached_capability(get_capability, service, capability, proxy.region)
            if nearest_cap is not None and nearest_cap.available:
                # Accept even if async mismatch — best effort
                return ExecutionStrategy(
                    tier=ProxyTier.NEAREST_PROXY,
                    region=proxy.region,
                    account_id=satellite_account_id,
                    proxy_lambda_arn=proxy.proxy_lambda_arn,
                )

    # --- No tier satisfied -----------------------------------------------
    raise ServiceUnavailableError(service, capability, tiers_attempted)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _get_cached_capability(
    get_capability: GetCapabilityFn,
    service: str,
    capability: str,
    region: str,
) -> CapabilityRecord | None:
    """Look up a capability, using the module-level cache."""
    cache_key = f"{service}#{capability}#{region}"
    cached = _capability_cache.get(cache_key)
    if cached is not None:
        return cached

    result = get_capability(service, capability, region)
    if result is not None:
        _capability_cache.put(cache_key, result)
    return result
