"""Integration tests for Config service — DynamoDB key leakage prevention.

Tests the full ``strip_dynamo_keys`` → ``Model.model_validate()`` → response
model chain for all Config domain entities (Satellite, Registration, Settings,
CollectionType). Config is a Simple_Domain under the snake_case backend
refactor so hydration happens via ``model_validate()`` directly — no
``from_dynamo_item()`` classmethod is required.

"""

from __future__ import annotations

import sys
from pathlib import Path

_config_src = str(Path(__file__).resolve().parent.parent.parent / "src" / "config")
sys.path = [p for p in sys.path if not p.endswith(("/src/indexes", "/src/tenants", "/src/assets"))]
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

for _mod in list(sys.modules):
    if _mod.startswith(("domain.", "domain", "api.models", "api.")):
        del sys.modules[_mod]

from api.models import (  # noqa: E402
    CollectionTypeResponse,
    RegistrationResponse,
    SatelliteResponse,
    SystemSettingsResponse,
)
from domain.models import CollectionType, SystemSettings  # noqa: E402
from domain.satellite_models import CrossAccountRegistration, SatelliteRecord  # noqa: E402

from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS, strip_dynamo_keys  # noqa: E402

# tenant_id is a legitimate business field on Config models (satellite,
# registration, collection type); entity_type is the snake_case STD
# discriminator column added by the repository and must be stripped.
_CONFIG_EXTRA_KEYS = frozenset({"entity_type"})
_ALL_INTERNAL_KEYS = _DYNAMO_INTERNAL_KEYS


def _raw_satellite_item() -> dict:
    return {
        "PK": "TENANT#t-test",
        "SK": "SATELLITE#region#us-east-1#account#123456789012",
        "GSI1PK": "SATELLITE_STATUS#active",
        "GSI1SK": "SATELLITE#sat-abc",
        "GSI2PK": "REGION#us-east-1",
        "GSI2SK": "SATELLITE#sat-abc",
        "GSI3PK": "ACCOUNT#123456789012",
        "GSI3SK": "SATELLITE#sat-abc",
        "GSI4PK": "TYPE#same-account",
        "GSI4SK": "SATELLITE#sat-abc",
        "GSI5PK": "MANAGED_BY#app",
        "GSI5SK": "SATELLITE#sat-abc",
        "entity_type": "SATELLITE",
        "tenant_id": "t-test",
        "satellite_id": "sat-abc",
        "region": "us-east-1",
        "account_id": "123456789012",
        "display_name": "US East",
        "description": "Primary region",
        "type": "same-account",
        "status": "active",
        "managed_by": "app",
        "created_by": "user-1",
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-06-01T00:00:00Z",
    }


def _raw_registration_item() -> dict:
    return {
        "PK": "TENANT#t-test",
        "SK": "REGISTRATION#reg-abc",
        "entity_type": "CROSS_ACCOUNT_REGISTRATION",
        "tenant_id": "t-test",
        "registration_id": "reg-abc",
        "target_account_id": "111122223333",
        "regions": ["us-east-1"],
        "enabled_services": ["connectors"],
        "external_id": "ml-ext-abc",
        "status": "pending",
    }


def _raw_settings_item() -> dict:
    return {
        "PK": "TENANT#default#SYSTEM_SETTINGS",
        "SK": "SETTINGS",
        "entity_type": "SYSTEM_SETTINGS",
        "tenant_id": "default",
        "buckets": {
            "media_assets": "mlake-media",
            "thumbnails": "mlake-thumbs",
            "processing": "mlake-proc",
        },
        "feature_flags": {"semantic_search": True, "api_keys": False},
        "default_tenant_id": "default",
    }


def _raw_collection_type_item() -> dict:
    return {
        "PK": "TENANT#default#SYSTEM",
        "SK": "COLLTYPE#ct-general",
        "entity_type": "COLLECTION_TYPE",
        "tenant_id": "default",
        "id": "ct-general",
        "name": "General",
        "description": "General purpose",
        "color": "#6B7280",
        "icon": "Folder",
        "is_system": True,
        "is_active": True,
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-01-01T00:00:00Z",
    }


class TestSatelliteNoDynamoLeakage:
    def test_full_chain_no_leakage(self):
        raw = _raw_satellite_item()
        cleaned = strip_dynamo_keys(raw, extra_keys=_CONFIG_EXTRA_KEYS)
        domain = SatelliteRecord.model_validate(cleaned)
        response = SatelliteResponse.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        for key in _ALL_INTERNAL_KEYS:
            assert key not in output, f"Internal key '{key}' leaked into satellite response"

        assert output["satelliteId"] == "sat-abc"


class TestRegistrationNoDynamoLeakage:
    def test_full_chain_no_leakage(self):
        raw = _raw_registration_item()
        cleaned = strip_dynamo_keys(raw, extra_keys=_CONFIG_EXTRA_KEYS)
        domain = CrossAccountRegistration.model_validate(cleaned)
        response = RegistrationResponse.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        for key in _ALL_INTERNAL_KEYS:
            assert key not in output, f"Internal key '{key}' leaked into registration response"

        assert output["registrationId"] == "reg-abc"


class TestSettingsNoDynamoLeakage:
    def test_full_chain_no_leakage(self):
        raw = _raw_settings_item()
        cleaned = strip_dynamo_keys(raw, extra_keys=_CONFIG_EXTRA_KEYS | frozenset({"tenant_id"}))
        domain = SystemSettings.model_validate(cleaned)
        response = SystemSettingsResponse.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        for key in _ALL_INTERNAL_KEYS:
            assert key not in output, f"Internal key '{key}' leaked into settings response"


class TestCollectionTypeNoDynamoLeakage:
    def test_full_chain_no_leakage(self):
        raw = _raw_collection_type_item()
        cleaned = strip_dynamo_keys(raw, extra_keys=_CONFIG_EXTRA_KEYS)
        domain = CollectionType.model_validate(cleaned)
        response = CollectionTypeResponse.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        for key in _ALL_INTERNAL_KEYS:
            assert key not in output, f"Internal key '{key}' leaked into collection type response"

        assert output["id"] == "ct-general"
