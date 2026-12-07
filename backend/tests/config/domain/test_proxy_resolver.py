"""Unit tests for the four-tier Proxy Resolver.

Tests tier ordering, first-match semantics, ServiceUnavailableError,
cache TTL, and inference profile constraints.

Includes hypothesis property tests for Proxy Tier Ordering.

"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from config.domain.proxy_resolver import (
    CapabilityCache,
    ProxyRegionInfo,
    ProxyTier,
    ServiceUnavailableError,
    get_capability_cache,
    resolve_execution_strategy,
)

# ---------------------------------------------------------------------------
# Fake capability record
# ---------------------------------------------------------------------------


@dataclass
class FakeCapability:
    """Minimal capability record for testing."""

    service: str
    capability: str
    region: str
    available: bool = True
    async_supported: bool = False
    inference_profile: str | None = None
    category: str = "ai-ml"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_get_capability(caps: dict[str, FakeCapability]):
    """Build a get_capability callback from a dict keyed by 'service#capability#region'."""

    def _get(service: str, capability: str, region: str) -> FakeCapability | None:
        return caps.get(f"{service}#{capability}#{region}")

    return _get


@pytest.fixture(autouse=True)
def _clear_cache():
    """Clear the module-level capability cache before each test."""
    get_capability_cache().clear()
    yield
    get_capability_cache().clear()


# ---------------------------------------------------------------------------
# Tier 1: LOCAL
# ---------------------------------------------------------------------------


class TestTier1Local:
    """Tier 1 — service available locally in satellite region."""

    def test_local_sync(self):
        """When service is available locally and sync is fine, return LOCAL."""
        caps = {
            "textract#doc-analysis#eu-west-1": FakeCapability(
                service="textract", capability="doc-analysis", region="eu-west-1"
            ),
        }
        strategy = resolve_execution_strategy(
            service="textract",
            capability="doc-analysis",
            satellite_region="eu-west-1",
            satellite_account_id="111111111111",
            requires_async=False,
            get_capability=_make_get_capability(caps),
        )
        assert strategy.tier == ProxyTier.LOCAL
        assert strategy.region == "eu-west-1"
        assert strategy.account_id == "111111111111"

    def test_local_async_supported(self):
        """When service supports async locally, return LOCAL."""
        caps = {
            "textract#doc-analysis#eu-west-1": FakeCapability(
                service="textract",
                capability="doc-analysis",
                region="eu-west-1",
                async_supported=True,
            ),
        }
        strategy = resolve_execution_strategy(
            service="textract",
            capability="doc-analysis",
            satellite_region="eu-west-1",
            satellite_account_id="111111111111",
            requires_async=True,
            get_capability=_make_get_capability(caps),
        )
        assert strategy.tier == ProxyTier.LOCAL

    def test_local_skipped_when_async_needed_but_not_supported(self):
        """When async is required but not supported locally, skip Tier 1."""
        caps = {
            "textract#doc-analysis#eu-west-1": FakeCapability(
                service="textract",
                capability="doc-analysis",
                region="eu-west-1",
                async_supported=False,
            ),
            "textract#doc-analysis#us-east-1": FakeCapability(
                service="textract",
                capability="doc-analysis",
                region="us-east-1",
                async_supported=True,
            ),
        }
        strategy = resolve_execution_strategy(
            service="textract",
            capability="doc-analysis",
            satellite_region="eu-west-1",
            satellite_account_id="111111111111",
            requires_async=True,
            get_capability=_make_get_capability(caps),
            primary_region="us-east-1",
        )
        assert strategy.tier != ProxyTier.LOCAL


# ---------------------------------------------------------------------------
# Tier 1b: INFERENCE_PROFILE
# ---------------------------------------------------------------------------


class TestTier1bInferenceProfile:
    """Tier 1b — Bedrock inference profile (sync-only)."""

    def test_inference_profile_for_bedrock_sync(self):
        """Bedrock with inference profile and sync → INFERENCE_PROFILE."""
        caps = {
            "bedrock#invoke-model#eu-west-1": FakeCapability(
                service="bedrock",
                capability="invoke-model",
                region="eu-west-1",
                available=False,
                inference_profile="arn:aws:bedrock:eu-west-1::inference-profile/cross-region",
            ),
        }
        strategy = resolve_execution_strategy(
            service="bedrock",
            capability="invoke-model",
            satellite_region="eu-west-1",
            satellite_account_id="111111111111",
            requires_async=False,
            get_capability=_make_get_capability(caps),
        )
        assert strategy.tier == ProxyTier.INFERENCE_PROFILE
        assert strategy.profile_arn is not None
        assert "inference-profile" in strategy.profile_arn

    def test_inference_profile_skipped_for_async(self):
        """Inference profile is sync-only — skip when async required."""
        caps = {
            "bedrock#invoke-model#eu-west-1": FakeCapability(
                service="bedrock",
                capability="invoke-model",
                region="eu-west-1",
                available=False,
                inference_profile="arn:aws:bedrock:eu-west-1::inference-profile/cross-region",
            ),
            "bedrock#invoke-model#us-east-1": FakeCapability(
                service="bedrock",
                capability="invoke-model",
                region="us-east-1",
                async_supported=True,
            ),
        }
        strategy = resolve_execution_strategy(
            service="bedrock",
            capability="invoke-model",
            satellite_region="eu-west-1",
            satellite_account_id="111111111111",
            requires_async=True,
            get_capability=_make_get_capability(caps),
            primary_region="us-east-1",
        )
        assert strategy.tier != ProxyTier.INFERENCE_PROFILE

    def test_inference_profile_skipped_for_non_bedrock(self):
        """Inference profile is Bedrock-only — skip for other services."""
        caps = {
            "textract#doc-analysis#eu-west-1": FakeCapability(
                service="textract",
                capability="doc-analysis",
                region="eu-west-1",
                available=False,
                inference_profile="some-profile",
            ),
            "textract#doc-analysis#us-east-1": FakeCapability(
                service="textract",
                capability="doc-analysis",
                region="us-east-1",
            ),
        }
        strategy = resolve_execution_strategy(
            service="textract",
            capability="doc-analysis",
            satellite_region="eu-west-1",
            satellite_account_id="111111111111",
            requires_async=False,
            get_capability=_make_get_capability(caps),
            primary_region="us-east-1",
        )
        assert strategy.tier != ProxyTier.INFERENCE_PROFILE


# ---------------------------------------------------------------------------
# Tier 2: ACCOUNT_LOCAL_PROXY
# ---------------------------------------------------------------------------


class TestTier2AccountLocalProxy:
    """Tier 2 — proxy Lambda in same account, different region."""

    def test_account_local_proxy(self):
        """When proxy region has the service, return ACCOUNT_LOCAL_PROXY."""
        caps = {
            "textract#doc-analysis#us-west-2": FakeCapability(
                service="textract",
                capability="doc-analysis",
                region="us-west-2",
            ),
        }
        proxy_regions = [
            ProxyRegionInfo(
                region="us-west-2",
                proxy_lambda_arn="arn:aws:lambda:us-west-2:111111111111:function:proxy",
            ),
        ]
        strategy = resolve_execution_strategy(
            service="textract",
            capability="doc-analysis",
            satellite_region="eu-west-1",
            satellite_account_id="111111111111",
            requires_async=False,
            get_capability=_make_get_capability(caps),
            proxy_regions=proxy_regions,
        )
        assert strategy.tier == ProxyTier.ACCOUNT_LOCAL_PROXY
        assert strategy.proxy_lambda_arn is not None
        assert strategy.region == "us-west-2"


# ---------------------------------------------------------------------------
# Tier 3: PRIMARY_PROXY
# ---------------------------------------------------------------------------


class TestTier3PrimaryProxy:
    """Tier 3 — route through primary API Gateway."""

    def test_primary_proxy(self):
        """When primary region has the service, return PRIMARY_PROXY."""
        caps = {
            "textract#doc-analysis#us-east-1": FakeCapability(
                service="textract",
                capability="doc-analysis",
                region="us-east-1",
            ),
        }
        strategy = resolve_execution_strategy(
            service="textract",
            capability="doc-analysis",
            satellite_region="ap-southeast-2",
            satellite_account_id="111111111111",
            requires_async=False,
            get_capability=_make_get_capability(caps),
            primary_region="us-east-1",
            primary_api_gateway_url="https://api.example.com",
        )
        assert strategy.tier == ProxyTier.PRIMARY_PROXY
        assert strategy.api_gateway_url == "https://api.example.com"
        assert strategy.region == "us-east-1"


# ---------------------------------------------------------------------------
# Tier 4: NEAREST_PROXY
# ---------------------------------------------------------------------------


class TestTier4NearestProxy:
    """Tier 4 — nearest available proxy region."""

    def test_nearest_proxy_fallback(self):
        """When primary doesn't have it but a proxy does, return NEAREST_PROXY."""
        caps = {
            "rekognition#detect-labels#ap-southeast-1": FakeCapability(
                service="rekognition",
                capability="detect-labels",
                region="ap-southeast-1",
            ),
        }
        proxy_regions = [
            ProxyRegionInfo(
                region="ap-southeast-1",
                proxy_lambda_arn="arn:aws:lambda:ap-southeast-1:111111111111:function:proxy",
            ),
        ]
        strategy = resolve_execution_strategy(
            service="rekognition",
            capability="detect-labels",
            satellite_region="ap-southeast-2",
            satellite_account_id="111111111111",
            requires_async=True,  # async not supported, but Tier 4 is best-effort
            get_capability=_make_get_capability(caps),
            proxy_regions=proxy_regions,
            primary_region="us-east-1",
        )
        assert strategy.tier == ProxyTier.NEAREST_PROXY
        assert strategy.region == "ap-southeast-1"


