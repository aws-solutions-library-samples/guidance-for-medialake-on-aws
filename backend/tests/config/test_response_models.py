"""Tests for Config service response model remediation.

Validates that:
- SatelliteRecord, CrossAccountRegistration, SystemSettings, and
  CollectionType hydrate correctly from snake_case DynamoDB items via
  ``model_validate()`` (Simple_Domain pattern — no bespoke
  ``from_dynamo_item()`` classmethod).
- Response models exclude PK/SK and produce camelCase.
- The SatelliteRepository ``create_*`` flow returns a snake_case dict
  that ``SatelliteResponse.from_domain()`` accepts.

"""

from __future__ import annotations

import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Path setup — allow imports from backend/src/config
# ---------------------------------------------------------------------------
_config_src = str(Path(__file__).resolve().parent.parent.parent / "src" / "config")
# Remove any conflicting service paths
sys.path = [
    p
    for p in sys.path
    if not (p.endswith("/src/indexes") or p.endswith("/src/tenants") or p.endswith("/src/assets"))
]
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

# Clear cached modules that may point to wrong service's domain/api
for _mod_name in list(sys.modules):
    if _mod_name.startswith(("domain.", "domain", "api.models", "api.")):
        del sys.modules[_mod_name]

from api.models import (  # noqa: E402
    CollectionTypeResponse,
    RegistrationResponse,
    SatelliteResponse,
    SystemSettingsResponse,
)
from domain.models import (  # noqa: E402
    BucketConfig,
    CollectionType,
    FeatureFlags,
    SystemSettings,
)
from domain.satellite_models import (  # noqa: E402
    CrossAccountRegistration,
    SatelliteRecord,
    SatelliteStatus,
    SatelliteType,
)

from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS, strip_dynamo_keys  # noqa: E402

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

_CONFIG_EXTRA_KEYS = frozenset({"entity_type", "tenantId", "entityType"})


def _raw_satellite_dynamo_item(**overrides) -> dict:
    """Build a realistic raw DynamoDB satellite item with internal keys.

    Post-refactor storage uses snake_case business keys; structural keys stay
    UPPERCASE. Tests pass these through ``strip_dynamo_keys()`` + the domain
    model's ``model_validate()`` just like the repository does at read time.
    """
    base = {
        "PK": "TENANT#t-test",
        "SK": "SATELLITE#region#us-east-1#account#123456789012",
        "entity_type": "SATELLITE",
        "satellite_id": "sat-abc123",
        "tenant_id": "t-test",
        "region": "us-east-1",
        "account_id": "123456789012",
        "display_name": "US East",
        "description": "Primary US region",
        "type": "same-account",
        "status": "active",
        "managed_by": "app",
        "layer_sync_status": "current",
        "artifact_sync_status": "current",
        "active_connectors": 3,
        "active_pipelines": 1,
        "created_by": "user-1",
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-06-01T00:00:00Z",
    }
    base.update(overrides)
    return base


def _raw_registration_dynamo_item(**overrides) -> dict:
    """Build a realistic raw DynamoDB registration item with internal keys."""
    base = {
        "PK": "TENANT#t-test",
        "SK": "REGISTRATION#reg-abc123",
        "entity_type": "CROSS_ACCOUNT_REGISTRATION",
        "registration_id": "reg-abc123",
        "tenant_id": "t-test",
        "target_account_id": "111122223333",
        "regions": ["us-east-1", "eu-west-1"],
        "enabled_services": ["connectors", "pipelines"],
        "external_id": "ml-ext-t-test-abc123",
        "template_version": "1.0.0",
        "template_generated_at": "2024-01-15T00:00:00Z",
        "status": "pending",
    }
    base.update(overrides)
    return base


def _raw_settings_dynamo_item(**overrides) -> dict:
    """Build a realistic raw DynamoDB system settings item with internal keys."""
    base = {
        "PK": "TENANT#default#SYSTEM_SETTINGS",
        "SK": "SETTINGS",
        "entity_type": "SYSTEM_SETTINGS",
        "tenant_id": "default",
        "buckets": {
            "media_assets": "mlake-media",
            "thumbnails": "mlake-thumbs",
            "processing": "mlake-proc",
        },
        "feature_flags": {
            "semantic_search": True,
            "workflow_canvas": True,
            "api_keys": True,
        },
        "default_tenant_id": "default",
    }
    base.update(overrides)
    return base


