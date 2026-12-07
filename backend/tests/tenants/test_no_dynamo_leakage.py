"""Integration tests for Tenants service — DynamoDB key leakage prevention.

Tests the full ``strip_dynamo_keys`` → ``Model.model_validate`` → response model
chain to verify no internal keys appear in the final serialized output.

"""

from __future__ import annotations

import sys
from pathlib import Path

_tenants_src = str(Path(__file__).resolve().parent.parent.parent / "src" / "tenants")
sys.path = [p for p in sys.path if not p.endswith(("/src/indexes", "/src/config", "/src/assets"))]
if _tenants_src not in sys.path:
    sys.path.insert(0, _tenants_src)

for _mod in list(sys.modules):
    if _mod.startswith(("domain.", "domain", "api.models", "api.")):
        del sys.modules[_mod]

from api.models import TenantMemberResponse, TenantResponse, TenantSummary  # noqa: E402
from domain.models import Tenant, TenantMember  # noqa: E402

from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS, strip_dynamo_keys  # noqa: E402

# For Tenants, tenant_id IS a business field (it's the tenant's own ID)
_ALL_INTERNAL_KEYS = _DYNAMO_INTERNAL_KEYS


def _raw_tenant_item() -> dict:
    return {
        "PK": "TENANT#t-abc",
        "SK": "METADATA",
        "GSI1PK": "TENANT_STATUS#active",
        "GSI1SK": "TENANT#t-abc",
        "GSI2PK": "ALL_TENANTS",
        "GSI2SK": "CREATED#2024-01-01",
        "GSI3PK": "OWNER#user-1",
        "GSI3SK": "TENANT#t-abc",
        "GSI4PK": "DEFAULT_TENANT",
        "GSI4SK": "TENANT#t-abc",
        "GSI5PK": "REGION#us-east-1",
        "GSI5SK": "TENANT#t-abc",
        "entity_type": "TENANT",
        "tenant_id": "t-abc",
        "name": "Acme Corp",
        "status": "active",
        "is_default": False,
        "limits": {"max_users": 50, "max_storage_gb": 200},
        "feature_flags": {"semantic_search": True, "api_keys": False},
        "branding": {"logo_url": "https://example.com/logo.png"},
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-06-01T00:00:00Z",
        "created_by": "user-1",
    }


def _raw_member_item() -> dict:
    return {
        "PK": "TENANT#t-abc",
        "SK": "MEMBER#user-42",
        "GSI1PK": "USER#user-42",
        "GSI1SK": "TENANT#t-abc",
        "entity_type": "TENANT_MEMBER",
        "user_id": "user-42",
        "tenant_id": "t-abc",
        "role": "admin",
        "joined_at": "2024-02-01T00:00:00Z",
        "invited_by": "user-1",
    }


class TestTenantsNoDynamoLeakage:
    """Full chain integration test for Tenant entities."""

    def test_get_tenant_chain_no_leakage(self):
        raw = _raw_tenant_item()
        cleaned = strip_dynamo_keys(raw)
        domain = Tenant.model_validate(cleaned)
        response = TenantResponse.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        for key in _ALL_INTERNAL_KEYS:
            assert key not in output, f"Internal key '{key}' leaked into tenant response"

        assert output["name"] == "Acme Corp"
        assert output["status"] == "active"

    def test_list_tenants_chain_no_leakage(self):
        raw = _raw_tenant_item()
        cleaned = strip_dynamo_keys(raw)
        domain = Tenant.model_validate(cleaned)
        response = TenantSummary.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        for key in _ALL_INTERNAL_KEYS:
            assert key not in output, f"Internal key '{key}' leaked into tenant summary"

    def test_update_tenant_all_new_chain_no_leakage(self):
        all_new = _raw_tenant_item()
        all_new["name"] = "Acme Corp Updated"
        cleaned = strip_dynamo_keys(all_new)
        domain = Tenant.model_validate(cleaned)
        response = TenantResponse.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        for key in _ALL_INTERNAL_KEYS:
            assert key not in output, f"Internal key '{key}' leaked in update response"

        assert output["name"] == "Acme Corp Updated"


class TestTenantMembersNoDynamoLeakage:
    """Full chain integration test for TenantMember entities."""

    def test_get_member_chain_no_leakage(self):
        raw = _raw_member_item()
        cleaned = strip_dynamo_keys(raw)
        domain = TenantMember.model_validate(cleaned)
        response = TenantMemberResponse.from_domain(domain)
        output = response.model_dump(mode="json", by_alias=True)

        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in output, f"Internal key '{key}' leaked into member response"

        assert output["userId"] == "user-42"
        assert output["role"] == "admin"