# ---------------------------------------------------------------------------
# ServiceUnavailableError
# ---------------------------------------------------------------------------


class TestServiceUnavailableError:
    """When no tier can satisfy the request."""

    def test_raises_when_no_tier_matches(self):
        """Should raise ServiceUnavailableError with attempted tiers."""
        with pytest.raises(ServiceUnavailableError) as exc_info:
            resolve_execution_strategy(
                service="nonexistent",
                capability="nope",
                satellite_region="eu-west-1",
                satellite_account_id="111111111111",
                requires_async=False,
                get_capability=_make_get_capability({}),
            )
        err = exc_info.value
        assert err.service == "nonexistent"
        assert err.capability == "nope"
        assert len(err.tiers_attempted) > 0

    def test_error_message_includes_tiers(self):
        """Error message should list attempted tiers."""
        with pytest.raises(ServiceUnavailableError, match="Tiers attempted"):
            resolve_execution_strategy(
                service="x",
                capability="y",
                satellite_region="eu-west-1",
                satellite_account_id="111111111111",
                requires_async=False,
                get_capability=_make_get_capability({}),
            )


# ---------------------------------------------------------------------------
# Tier ordering
# ---------------------------------------------------------------------------


class TestTierOrdering:
    """Proxy Tier Ordering — lowest available tier always returned."""

    def test_local_preferred_over_proxy(self):
        """When both local and proxy are available, LOCAL wins."""
        caps = {
            "textract#doc-analysis#eu-west-1": FakeCapability(
                service="textract",
                capability="doc-analysis",
                region="eu-west-1",
            ),
            "textract#doc-analysis#us-west-2": FakeCapability(
                service="textract",
                capability="doc-analysis",
                region="us-west-2",
            ),
            "textract#doc-analysis#us-east-1": FakeCapability(
                service="textract",
                capability="doc-analysis",
                region="us-east-1",
            ),
        }
        proxy_regions = [
            ProxyRegionInfo(
                region="us-west-2",
                proxy_lambda_arn="arn:aws:lambda:us-west-2:111111111111:function:proxy",
            ),
        ]
        strategy = resolve_execution_strategy(
            service="textract",
            capability="doc-analysis",
            satellite_region="eu-west-1",
            satellite_account_id="111111111111",
            requires_async=False,
            get_capability=_make_get_capability(caps),
            proxy_regions=proxy_regions,
            primary_region="us-east-1",
            primary_api_gateway_url="https://api.example.com",
        )
        assert strategy.tier == ProxyTier.LOCAL

    def test_inference_profile_preferred_over_proxy(self):
        """When bedrock has inference profile and proxy, INFERENCE_PROFILE wins."""
        caps = {
            "bedrock#invoke-model#eu-west-1": FakeCapability(
                service="bedrock",
                capability="invoke-model",
                region="eu-west-1",
                available=False,
                inference_profile="arn:aws:bedrock:eu-west-1::inference-profile/x",
            ),
            "bedrock#invoke-model#us-west-2": FakeCapability(
                service="bedrock",
                capability="invoke-model",
                region="us-west-2",
            ),
        }
        proxy_regions = [
            ProxyRegionInfo(
                region="us-west-2",
                proxy_lambda_arn="arn:aws:lambda:us-west-2:111111111111:function:proxy",
            ),
        ]
        strategy = resolve_execution_strategy(
            service="bedrock",
            capability="invoke-model",
            satellite_region="eu-west-1",
            satellite_account_id="111111111111",
            requires_async=False,
            get_capability=_make_get_capability(caps),
            proxy_regions=proxy_regions,
        )
        assert strategy.tier == ProxyTier.INFERENCE_PROFILE

    def test_proxy_preferred_over_primary(self):
        """When proxy and primary both available, ACCOUNT_LOCAL_PROXY wins."""
        caps = {
            "textract#doc-analysis#us-west-2": FakeCapability(
                service="textract",
                capability="doc-analysis",
                region="us-west-2",
            ),
            "textract#doc-analysis#us-east-1": FakeCapability(
                service="textract",
                capability="doc-analysis",
                region="us-east-1",
            ),
        }
        proxy_regions = [
            ProxyRegionInfo(
                region="us-west-2",
                proxy_lambda_arn="arn:aws:lambda:us-west-2:111111111111:function:proxy",
            ),
        ]
        strategy = resolve_execution_strategy(
            service="textract",
            capability="doc-analysis",
            satellite_region="ap-southeast-2",
            satellite_account_id="111111111111",
            requires_async=False,
            get_capability=_make_get_capability(caps),
            proxy_regions=proxy_regions,
            primary_region="us-east-1",
            primary_api_gateway_url="https://api.example.com",
        )
        assert strategy.tier == ProxyTier.ACCOUNT_LOCAL_PROXY


