"""Unit tests for the Capability Registry.

Tests seeding, querying, tenant overrides, and nightly refresh
of the per-service, per-capability, per-region availability registry.

Includes hypothesis property tests for Capability Override Precedence.

"""

from __future__ import annotations

import os
from unittest.mock import patch

import boto3
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from moto import mock_aws

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

TABLE_NAME = "test-config-table"


def _create_config_table() -> None:
    """Create a mock DynamoDB table matching the Config Service schema."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture()
def _aws_env():
    """Set required env vars for the registry."""
    with patch.dict(os.environ, {"AWS_DEFAULT_REGION": "us-east-1", "PRIMARY_REGION": "us-east-1"}):
        yield


@pytest.fixture()
def registry(_aws_env):
    """Create a CapabilityRegistry backed by a moto DynamoDB table."""
    with mock_aws():
        _create_config_table()
        from config.infra.capability_registry import CapabilityRegistry

        reg = CapabilityRegistry(table_name=TABLE_NAME)
        yield reg


# ---------------------------------------------------------------------------
# Seeding tests
# ---------------------------------------------------------------------------


class TestSeedSystemCapabilities:
    """Tests for seed_system_capabilities()."""

    def test_seed_returns_positive_count(self, registry):
        """Seeding should write a positive number of records."""
        count = registry.seed_system_capabilities()
        assert count > 0

    def test_seed_creates_aws_ai_ml_records(self, registry):
        """Seeded data should include AWS AI/ML services like bedrock and textract."""
        registry.seed_system_capabilities()
        caps = registry.list_capabilities("SYSTEM", service="bedrock")
        assert len(caps) > 0
        assert all(c.service == "bedrock" for c in caps)

        textract_caps = registry.list_capabilities("SYSTEM", service="textract")
        assert len(textract_caps) > 0

    def test_seed_creates_third_party_records(self, registry):
        """Seeded data should include third-party APIs with source='static' and category='third-party'."""
        registry.seed_system_capabilities()

        for service_name in ("twelvelabs", "openai", "anthropic", "runway"):
            caps = registry.list_capabilities("SYSTEM", service=service_name)
            assert len(caps) > 0, f"No capabilities found for {service_name}"
            for cap in caps:
                assert cap.source == "static", f"{service_name} should have source='static'"
                assert cap.category == "third-party", (
                    f"{service_name} should have category='third-party'"
                )

    def test_seed_third_party_has_endpoints(self, registry):
        """Third-party API entries should have endpoint URLs."""
        registry.seed_system_capabilities()

        openai_caps = registry.list_capabilities("SYSTEM", service="openai")
        assert all(c.endpoint is not None for c in openai_caps)

        anthropic_caps = registry.list_capabilities("SYSTEM", service="anthropic")
        assert all(c.endpoint is not None for c in anthropic_caps)

    def test_seed_creates_data_service_records(self, registry):
        """Seeded data should include OpenSearch and Neptune with PRIMARY_ONLY availability."""
        registry.seed_system_capabilities()

        os_caps = registry.list_capabilities("SYSTEM", service="opensearch")
        assert len(os_caps) > 0
        assert all(c.category == "data" for c in os_caps)
        assert all(c.source == "static" for c in os_caps)

        neptune_caps = registry.list_capabilities("SYSTEM", service="neptune")
        assert len(neptune_caps) > 0
        assert all(c.category == "data" for c in neptune_caps)

    def test_seed_is_idempotent(self, registry):
        """Running seed twice should produce the same count (overwrites, no duplicates)."""
        count1 = registry.seed_system_capabilities()
        count2 = registry.seed_system_capabilities()
        assert count1 == count2

        # Verify no duplicates in query results
        all_caps = registry.list_capabilities("SYSTEM")
        service_cap_region_keys = {f"{c.service}#{c.capability}#{c.region}" for c in all_caps}
        assert len(service_cap_region_keys) == len(all_caps)

    def test_seed_covers_media_services(self, registry):
        """Seeded data should include media services like mediaconvert."""
        registry.seed_system_capabilities()
        caps = registry.list_capabilities("SYSTEM", service="mediaconvert")
        assert len(caps) > 0
        assert all(c.category == "media" for c in caps)


# ---------------------------------------------------------------------------
# Query tests
# ---------------------------------------------------------------------------


class TestGetCapability:
    """Tests for get_capability()."""

    def test_get_existing_system_capability(self, registry):
        """Should return a system capability by service/capability/region."""
        registry.seed_system_capabilities()
        cap = registry.get_capability("tenant-1", "bedrock", "invoke-model", "us-east-1")
        assert cap is not None
        assert cap.service == "bedrock"
        assert cap.capability == "invoke-model"
        assert cap.region == "us-east-1"
        assert cap.available is True

    def test_get_nonexistent_capability_returns_none(self, registry):
        """Should return None for a capability that doesn't exist."""
        registry.seed_system_capabilities()
        cap = registry.get_capability("tenant-1", "nonexistent", "nope", "us-east-1")
        assert cap is None

    def test_get_capability_for_third_party(self, registry):
        """Should return third-party capabilities correctly."""
        registry.seed_system_capabilities()
        cap = registry.get_capability("tenant-1", "openai", "chat-completion", "us-east-1")
        assert cap is not None
        assert cap.source == "static"
        assert cap.category == "third-party"
        assert cap.endpoint is not None