def _raw_collection_type_dynamo_item(**overrides) -> dict:
    """Build a realistic raw DynamoDB collection type item with internal keys."""
    base = {
        "PK": "TENANT#default#SYSTEM",
        "SK": "COLLTYPE#ct-system-general",
        "entity_type": "COLLECTION_TYPE",
        "tenant_id": "default",
        "id": "ct-system-general",
        "name": "General",
        "description": "General purpose collection",
        "color": "#6B7280",
        "icon": "Folder",
        "is_system": True,
        "is_active": True,
        "allowed_item_types": ["image", "video", "audio", "document", "other"],
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-01-01T00:00:00Z",
    }
    base.update(overrides)
    return base


def _make_satellite(**overrides) -> SatelliteRecord:
    """Create a SatelliteRecord domain model with sensible defaults."""
    defaults = {
        "satellite_id": "sat-abc123",
        "tenant_id": "t-test",
        "region": "us-east-1",
        "account_id": "123456789012",
        "display_name": "US East",
        "description": "Primary US region",
        "type": SatelliteType.SAME_ACCOUNT,
        "status": SatelliteStatus.ACTIVE,
        "created_by": "user-1",
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-06-01T00:00:00Z",
    }
    defaults.update(overrides)
    return SatelliteRecord(**defaults)


def _make_registration(**overrides) -> CrossAccountRegistration:
    """Create a CrossAccountRegistration domain model with sensible defaults."""
    defaults = {
        "registration_id": "reg-abc123",
        "tenant_id": "t-test",
        "target_account_id": "111122223333",
        "regions": ["us-east-1", "eu-west-1"],
        "external_id": "ml-ext-t-test-abc123",
        "status": "pending",
    }
    defaults.update(overrides)
    return CrossAccountRegistration(**defaults)


def _make_settings(**overrides) -> SystemSettings:
    """Create a SystemSettings domain model with sensible defaults."""
    defaults = {
        "buckets": BucketConfig(
            media_assets="mlake-media",
            thumbnails="mlake-thumbs",
            processing="mlake-proc",
        ),
        "feature_flags": FeatureFlags(
            semantic_search=True,
            api_keys=False,
        ),
        "default_tenant_id": "default",
    }
    defaults.update(overrides)
    return SystemSettings(**defaults)


def _make_collection_type(**overrides) -> CollectionType:
    """Create a CollectionType domain model with sensible defaults."""
    defaults = {
        "id": "ct-system-general",
        "name": "General",
        "description": "General purpose collection",
        "color": "#6B7280",
        "icon": "Folder",
        "is_system": True,
        "is_active": True,
        "tenant_id": "default",
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-01-01T00:00:00Z",
    }
    defaults.update(overrides)
    return CollectionType(**defaults)


# ---------------------------------------------------------------------------
# Unit Tests — SatelliteRecord hydration (model_validate replaces from_dynamo_item)
# ---------------------------------------------------------------------------


class TestSatelliteRecordModelValidate:
    """Test SatelliteRecord hydration from snake_case DynamoDB items."""

    def test_extracts_business_fields(self):
        """model_validate picks only declared business fields from snake_case items."""
        cleaned = strip_dynamo_keys(_raw_satellite_dynamo_item(), extra_keys=_CONFIG_EXTRA_KEYS)
        model = SatelliteRecord.model_validate(cleaned)

        assert model.satellite_id == "sat-abc123"
        assert model.tenant_id == "t-test"
        assert model.region == "us-east-1"
        assert model.account_id == "123456789012"
        assert model.display_name == "US East"
        assert model.description == "Primary US region"
        assert str(model.type) == "same-account"
        assert str(model.status) == "active"
        assert model.active_connectors == 3
        assert model.active_pipelines == 1
        assert model.created_by == "user-1"

    def test_ignores_dynamo_internal_keys(self):
        """model_validate does not set any DynamoDB internal key as an attribute.

        ``InternalModel.extra="ignore"`` drops unknown keys silently — we rely
        on that for round-tripping raw items that still contain ``PK``, ``SK``,
        and ``entity_type``.
        """
        raw = _raw_satellite_dynamo_item()
        model = SatelliteRecord.model_validate(raw)

        # PK/SK/entity_type should not appear as model attributes
        dumped = model.model_dump()
        assert "PK" not in dumped
        assert "SK" not in dumped
        assert "entity_type" not in dumped
        assert "entityType" not in dumped

    def test_defaults_for_missing_fields(self):
        """Missing optional fields use defaults."""
        model = SatelliteRecord.model_validate(
            {
                "satellite_id": "sat-x",
                "tenant_id": "t-1",
                "region": "us-east-1",
                "account_id": "123456789012",
                "type": "same-account",
            }
        )

        assert model.status == SatelliteStatus.PENDING
        assert model.display_name == ""
        assert model.managed_by == "app"
        assert model.provisioning_role_arn is None
        assert model.active_connectors == 0