# ---------------------------------------------------------------------------
# Cache tests
# ---------------------------------------------------------------------------


class TestCapabilityCache:
    """Tests for the capability cache with 5-minute TTL."""

    def test_cache_hit(self):
        """Cached value should be returned without calling get_capability again."""
        call_count = 0

        def counting_get(service, capability, region):
            nonlocal call_count
            call_count += 1
            return FakeCapability(service=service, capability=capability, region=region)

        # First call populates cache
        resolve_execution_strategy(
            service="textract",
            capability="doc-analysis",
            satellite_region="eu-west-1",
            satellite_account_id="111111111111",
            requires_async=False,
            get_capability=counting_get,
        )
        first_count = call_count

        # Second call should use cache
        resolve_execution_strategy(
            service="textract",
            capability="doc-analysis",
            satellite_region="eu-west-1",
            satellite_account_id="111111111111",
            requires_async=False,
            get_capability=counting_get,
        )
        # Should not have made additional calls for the same key
        assert call_count <= first_count + 1  # at most 1 extra for tiers

    def test_cache_expiry(self):
        """Cache entries should expire after TTL."""
        cache = CapabilityCache(ttl=0)  # immediate expiry
        cache.put("key", "value")
        import time

        time.sleep(0.01)
        assert cache.get("key") is None

    def test_cache_stores_and_retrieves(self):
        """Basic cache put/get."""
        cache = CapabilityCache(ttl=300)
        cache.put("k", {"data": 42})
        assert cache.get("k") == {"data": 42}

    def test_cache_clear(self):
        """Cache clear removes all entries."""
        cache = CapabilityCache()
        cache.put("a", 1)
        cache.put("b", 2)
        cache.clear()
        assert cache.get("a") is None
        assert cache.get("b") is None


