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


def _call(tenant, tenant_id="acme", caller_tenant="acme"):
    repo = MagicMock()
    repo.get_tenant.return_value = tenant
    from tenants.api.routes import get_tenant_settings as module

    with (
        patch.object(module, "repository", repo),
        patch.object(module, "get_current_context", lambda: MagicMock(tenant_id=caller_tenant)),
        patch.object(module, "json_response", lambda data, **kw: data),
    ):
        return module.get_tenant_settings(tenant_id)


PIPELINE_DEFAULTS = {
    "maxItemsPerStateChange": 100,
    "maxNotificationRecipients": 50,
    "shareLinksEnabled": False,
    "maxShareLinkHours": 168,
    "maxGenerationsPerRun": 5,
    "maxVisionItemsPerStep": 100,
}


def _tenant(**features):
    tenant = MagicMock()
    tenant.tenant_id = "acme"
    tenant.settings.collections_tenant_wide_grants_enabled = features.get("grants", True)
    tenant.settings.collections_max_per_tenant = features.get("max", 100_000)
    tenant.settings.pipeline_max_items_per_state_change = features.get("items", 100)
    tenant.settings.pipeline_max_notification_recipients = features.get("recipients", 50)
    tenant.settings.pipeline_share_links_enabled = features.get("links", False)
    tenant.settings.pipeline_max_share_link_hours = features.get("hours", 168)
    tenant.settings.pipeline_max_generations_per_run = features.get("gens", 5)
    tenant.settings.pipeline_max_vision_items_per_step = features.get("vision", 100)
    return tenant


def test_it_returns_the_collection_settings_in_the_wire_casing():
    assert _call(_tenant(grants=False, max=5)) == {
        "tenantId": "acme",
        "collections": {"tenantWideGrantsEnabled": False, "maxPerTenant": 5},
        "pipelines": {**PIPELINE_DEFAULTS},
    }


def test_it_always_returns_both_pipeline_limits():
    body = _call(_tenant(items=7, recipients=3))
    assert body["pipelines"] == {
        **PIPELINE_DEFAULTS,
        "maxItemsPerStateChange": 7,
        "maxNotificationRecipients": 3,
    }


def test_it_returns_the_four_phase_3_keys_with_stored_values():
    body = _call(_tenant(links=True, hours=24, gens=9, vision=250))
    assert body["pipelines"]["shareLinksEnabled"] is True
    assert body["pipelines"]["maxShareLinkHours"] == 24
    assert body["pipelines"]["maxGenerationsPerRun"] == 9
    assert body["pipelines"]["maxVisionItemsPerStep"] == 250


def test_a_tenant_with_nothing_stored_gets_the_defaults():
    from tenants.domain.models import TenantSettings

    stored = TenantSettings()
    tenant = _tenant()
    tenant.settings = stored
    assert _call(tenant)["pipelines"] == PIPELINE_DEFAULTS


def test_a_caller_of_another_tenant_is_refused():
    from shared_utilities.exceptions import ForbiddenError

    with pytest.raises(ForbiddenError):
        _call(_tenant(), tenant_id="acme", caller_tenant="other")


def test_a_caller_with_no_tenant_is_refused():
    from shared_utilities.exceptions import ForbiddenError

    with pytest.raises(ForbiddenError):
        _call(_tenant(), tenant_id="acme", caller_tenant="")


def test_a_caller_of_the_same_tenant_is_served():
    assert _call(_tenant(), tenant_id="acme", caller_tenant="acme")["tenantId"] == "acme"


@pytest.mark.parametrize(
    "field,value",
    [
        ("pipelineMaxItemsPerStateChange", 0),
        ("pipelineMaxItemsPerStateChange", 501),
        ("pipelineMaxNotificationRecipients", 0),
        ("pipelineMaxNotificationRecipients", 201),
        ("pipelineMaxShareLinkHours", 0),
        ("pipelineMaxShareLinkHours", 8761),
        ("pipelineMaxGenerationsPerRun", 0),
        ("pipelineMaxGenerationsPerRun", 51),
        ("pipelineMaxVisionItemsPerStep", 0),
        ("pipelineMaxVisionItemsPerStep", 1001),
        ("pipelineShareLinksEnabled", "yes"),
        ("pipelineShareLinksEnabled", 1),
        ("pipelineShareLinksEnabled", "true"),
    ],
)
def test_patch_refuses_out_of_range_pipeline_limits(field, value):
    from pydantic import ValidationError

    from tenants.api.models import UpdateTenantSettingsRequest

    with pytest.raises(ValidationError):
        UpdateTenantSettingsRequest(**{field: value})


@pytest.mark.parametrize(
    "field,value",
    [
        ("pipelineMaxItemsPerStateChange", 1),
        ("pipelineMaxItemsPerStateChange", 500),
        ("pipelineMaxNotificationRecipients", 1),
        ("pipelineMaxNotificationRecipients", 200),
        ("pipelineMaxShareLinkHours", 1),
        ("pipelineMaxShareLinkHours", 8760),
        ("pipelineMaxGenerationsPerRun", 1),
        ("pipelineMaxGenerationsPerRun", 50),
        ("pipelineMaxVisionItemsPerStep", 1),
        ("pipelineMaxVisionItemsPerStep", 1000),
        ("pipelineShareLinksEnabled", True),
        ("pipelineShareLinksEnabled", False),
    ],
)
def test_patch_takes_the_range_edges(field, value):
    from tenants.api.models import UpdateTenantSettingsRequest

    assert getattr(UpdateTenantSettingsRequest(**{field: value}), field) == value


def test_it_cannot_leak_a_field_the_record_gains_later():
    tenant = _tenant()
    tenant.status = "suspended"
    tenant.limits = {"maxUsers": 1}
    body = _call(tenant)
    assert set(body) == {"tenantId", "collections", "pipelines"}
    assert set(body["collections"]) == {"tenantWideGrantsEnabled", "maxPerTenant"}


def test_an_unknown_tenant_is_a_404():
    from aws_lambda_powertools.event_handler.exceptions import NotFoundError

    with pytest.raises(NotFoundError):
        _call(None)


def test_the_quota_defaults_to_100000_and_is_validated():
    from pydantic import ValidationError

    from tenants.api.models import TenantSettingsValues, UpdateTenantSettingsRequest
    from tenants.domain.models import TenantSettings

    assert TenantSettings().collections_max_per_tenant == 100_000
    assert TenantSettingsValues().collectionsMaxPerTenant == 100_000
    assert UpdateTenantSettingsRequest(collectionsMaxPerTenant=10).collectionsMaxPerTenant == 10
    with pytest.raises(ValidationError):
        UpdateTenantSettingsRequest(collectionsMaxPerTenant=0)