class TestListCapabilities:
    """Tests for list_capabilities()."""

    def test_list_all_system_capabilities(self, registry):
        """Listing all system capabilities should return all seeded records."""
        count = registry.seed_system_capabilities()
        caps = registry.list_capabilities("SYSTEM")
        assert len(caps) == count

    def test_list_filtered_by_service(self, registry):
        """Filtering by service should return only matching records."""
        registry.seed_system_capabilities()
        caps = registry.list_capabilities("SYSTEM", service="rekognition")
        assert len(caps) > 0
        assert all(c.service == "rekognition" for c in caps)

    def test_list_filtered_by_region(self, registry):
        """Filtering by region should return only matching records."""
        registry.seed_system_capabilities()
        caps = registry.list_capabilities("SYSTEM", region="us-east-1")
        assert len(caps) > 0
        assert all(c.region == "us-east-1" for c in caps)

    def test_list_filtered_by_service_and_region(self, registry):
        """Filtering by both service and region should narrow results."""
        registry.seed_system_capabilities()
        caps = registry.list_capabilities("SYSTEM", service="bedrock", region="us-east-1")
        assert len(caps) > 0
        assert all(c.service == "bedrock" and c.region == "us-east-1" for c in caps)


# ---------------------------------------------------------------------------
# Tenant override tests
# ---------------------------------------------------------------------------


class TestTenantOverrides:
    """Tests for set_tenant_override() and override precedence."""

    def test_override_takes_precedence_over_system(self, registry):
        """Tenant override should be returned instead of system default.

        **Capability Override Precedence**
        """
        registry.seed_system_capabilities()

        # Set tenant override to disable bedrock in us-east-1
        registry.set_tenant_override(
            tenant_id="tenant-1",
            service="bedrock",
            capability="invoke-model",
            region="us-east-1",
            override={"available": False, "category": "ai-ml"},
        )

        cap = registry.get_capability("tenant-1", "bedrock", "invoke-model", "us-east-1")
        assert cap is not None
        assert cap.available is False
        assert cap.source == "tenant_override"

    def test_system_default_returned_when_no_override(self, registry):
        """Without a tenant override, system default should be returned."""
        registry.seed_system_capabilities()
        cap = registry.get_capability("tenant-1", "bedrock", "invoke-model", "us-east-1")
        assert cap is not None
        assert cap.source == "system"
        assert cap.available is True

    def test_override_in_list_replaces_system(self, registry):
        """In list_capabilities, tenant overrides should replace system defaults."""
        registry.seed_system_capabilities()

        registry.set_tenant_override(
            tenant_id="tenant-1",
            service="bedrock",
            capability="invoke-model",
            region="us-east-1",
            override={"available": False, "category": "ai-ml"},
        )

        caps = registry.list_capabilities("tenant-1", service="bedrock", region="us-east-1")
        assert len(caps) == 1
        assert caps[0].available is False
        assert caps[0].source == "tenant_override"

    def test_override_does_not_affect_other_tenants(self, registry):
        """A tenant override should not affect other tenants."""
        registry.seed_system_capabilities()

        registry.set_tenant_override(
            tenant_id="tenant-1",
            service="bedrock",
            capability="invoke-model",
            region="us-east-1",
            override={"available": False, "category": "ai-ml"},
        )

        # tenant-2 should still see system default
        cap = registry.get_capability("tenant-2", "bedrock", "invoke-model", "us-east-1")
        assert cap is not None
        assert cap.available is True
        assert cap.source == "system"

    def test_override_with_custom_endpoint(self, registry):
        """Tenant override can set a custom endpoint."""
        registry.seed_system_capabilities()

        registry.set_tenant_override(
            tenant_id="tenant-1",
            service="openai",
            capability="chat-completion",
            region="us-east-1",
            override={
                "available": True,
                "endpoint": "https://custom-proxy.example.com",
                "category": "third-party",
            },
        )

        cap = registry.get_capability("tenant-1", "openai", "chat-completion", "us-east-1")
        assert cap is not None
        assert cap.endpoint == "https://custom-proxy.example.com"
        assert cap.source == "tenant_override"


# ---------------------------------------------------------------------------
# Refresh tests
# ---------------------------------------------------------------------------


class TestRefreshCapabilities:
    """Tests for refresh_capabilities() (nightly refresh)."""

    def test_refresh_returns_same_count_as_seed(self, registry):
        """Refresh should re-seed the same number of system records."""
        seed_count = registry.seed_system_capabilities()
        refresh_count = registry.refresh_capabilities()
        assert refresh_count == seed_count

    def test_refresh_preserves_tenant_overrides(self, registry):
        """Refresh should not overwrite tenant-level overrides."""
        registry.seed_system_capabilities()

        registry.set_tenant_override(
            tenant_id="tenant-1",
            service="bedrock",
            capability="invoke-model",
            region="us-east-1",
            override={"available": False, "category": "ai-ml"},
        )

        registry.refresh_capabilities()

        # Tenant override should still be there
        cap = registry.get_capability("tenant-1", "bedrock", "invoke-model", "us-east-1")
        assert cap is not None
        assert cap.available is False
        assert cap.source == "tenant_override"