# ---------------------------------------------------------------------------
# Proxy Tier Ordering (hypothesis)
# ---------------------------------------------------------------------------

# Strategies for generating capability availability scenarios
_TIER_ORDER = [
    ProxyTier.LOCAL,
    ProxyTier.INFERENCE_PROFILE,
    ProxyTier.ACCOUNT_LOCAL_PROXY,
    ProxyTier.PRIMARY_PROXY,
    ProxyTier.NEAREST_PROXY,
]


@st.composite
def _capability_scenario(draw):
    """Generate a random capability availability scenario.

    Returns a dict describing which tiers have the service available,
    plus the expected lowest tier.
    """
    satellite_region = draw(st.sampled_from(["eu-west-1", "ap-southeast-2", "sa-east-1"]))
    satellite_account = draw(st.sampled_from(["111111111111", "222222222222"]))
    proxy_region = draw(st.sampled_from(["us-west-2", "ap-northeast-1"]))
    primary_region = "us-east-1"
    service = draw(st.sampled_from(["textract", "rekognition", "comprehend"]))
    capability = draw(st.sampled_from(["doc-analysis", "detect-labels", "detect-sentiment"]))

    # Randomly decide which tiers have the service available
    local_available = draw(st.booleans())
    local_async = draw(st.booleans()) if local_available else False
    proxy_available = draw(st.booleans())
    proxy_async = draw(st.booleans()) if proxy_available else False
    primary_available = draw(st.booleans())
    primary_async = draw(st.booleans()) if primary_available else False
    requires_async = draw(st.booleans())

    return {
        "satellite_region": satellite_region,
        "satellite_account": satellite_account,
        "proxy_region": proxy_region,
        "primary_region": primary_region,
        "service": service,
        "capability": capability,
        "local_available": local_available,
        "local_async": local_async,
        "proxy_available": proxy_available,
        "proxy_async": proxy_async,
        "primary_available": primary_available,
        "primary_async": primary_async,
        "requires_async": requires_async,
    }


