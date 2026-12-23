"""Tests for Tenants service response model remediation.

Validates that:
- ``Tenant.model_validate`` and ``TenantMember.model_validate`` hydrate from
  snake_case DynamoDB items while ignoring structural keys (PK/SK/GSI*)
- TenantResponse.from_domain and TenantMemberResponse.from_domain produce camelCase output
- Response models ignore DynamoDB keys
- Repository methods return domain models
- Domain model uses defaults for missing fields

"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# ---------------------------------------------------------------------------
# Path setup — allow imports from backend/src/tenants
# ---------------------------------------------------------------------------
_tenants_src = str(Path(__file__).resolve().parent.parent.parent / "src" / "tenants")
# Remove any conflicting service paths that may have been added by other tests
# (e.g., indexes/domain/models.py would shadow tenants/domain/models.py)
sys.path = [
    p
    for p in sys.path
    if not (p.endswith("/src/indexes") or p.endswith("/src/config") or p.endswith("/src/assets"))
]
if _tenants_src not in sys.path:
    sys.path.insert(0, _tenants_src)

# Clear cached modules that may point to wrong service's domain/api
for _mod_name in list(sys.modules):
    if _mod_name.startswith(("domain.", "domain", "api.models", "api.")):
        del sys.modules[_mod_name]

from api.models import (  # noqa: E402
    TenantMemberResponse,
    TenantResponse,
    TenantSummary,
)
from domain.models import (  # noqa: E402
    MemberRole,
    Tenant,
    TenantBranding,
    TenantLimits,
    TenantMember,
    TenantSettings,
    TenantStatus,
)

from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS, strip_dynamo_keys  # noqa: E402

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


def _raw_tenant_dynamo_item(**overrides) -> dict:
    """Build a realistic raw DynamoDB tenant item with internal keys."""
    base = {
        "PK": "TENANT#t-test",
        "SK": "CONFIG",
        "entity_type": "TENANT",
        "tenant_id": "t-test",
        "name": "Test Tenant",
        "status": "active",
        "is_default": False,
        "limits": {
            "max_users": 50,
            "max_storage_gb": 200,
            "max_assets": 5000,
            "max_collections": 500,
        },
        "settings": {
            "api_keys_enabled": True,
        },
        "branding": {
            "logo_url": "https://example.com/logo.png",
            "primary_color": "#FF5733",
            "app_name": "TestApp",
        },
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-06-01T00:00:00Z",
        "created_by": "user-1",
    }
    base.update(overrides)
    return base


def _raw_member_dynamo_item(**overrides) -> dict:
    """Build a realistic raw DynamoDB member item with internal keys."""
    base = {
        "PK": "USER#user-abc",
        "SK": "MEMBERSHIP#TENANT#t-test",
        "GSI1PK": "TENANT#t-test",
        "GSI1SK": "MEMBER#user-abc",
        "entity_type": "TENANT_MEMBERSHIP",
        "user_id": "user-abc",
        "tenant_id": "t-test",
        "role": "editor",
        "joined_at": "2024-03-15T10:00:00Z",
        "invited_by": "user-1",
    }
    base.update(overrides)
    return base


def _make_tenant(**overrides) -> Tenant:
    """Create a Tenant domain model with sensible defaults."""
    defaults = {
        "tenant_id": "t-test",
        "name": "Test Tenant",
        "status": TenantStatus.ACTIVE,
        "is_default": False,
        "limits": TenantLimits(
            max_users=50, max_storage_gb=200, max_assets=5000, max_collections=500
        ),
        "settings": TenantSettings(api_keys_enabled=False),
        "branding": TenantBranding(
            logo_url="https://example.com/logo.png", primary_color="#FF5733", app_name="TestApp"
        ),
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-06-01T00:00:00Z",
        "created_by": "user-1",
    }
    defaults.update(overrides)
    return Tenant(**defaults)


def _make_member(**overrides) -> TenantMember:
    """Create a TenantMember domain model with sensible defaults."""
    defaults = {
        "user_id": "user-abc",
        "tenant_id": "t-test",
        "role": MemberRole.EDITOR,
        "joined_at": "2024-03-15T10:00:00Z",
        "invited_by": "user-1",
    }
    defaults.update(overrides)
    return TenantMember(**defaults)


# ---------------------------------------------------------------------------
# Unit Tests — Tenant.model_validate (hydration from DynamoDB item)
# ---------------------------------------------------------------------------


class TestTenantFromDynamoItem:
    """Test ``Tenant.model_validate`` hydration of snake_case DynamoDB items.

    Hydration is a direct ``model_validate`` call. ``InternalModel.extra="ignore"``
    drops structural keys (PK, SK, GSI*PK, GSI*SK, entityType) automatically.
    """

    def test_extracts_business_fields(self):
        """model_validate picks declared business fields."""
        cleaned = strip_dynamo_keys(_raw_tenant_dynamo_item())
        model = Tenant.model_validate(cleaned)

        assert model.tenant_id == "t-test"
        assert model.name == "Test Tenant"
        assert model.status == "active"
        assert model.is_default is False
        assert model.limits.max_users == 50
        assert model.limits.max_storage_gb == 200
        assert model.settings.api_keys_enabled is True
        assert model.branding.logo_url == "https://example.com/logo.png"
        assert model.branding.primary_color == "#FF5733"
        assert model.created_at == "2024-01-01T00:00:00Z"
        assert model.created_by == "user-1"

    def test_ignores_dynamo_internal_keys(self):
        """model_validate does not surface any DynamoDB internal key as an attribute."""
        raw = _raw_tenant_dynamo_item()
        model = Tenant.model_validate(raw)

        assert not hasattr(model, "PK")
        assert not hasattr(model, "SK")
        assert not hasattr(model, "entityType")

    def test_defaults_for_missing_fields(self):
        """Missing optional fields use defaults."""
        model = Tenant.model_validate({"tenant_id": "x", "name": "Minimal"})

        assert model.status == TenantStatus.ACTIVE
        assert model.is_default is False
        assert model.limits.max_users == 100
        assert model.settings.api_keys_enabled is True
        assert model.branding.logo_url is None
        assert model.created_at is None
        assert model.created_by is None


# ---------------------------------------------------------------------------
# Unit Tests — TenantMember.model_validate
# ---------------------------------------------------------------------------


class TestTenantMemberFromDynamoItem:
    """Test ``TenantMember.model_validate`` hydration of snake_case items."""

    def test_extracts_business_fields(self):
        """model_validate picks declared business fields."""
        cleaned = strip_dynamo_keys(_raw_member_dynamo_item())
        model = TenantMember.model_validate(cleaned)

        assert model.user_id == "user-abc"
        assert model.tenant_id == "t-test"
        assert model.role == "editor"
        assert model.joined_at == "2024-03-15T10:00:00Z"
        assert model.invited_by == "user-1"

    def test_ignores_dynamo_internal_keys(self):
        """model_validate does not surface any DynamoDB internal key as an attribute."""
        raw = _raw_member_dynamo_item()
        model = TenantMember.model_validate(raw)

        assert not hasattr(model, "PK")
        assert not hasattr(model, "SK")
        assert not hasattr(model, "GSI1PK")
        assert not hasattr(model, "GSI1SK")
        assert not hasattr(model, "entityType")

    def test_defaults_for_missing_fields(self):
        """Missing optional fields use defaults."""
        model = TenantMember.model_validate({"user_id": "u-1", "tenant_id": "t-1"})

        assert model.role == MemberRole.VIEWER
        assert model.joined_at is None
        assert model.invited_by is None


# ---------------------------------------------------------------------------
# Unit Tests — TenantResponse
# ---------------------------------------------------------------------------


class TestTenantResponse:
    """Test TenantResponse.from_domain and serialization."""

    def test_from_domain_produces_camel_case(self):
        """from_domain + model_dump produces camelCase keys."""
        tenant = _make_tenant()
        response = TenantResponse.from_domain(tenant)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert "tenantId" in dumped
        assert "isDefault" in dumped
        assert "createdAt" in dumped
        assert "updatedAt" in dumped
        assert "settings" in dumped
        # snake_case keys should NOT appear
        assert "tenant_id" not in dumped
        assert "is_default" not in dumped
        assert "created_at" not in dumped

    def test_ignores_extra_fields(self):
        """BaseResponse extra=ignore drops PK/SK if somehow present."""
        data = {
            "tenant_id": "t-1",
            "name": "Test",
            "status": "active",
            "PK": "should-be-dropped",
            "SK": "should-be-dropped",
            "entityType": "should-be-dropped",
        }
        response = TenantResponse(**data)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert "PK" not in dumped
        assert "SK" not in dumped
        assert "entityType" not in dumped

    def test_contains_all_business_fields(self):
        """Full response contains all expected business fields."""
        tenant = _make_tenant()
        response = TenantResponse.from_domain(tenant)
        dumped = response.model_dump(mode="json", by_alias=True)

        expected_keys = {
            "tenantId",
            "name",
            "isDefault",
            "status",
            "limits",
            "settings",
            "branding",
            "createdAt",
            "updatedAt",
            "createdBy",
        }
        assert expected_keys.issubset(set(dumped.keys()))


# ---------------------------------------------------------------------------
# Unit Tests — TenantSummary
# ---------------------------------------------------------------------------


class TestTenantSummary:
    """Test TenantSummary has fewer fields than full response."""

    def test_summary_has_fewer_fields(self):
        """Summary response has fewer fields than full response."""
        tenant = _make_tenant()
        full = TenantResponse.from_domain(tenant).model_dump(mode="json", by_alias=True)
        summary = TenantSummary.from_domain(tenant).model_dump(mode="json", by_alias=True)

        assert len(summary) < len(full)

    def test_summary_contains_core_fields(self):
        """Summary contains tenantId, name, status, isDefault, createdAt."""
        tenant = _make_tenant()
        summary = TenantSummary.from_domain(tenant).model_dump(mode="json", by_alias=True)

        assert summary["tenantId"] == "t-test"
        assert summary["name"] == "Test Tenant"
        assert summary["status"] == "active"
        assert summary["isDefault"] is False

    def test_summary_excludes_detail_fields(self):
        """Summary does not include limits, settings, branding."""
        tenant = _make_tenant()
        summary = TenantSummary.from_domain(tenant).model_dump(mode="json", by_alias=True)

        assert "limits" not in summary
        assert "settings" not in summary
        assert "branding" not in summary


# ---------------------------------------------------------------------------
# Unit Tests — TenantMemberResponse
# ---------------------------------------------------------------------------


class TestTenantMemberResponse:
    """Test TenantMemberResponse.from_domain and serialization."""

    def test_from_domain_produces_camel_case(self):
        """from_domain + model_dump produces camelCase keys."""
        member = _make_member()
        response = TenantMemberResponse.from_domain(member)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert "userId" in dumped
        assert "tenantId" in dumped
        assert "joinedAt" in dumped
        assert "invitedBy" in dumped
        # snake_case keys should NOT appear
        assert "user_id" not in dumped
        assert "tenant_id" not in dumped
        assert "joined_at" not in dumped

    def test_ignores_extra_fields(self):
        """BaseResponse extra=ignore drops PK/SK if somehow present."""
        data = {
            "user_id": "u-1",
            "tenant_id": "t-1",
            "role": "viewer",
            "PK": "should-be-dropped",
            "SK": "should-be-dropped",
            "GSI1PK": "should-be-dropped",
            "entityType": "should-be-dropped",
        }
        response = TenantMemberResponse(**data)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert "PK" not in dumped
        assert "SK" not in dumped
        assert "GSI1PK" not in dumped
        assert "entityType" not in dumped


# ---------------------------------------------------------------------------
# Property-Based Tests
# ---------------------------------------------------------------------------


# Strategy: generate arbitrary extra keys that are NOT domain model fields
#: Field names the "extra entries" strategy must NOT generate, DERIVED from the models.
#:
#: These were two handwritten sets, and they drifted: `Tenant` grew a `settings` field that the
#: copy never learned about, so the strategy could generate `{"settings": ""}` — a plain string
#: where the model requires a mapping — and the test failed with a Pydantic ValidationError that
#: looked like a model bug rather than a strategy bug. Hypothesis found it on example ~N, so it
#: surfaced as an intermittent failure in whichever run happened to reach it.
#:
#: Derived from `model_fields`, both because a mirror of a model's field names has no reason to
#: be maintained by hand and because the aliases matter too: a wire key that hydrates a
#: model field would collide just as badly if the strategy generated it.
def _model_keys(*models: type) -> set[str]:
    keys: set[str] = set()
    for model in models:
        for name, field in model.model_fields.items():
            keys.add(name)
            if field.alias:
                keys.add(field.alias)
            if field.validation_alias and isinstance(field.validation_alias, str):
                keys.add(field.validation_alias)
    return keys


_tenant_field_names = _model_keys(Tenant)
_member_field_names = _model_keys(TenantMember)

_extra_key_st = st.text(
    min_size=1,
    max_size=30,
    alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd"), whitelist_characters="_"),
).filter(
    lambda k: (
        k not in _tenant_field_names
        and k not in _member_field_names
        and k not in _DYNAMO_INTERNAL_KEYS
        and k[0].isalpha()
    )
)

_value_st = st.one_of(st.text(max_size=20), st.integers(-100, 100), st.booleans())


class TestTenantDefaultsProperty:
    """Domain model uses defaults for missing fields."""

    @settings(max_examples=100)
    @given(
        extra_entries=st.dictionaries(_extra_key_st, _value_st, min_size=0, max_size=10),
    )
    def test_property_8_tenant_defaults_for_missing_fields(self, extra_entries):
        """Domain model uses defaults for missing fields.

        For any dict that is missing optional fields expected by the Tenant
        domain model, ``Tenant.model_validate()`` produces a valid model
        instance where missing fields have their declared default values.

        """
        # Build an item with only required fields + arbitrary extra keys
        item = {
            "tenant_id": "t-prop",
            "name": "Property Test",
            **extra_entries,
        }

        model = Tenant.model_validate(item)

        # Required fields are set
        assert model.tenant_id == "t-prop"
        assert model.name == "Property Test"

        # Optional fields use defaults
        assert model.is_default is False
        assert isinstance(model.limits, TenantLimits)
        assert model.limits.max_users == 100
        assert isinstance(model.settings, TenantSettings)
        assert model.settings.api_keys_enabled is True
        assert isinstance(model.branding, TenantBranding)
        assert model.branding.logo_url is None
        assert model.created_at is None
        assert model.updated_at is None
        assert model.created_by is None

        # No extra key leaked onto the model
        model_attrs = set(model.model_dump().keys())
        for extra_key in extra_entries:
            assert extra_key not in model_attrs

    @settings(max_examples=100)
    @given(
        extra_entries=st.dictionaries(_extra_key_st, _value_st, min_size=0, max_size=10),
    )
    def test_property_8_member_defaults_for_missing_fields(self, extra_entries):
        """TenantMember uses defaults for missing fields."""
        item = {
            "user_id": "u-prop",
            "tenant_id": "t-prop",
            **extra_entries,
        }

        model = TenantMember.model_validate(item)

        assert model.user_id == "u-prop"
        assert model.tenant_id == "t-prop"
        assert model.role == MemberRole.VIEWER
        assert model.joined_at is None
        assert model.invited_by is None

        model_attrs = set(model.model_dump().keys())
        for extra_key in extra_entries:
            assert extra_key not in model_attrs


# ---------------------------------------------------------------------------
# Unit Tests — Onboarding feature flag (org-level disable toggle)
# ---------------------------------------------------------------------------


_REMOVED_SNAKE = ("semantic_search", "workflow_canvas", "onboarding_enabled")
_REMOVED_CAMEL = ("semanticSearch", "workflowCanvas", "onboardingEnabled")


class TestRemovedTenantFlags:
    """``semantic_search``, ``workflow_canvas`` and ``onboarding_enabled`` are gone.

    Nothing read them to gate anything. Semantic search and the workflow canvas are
    not switchable per tenant, and onboarding has its own record in the config
    service. A stored row may still hold the old keys: they are ignored, never
    migrated.
    """

    def test_domain_model_has_no_removed_field(self):
        for name in _REMOVED_SNAKE:
            assert name not in TenantSettings.model_fields

    def test_response_has_no_removed_key(self):
        dumped = TenantResponse.from_domain(_make_tenant()).model_dump(mode="json", by_alias=True)
        for name in _REMOVED_CAMEL:
            assert name not in dumped["settings"]

    def test_update_request_refuses_a_removed_key(self):
        import pytest
        from api.models import UpdateTenantSettingsRequest
        from pydantic import ValidationError

        for name in _REMOVED_CAMEL:
            with pytest.raises(ValidationError):
                UpdateTenantSettingsRequest.model_validate({name: False})

    def test_stored_removed_keys_are_ignored(self):
        cleaned = strip_dynamo_keys(
            _raw_tenant_dynamo_item(
                settings={
                    "semantic_search": False,
                    "workflow_canvas": False,
                    "onboarding_enabled": False,
                    "api_keys_enabled": False,
                }
            )
        )
        model = Tenant.model_validate(cleaned)
        assert model.settings.api_keys_enabled is False
        for name in _REMOVED_SNAKE:
            assert not hasattr(model.settings, name)


# ---------------------------------------------------------------------------
# Unit Tests — collections.tenant_wide_grants_enabled (tenant setting)
# ---------------------------------------------------------------------------


class TestCollectionsTenantWideGrantsSetting:
    """``collections.tenant_wide_grants_enabled`` is a tenant feature flag, default on.

    Auth's authorizer, the WebSocket subscribe check and Collections read it straight from
    the ``settings`` map (``shared_utilities.tenant_settings``), so the stored key is a
    contract between this service and them.
    """

    def test_domain_default_is_on(self):
        assert TenantSettings().collections_tenant_wide_grants_enabled is True

    def test_response_carries_it_in_camel_case(self):
        tenant = _make_tenant(settings=TenantSettings(collections_tenant_wide_grants_enabled=False))
        dumped = TenantResponse.from_domain(tenant).model_dump(mode="json", by_alias=True)
        assert dumped["settings"]["collectionsTenantWideGrantsEnabled"] is False

    def test_update_request_accepts_it_and_a_partial_update_names_only_it(self):
        from api.models import UpdateTenantSettingsRequest

        req = UpdateTenantSettingsRequest.model_validate(
            {"collectionsTenantWideGrantsEnabled": False}
        )
        assert req.model_dump(exclude_unset=True, by_alias=True) == {
            "collectionsTenantWideGrantsEnabled": False
        }

    def test_the_update_is_stored_under_the_key_the_readers_use(self):
        from infra.repository import _camel_to_snake_keys

        assert _camel_to_snake_keys({"collectionsTenantWideGrantsEnabled": False}) == {
            "collections_tenant_wide_grants_enabled": False
        }

    def test_a_tenant_with_no_stored_value_hydrates_on(self):
        cleaned = strip_dynamo_keys(_raw_tenant_dynamo_item(settings={"api_keys_enabled": True}))
        assert Tenant.model_validate(cleaned).settings.collections_tenant_wide_grants_enabled

    def test_a_stored_off_hydrates_off(self):
        cleaned = strip_dynamo_keys(
            _raw_tenant_dynamo_item(settings={"collections_tenant_wide_grants_enabled": False})
        )
        assert not Tenant.model_validate(cleaned).settings.collections_tenant_wide_grants_enabled


# ---------------------------------------------------------------------------
# Unit Tests — the old names are gone (feature_flags / featureFlags / apiKeys)
# ---------------------------------------------------------------------------


class TestOldNamesAreGone:
    """No reader accepts the old names. A row holding only ``feature_flags`` reads as defaults."""

    def test_a_row_holding_only_the_old_map_reads_as_defaults(self):
        item = _raw_tenant_dynamo_item(
            feature_flags={"api_keys": False, "collections_tenant_wide_grants_enabled": False}
        )
        del item["settings"]
        model = Tenant.model_validate(strip_dynamo_keys(item))
        assert model.settings == TenantSettings()
        assert model.settings.api_keys_enabled is True
        assert model.settings.collections_tenant_wide_grants_enabled is True

    def test_the_response_names_settings_and_not_feature_flags(self):
        dumped = TenantResponse.from_domain(_make_tenant()).model_dump(mode="json", by_alias=True)
        assert "featureFlags" not in dumped
        assert dumped["settings"]["apiKeysEnabled"] is False
        assert "apiKeys" not in dumped["settings"]

    def test_the_update_request_refuses_the_old_member_name(self):
        import pytest
        from api.models import UpdateTenantSettingsRequest
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            UpdateTenantSettingsRequest.model_validate({"apiKeys": False})
        assert UpdateTenantSettingsRequest.model_validate({"apiKeysEnabled": False}).model_dump(
            exclude_unset=True, by_alias=True
        ) == {"apiKeysEnabled": False}

    def test_the_create_request_refuses_feature_flags(self):
        import pytest
        from api.models import CreateTenantRequest
        from pydantic import ValidationError

        base = {"name": "Acme", "firstAdmin": {"email": "a@example.com"}}
        with pytest.raises(ValidationError):
            CreateTenantRequest.model_validate({**base, "featureFlags": {"apiKeys": False}})
        created = CreateTenantRequest.model_validate(
            {**base, "settings": {"apiKeysEnabled": False}}
        )
        assert created.settings.apiKeysEnabled is False
