"""Tests for GET /tenants/{id}/settings: the per-domain settings, and only those."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

# The tenants route modules use bare-name imports like ``from handler import app``
# (matching the Lambda runtime where the handler root IS backend/src/tenants/api).
_tenants_api = str(Path(__file__).resolve().parents[2] / "src" / "tenants" / "api")
if _tenants_api not in sys.path:
    sys.path.insert(0, _tenants_api)

# Pre-import so patch("tenants.api.routes.get_tenant_settings.X") resolves.
importlib.import_module("tenants.api.routes.get_tenant_settings")


def _call(tenant, tenant_id="acme"):
    repo = MagicMock()
    repo.get_tenant.return_value = tenant
    from tenants.api.routes import get_tenant_settings as module

    with (
        patch.object(module, "repository", repo),
        patch.object(module, "json_response", lambda data, **kw: data),
    ):
        return module.get_tenant_settings(tenant_id)


def _tenant(**features):
    tenant = MagicMock()
    tenant.tenant_id = "acme"
    tenant.features.collections_tenant_wide_grants_enabled = features.get("grants", True)
    tenant.features.collections_max_per_tenant = features.get("max", 100_000)
    return tenant


def test_it_returns_the_collection_settings_in_the_wire_casing():
    assert _call(_tenant(grants=False, max=5)) == {
        "tenantId": "acme",
        "collections": {"tenantWideGrantsEnabled": False, "maxPerTenant": 5},
    }


def test_it_cannot_leak_a_field_the_record_gains_later():
    tenant = _tenant()
    tenant.status = "suspended"
    tenant.limits = {"maxUsers": 1}
    body = _call(tenant)
    assert set(body) == {"tenantId", "collections"}
    assert set(body["collections"]) == {"tenantWideGrantsEnabled", "maxPerTenant"}


def test_an_unknown_tenant_is_a_404():
    from aws_lambda_powertools.event_handler.exceptions import NotFoundError

    with pytest.raises(NotFoundError):
        _call(None)


def test_the_quota_defaults_to_100000_and_is_validated():
    from pydantic import ValidationError

    from tenants.api.models import TenantFeatureFlags, UpdateTenantFeaturesRequest
    from tenants.domain.models import TenantFeatures

    assert TenantFeatures().collections_max_per_tenant == 100_000
    assert TenantFeatureFlags().collectionsMaxPerTenant == 100_000
    assert UpdateTenantFeaturesRequest(collectionsMaxPerTenant=10).collectionsMaxPerTenant == 10
    with pytest.raises(ValidationError):
        UpdateTenantFeaturesRequest(collectionsMaxPerTenant=0)