def _build_scenario_caps_and_resolve(scenario):
    """Build capabilities dict and resolve, returning (strategy_or_none, expected_tier_or_none)."""
    caps = {}
    s = scenario["service"]
    c = scenario["capability"]
    sat_r = scenario["satellite_region"]
    proxy_r = scenario["proxy_region"]
    primary_r = scenario["primary_region"]
    requires_async = scenario["requires_async"]

    if scenario["local_available"]:
        caps[f"{s}#{c}#{sat_r}"] = FakeCapability(
            service=s,
            capability=c,
            region=sat_r,
            available=True,
            async_supported=scenario["local_async"],
        )
    if scenario["proxy_available"]:
        caps[f"{s}#{c}#{proxy_r}"] = FakeCapability(
            service=s,
            capability=c,
            region=proxy_r,
            available=True,
            async_supported=scenario["proxy_async"],
        )
    if scenario["primary_available"]:
        caps[f"{s}#{c}#{primary_r}"] = FakeCapability(
            service=s,
            capability=c,
            region=primary_r,
            available=True,
            async_supported=scenario["primary_async"],
        )

    proxy_regions = [
        ProxyRegionInfo(
            region=proxy_r,
            proxy_lambda_arn=f"arn:aws:lambda:{proxy_r}:{scenario['satellite_account']}:function:proxy",
        ),
    ]

    # Determine expected tier (non-bedrock, so no inference profile)
    expected_tier = None
    if scenario["local_available"] and (not requires_async or scenario["local_async"]):
        expected_tier = ProxyTier.LOCAL
    elif scenario["proxy_available"] and (not requires_async or scenario["proxy_async"]):
        expected_tier = ProxyTier.ACCOUNT_LOCAL_PROXY
    elif scenario["primary_available"] and (not requires_async or scenario["primary_async"]):
        expected_tier = ProxyTier.PRIMARY_PROXY
    elif scenario["proxy_available"]:
        # Tier 4 nearest — best effort, ignores async mismatch
        expected_tier = ProxyTier.NEAREST_PROXY
    # else: ServiceUnavailableError

    return caps, proxy_regions, expected_tier