# ---------------------------------------------------------------------------
# DynamoDB key schema tests
# ---------------------------------------------------------------------------


class TestDynamoDBKeySchema:
    """Tests for DynamoDB key format."""

    def test_pk_format(self, registry):
        """PK should follow TENANT#{tenantId} pattern."""
        assert registry._pk("t-123") == "TENANT#t-123"

    def test_capability_sk_format(self, registry):
        """SK should follow CAPABILITY#{service}#{capability}#{region} pattern."""
        sk = registry._capability_sk("bedrock", "invoke-model", "us-east-1")
        assert sk == "CAPABILITY#bedrock#invoke-model#us-east-1"


# ---------------------------------------------------------------------------
# Capability Override Precedence (hypothesis)
# ---------------------------------------------------------------------------

# Strategies for generating valid override scenarios
_SERVICES = st.sampled_from(["bedrock", "textract", "rekognition", "comprehend", "openai"])
_CAPABILITIES = st.sampled_from(
    ["invoke-model", "document-analysis", "detect-labels", "detect-sentiment", "chat-completion"]
)
_REGIONS = st.sampled_from(["us-east-1", "us-west-2", "eu-west-1"])
_TENANT_IDS = st.sampled_from(["tenant-1", "tenant-2", "tenant-3", "tenant-alpha"])

# Known (service, capability) pairs that exist in the seed matrix
_KNOWN_PAIRS = st.sampled_from(
    [
        ("bedrock", "invoke-model"),
        ("textract", "document-analysis"),
        ("rekognition", "detect-labels"),
        ("openai", "chat-completion"),
    ]
)


def _make_registry():
    """Create a fresh CapabilityRegistry inside a moto mock context (for hypothesis tests)."""
    _create_config_table()
    from config.infra.capability_registry import CapabilityRegistry

    return CapabilityRegistry(table_name=TABLE_NAME)


class TestProperty10CapabilityOverridePrecedence:
    """Capability Override Precedence.

    For any capability with both a system-level availability record and a
    tenant-level override, the resolved availability SHALL match the tenant
    override value, not the system default.

    """

    @settings(max_examples=50, deadline=None)
    @given(
        service_cap=_KNOWN_PAIRS,
        region=st.sampled_from(["us-east-1", "us-west-2", "eu-west-1"]),
        tenant_id=_TENANT_IDS,
        override_available=st.booleans(),
    )
    def test_tenant_override_always_wins(self, service_cap, region, tenant_id, override_available):
        """

        For any seeded capability and any tenant override, get_capability
        must return the override value, not the system default.
        """
        with mock_aws():
            registry = _make_registry()
            service, capability = service_cap
            registry.seed_system_capabilities()

            # Verify system capability exists for this combination
            system_cap = registry.get_capability("SYSTEM", service, capability, region)
            if system_cap is None:
                return

            # Set tenant override
            registry.set_tenant_override(
                tenant_id=tenant_id,
                service=service,
                capability=capability,
                region=region,
                override={"available": override_available, "category": system_cap.category},
            )

            # Resolve for the tenant — must match override
            resolved = registry.get_capability(tenant_id, service, capability, region)
            assert resolved is not None, "Override should always produce a result"
            assert resolved.available == override_available, (
                f"Expected available={override_available} from override, got {resolved.available}"
            )
            assert resolved.source == "tenant_override", (
                f"Expected source='tenant_override', got '{resolved.source}'"
            )

    @settings(max_examples=30, deadline=None)
    @given(
        service_cap=_KNOWN_PAIRS,
        region=st.sampled_from(["us-east-1", "us-west-2", "eu-west-1"]),
        tenant_a=st.just("tenant-iso-a"),
        tenant_b=st.just("tenant-iso-b"),
        override_available=st.booleans(),
    )
    def test_override_isolation_across_tenants(
        self, service_cap, region, tenant_a, tenant_b, override_available
    ):
        """

        A tenant override must not affect other tenants' resolved capabilities.
        """
        with mock_aws():
            registry = _make_registry()
            service, capability = service_cap
            registry.seed_system_capabilities()

            system_cap = registry.get_capability("SYSTEM", service, capability, region)
            if system_cap is None:
                return

            # Record the system default values before any override
            system_available = system_cap.available
            system_source = system_cap.source  # "system" or "static" depending on service

            # Override for tenant_a only
            registry.set_tenant_override(
                tenant_id=tenant_a,
                service=service,
                capability=capability,
                region=region,
                override={"available": override_available, "category": system_cap.category},
            )

            # tenant_b should still see system default
            resolved_b = registry.get_capability(tenant_b, service, capability, region)
            assert resolved_b is not None
            assert resolved_b.source == system_source, (
                f"tenant_b should see system default source='{system_source}', "
                f"got source='{resolved_b.source}'"
            )
            assert resolved_b.available == system_available