# ---------------------------------------------------------------------------
# Unit Tests — CrossAccountRegistration hydration
# ---------------------------------------------------------------------------


class TestCrossAccountRegistrationModelValidate:
    """Test CrossAccountRegistration hydration from snake_case DynamoDB items."""

    def test_extracts_business_fields(self):
        cleaned = strip_dynamo_keys(_raw_registration_dynamo_item(), extra_keys=_CONFIG_EXTRA_KEYS)
        model = CrossAccountRegistration.model_validate(cleaned)

        assert model.registration_id == "reg-abc123"
        assert model.tenant_id == "t-test"
        assert model.target_account_id == "111122223333"
        assert model.regions == ["us-east-1", "eu-west-1"]
        assert model.external_id == "ml-ext-t-test-abc123"
        assert model.status == "pending"

    def test_ignores_dynamo_internal_keys(self):
        raw = _raw_registration_dynamo_item()
        model = CrossAccountRegistration.model_validate(raw)

        dumped = model.model_dump()
        assert "PK" not in dumped
        assert "SK" not in dumped
        assert "entity_type" not in dumped


# ---------------------------------------------------------------------------
# Unit Tests — SystemSettings hydration
# ---------------------------------------------------------------------------


class TestSystemSettingsModelValidate:
    """Test SystemSettings hydration from snake_case DynamoDB items."""

    def test_extracts_business_fields(self):
        cleaned = strip_dynamo_keys(_raw_settings_dynamo_item(), extra_keys=_CONFIG_EXTRA_KEYS)
        model = SystemSettings.model_validate(cleaned)

        assert model.buckets.media_assets == "mlake-media"
        assert model.buckets.thumbnails == "mlake-thumbs"
        assert model.feature_flags.api_keys is True
        assert model.feature_flags.semantic_search is True
        assert model.default_tenant_id == "default"

    def test_defaults_for_missing_fields(self):
        model = SystemSettings.model_validate({})

        assert model.buckets.media_assets == ""
        assert model.feature_flags.semantic_search is True
        assert model.default_tenant_id == "default"


# ---------------------------------------------------------------------------
# Unit Tests — CollectionType hydration
# ---------------------------------------------------------------------------


class TestCollectionTypeModelValidate:
    """Test CollectionType hydration from snake_case DynamoDB items."""

    def test_extracts_business_fields(self):
        cleaned = strip_dynamo_keys(
            _raw_collection_type_dynamo_item(), extra_keys=_CONFIG_EXTRA_KEYS
        )
        model = CollectionType.model_validate(cleaned)

        assert model.id == "ct-system-general"
        assert model.name == "General"
        assert model.is_system is True
        assert model.color == "#6B7280"
        assert "image" in model.allowed_item_types

    def test_ignores_dynamo_internal_keys(self):
        raw = _raw_collection_type_dynamo_item()
        model = CollectionType.model_validate(raw)

        model_attrs = set(vars(model).keys())
        assert "PK" not in model_attrs
        assert "SK" not in model_attrs
        assert "entity_type" not in model_attrs


# ---------------------------------------------------------------------------
# Unit Tests — SatelliteResponse
# ---------------------------------------------------------------------------


class TestSatelliteResponse:
    """Test SatelliteResponse.from_domain and serialization."""

    def test_from_domain_produces_camel_case(self):
        """from_domain + model_dump produces camelCase keys."""
        satellite = _make_satellite()
        response = SatelliteResponse.from_domain(satellite)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert "satelliteId" in dumped
        assert "tenantId" in dumped
        assert "accountId" in dumped
        assert "displayName" in dumped
        assert "createdAt" in dumped
        assert "layerSyncStatus" in dumped
        # snake_case keys should NOT appear
        assert "satellite_id" not in dumped
        assert "tenant_id" not in dumped
        assert "account_id" not in dumped

    def test_from_dict_produces_camel_case(self):
        """from_domain also accepts a snake_case repo dict and produces camelCase."""
        sat_dict = _raw_satellite_dynamo_item()
        sat_dict = strip_dynamo_keys(sat_dict, extra_keys=_CONFIG_EXTRA_KEYS)
        response = SatelliteResponse.from_domain(sat_dict)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert dumped["satelliteId"] == "sat-abc123"
        assert dumped["tenantId"] == "t-test"
        assert dumped["activeConnectors"] == 3

    def test_ignores_extra_fields(self):
        """BaseResponse extra=ignore drops PK/SK if somehow present."""
        data = {
            "satellite_id": "sat-1",
            "tenant_id": "t-1",
            "region": "us-east-1",
            "account_id": "123456789012",
            "type": "same-account",
            "PK": "should-be-dropped",
            "SK": "should-be-dropped",
            "entityType": "should-be-dropped",
        }
        response = SatelliteResponse(**data)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert "PK" not in dumped
        assert "SK" not in dumped
        assert "entityType" not in dumped