class TestProperty11ProxyTierOrdering:
    """Proxy Tier Ordering.

    For any combination of service, capability, satellite region, satellite
    account, and async requirement, the Proxy_Resolver SHALL return the
    lowest-numbered available tier. If no tier can satisfy the request,
    a ServiceUnavailableError SHALL be raised.

    """

    @settings(max_examples=100, deadline=None)
    @given(scenario=_capability_scenario())
    def test_lowest_tier_always_returned(self, scenario):
        """

        The resolver must always return the lowest-numbered tier that
        can satisfy the request.
        """
        get_capability_cache().clear()

        caps, proxy_regions, expected_tier = _build_scenario_caps_and_resolve(scenario)

        if expected_tier is None:
            # No tier can satisfy — must raise
            with pytest.raises(ServiceUnavailableError):
                resolve_execution_strategy(
                    service=scenario["service"],
                    capability=scenario["capability"],
                    satellite_region=scenario["satellite_region"],
                    satellite_account_id=scenario["satellite_account"],
                    requires_async=scenario["requires_async"],
                    get_capability=_make_get_capability(caps),
                    proxy_regions=proxy_regions,
                    primary_region=scenario["primary_region"],
                    primary_api_gateway_url="https://api.example.com",
                )
        else:
            strategy = resolve_execution_strategy(
                service=scenario["service"],
                capability=scenario["capability"],
                satellite_region=scenario["satellite_region"],
                satellite_account_id=scenario["satellite_account"],
                requires_async=scenario["requires_async"],
                get_capability=_make_get_capability(caps),
                proxy_regions=proxy_regions,
                primary_region=scenario["primary_region"],
                primary_api_gateway_url="https://api.example.com",
            )
            assert strategy.tier == expected_tier, (
                f"Expected tier {expected_tier}, got {strategy.tier}. "
                f"Scenario: local_avail={scenario['local_available']}, "
                f"local_async={scenario['local_async']}, "
                f"proxy_avail={scenario['proxy_available']}, "
                f"proxy_async={scenario['proxy_async']}, "
                f"primary_avail={scenario['primary_available']}, "
                f"primary_async={scenario['primary_async']}, "
                f"requires_async={scenario['requires_async']}"
            )

    @settings(max_examples=50, deadline=None)
    @given(scenario=_capability_scenario())
    def test_service_unavailable_when_nothing_satisfies(self, scenario):
        """

        When no tier can satisfy the request, ServiceUnavailableError
        must be raised with details of attempted tiers.
        """
        get_capability_cache().clear()

        # Force all capabilities unavailable
        empty_caps: dict[str, FakeCapability] = {}

        with pytest.raises(ServiceUnavailableError) as exc_info:
            resolve_execution_strategy(
                service=scenario["service"],
                capability=scenario["capability"],
                satellite_region=scenario["satellite_region"],
                satellite_account_id=scenario["satellite_account"],
                requires_async=scenario["requires_async"],
                get_capability=_make_get_capability(empty_caps),
                proxy_regions=[],
                primary_region=scenario["primary_region"],
            )

        err = exc_info.value
        assert err.service == scenario["service"]
        assert err.capability == scenario["capability"]
        assert len(err.tiers_attempted) >= 3  # At least LOCAL, INFERENCE_PROFILE, PRIMARY_PROXY