# ---------------------------------------------------------------------------
# Unit Tests — RegistrationResponse
# ---------------------------------------------------------------------------


class TestRegistrationResponse:
    """Test RegistrationResponse.from_domain and serialization."""

    def test_from_domain_produces_camel_case(self):
        registration = _make_registration()
        response = RegistrationResponse.from_domain(registration)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert "registrationId" in dumped
        assert "tenantId" in dumped
        assert "targetAccountId" in dumped
        assert "externalId" in dumped
        assert "registration_id" not in dumped
        assert "tenant_id" not in dumped

    def test_from_dict_produces_camel_case(self):
        reg_dict = strip_dynamo_keys(_raw_registration_dynamo_item(), extra_keys=_CONFIG_EXTRA_KEYS)
        response = RegistrationResponse.from_domain(reg_dict)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert dumped["registrationId"] == "reg-abc123"
        assert dumped["targetAccountId"] == "111122223333"


# ---------------------------------------------------------------------------
# Unit Tests — SystemSettingsResponse
# ---------------------------------------------------------------------------


class TestSystemSettingsResponse:
    def test_from_domain_produces_camel_case(self):
        settings = _make_settings()
        response = SystemSettingsResponse.from_domain(settings)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert "buckets" in dumped
        assert "featureFlags" in dumped
        assert "defaultTenantId" in dumped
        assert dumped["buckets"]["mediaAssets"] == "mlake-media"
        assert dumped["featureFlags"]["apiKeys"] is False


# ---------------------------------------------------------------------------
# Unit Tests — CollectionTypeResponse
# ---------------------------------------------------------------------------


class TestCollectionTypeResponse:
    def test_from_domain_produces_camel_case(self):
        ct = _make_collection_type()
        response = CollectionTypeResponse.from_domain(ct)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert "id" in dumped
        assert "name" in dumped
        assert "isSystem" in dumped
        assert "allowedItemTypes" in dumped
        assert dumped["isSystem"] is True

    def test_ignores_extra_fields(self):
        data = {
            "id": "ct-1",
            "name": "Test",
            "PK": "should-be-dropped",
            "SK": "should-be-dropped",
            "entityType": "should-be-dropped",
        }
        response = CollectionTypeResponse(**data)
        dumped = response.model_dump(mode="json", by_alias=True)

        assert "PK" not in dumped
        assert "SK" not in dumped
        assert "entityType" not in dumped


# ---------------------------------------------------------------------------
# Integration-style Tests — repository write shape
# ---------------------------------------------------------------------------


class TestCreateSatelliteReturnsSnakeCase:
    """Verify the simulated repository write flow returns a snake_case dict."""

    def test_strip_and_convert_simulated(self):
        raw_item = _raw_satellite_dynamo_item()
        cleaned = strip_dynamo_keys(raw_item, extra_keys=_CONFIG_EXTRA_KEYS)
        model = SatelliteRecord.model_validate(cleaned)

        assert isinstance(model, SatelliteRecord)
        assert model.satellite_id == "sat-abc123"
        # Verify no DynamoDB keys leaked
        dumped = model.model_dump()
        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in dumped


class TestGetRegistrationStripsKeys:
    def test_strip_and_convert_simulated(self):
        raw_item = _raw_registration_dynamo_item()
        cleaned = strip_dynamo_keys(raw_item, extra_keys=_CONFIG_EXTRA_KEYS)
        model = CrossAccountRegistration.model_validate(cleaned)

        assert isinstance(model, CrossAccountRegistration)
        assert model.registration_id == "reg-abc123"
        dumped = model.model_dump()
        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in dumped
