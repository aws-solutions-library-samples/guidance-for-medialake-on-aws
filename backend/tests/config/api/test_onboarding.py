"""Unit tests for the platform system-setup onboarding state.

Covers ConfigRepository.get/update/reset_system_onboarding persistence (Moto)
and the SystemOnboardingResponse.from_domain mapping.

The system-setup track is platform-level (a single global record), distinct
from the per-user product tour stored in the me/settings 'onboarding' namespace.

Import bootstrap: the Config Lambda uses Lambda-style bare imports
(``from domain.models import ...`` inside ``api/repository.py``). To resolve
those to the config domain regardless of sibling-domain test import order, we
drop sibling ``src/<domain>`` roots from ``sys.path``, prepend ``src/config``,
and clear cached bare ``domain``/``api`` modules before importing — mirroring
``tests/tenants/test_response_models.py``.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

# ---------------------------------------------------------------------------
# Import bootstrap (order-independent resolution to the config domain)
# ---------------------------------------------------------------------------
# The Config Lambda's api/repository.py uses a bare ``from domain.models import``.
# Prepend src/config so that bare ``domain`` resolves to the config domain, clear
# any cached ``domain`` module so the next import re-resolves, then import the
# config modules AT MODULE TOP (collection time) and capture the references — so
# later sibling-domain test imports can't rebind them out from under us. We do
# NOT remove sibling roots (that would break their own bootstraps).
_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)
else:
    sys.path.remove(_config_src)
    sys.path.insert(0, _config_src)
for _mod_name in list(sys.modules):
    if _mod_name == "domain" or _mod_name.startswith("domain."):
        del sys.modules[_mod_name]

from config.api.models import SystemOnboardingResponse  # noqa: E402
from config.api.repository import ConfigRepository  # noqa: E402
from config.domain.models import SystemOnboardingState  # noqa: E402

CONFIG_TABLE = "test-config-onboarding"


def _create_config_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    dynamodb.create_table(
        TableName=CONFIG_TABLE,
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


def _repo():
    return ConfigRepository(CONFIG_TABLE)


# =========================================================================
# Repository persistence
# =========================================================================


class TestSystemOnboardingRepository:
    @mock_aws
    def test_get_returns_pending_default_when_absent(self):
        _create_config_table()
        state = _repo().get_system_onboarding()
        assert state.status == "pending"
        assert state.version == 1
        assert state.completed_steps == []
        assert state.completed_by is None

    @mock_aws
    def test_update_to_completed_sets_actor_and_timestamps(self):
        _create_config_table()
        repo = _repo()
        state = repo.update_system_onboarding(
            {"status": "completed", "completed_steps": ["welcome", "storage"]},
            actor="u-123",
        )
        assert state.status == "completed"
        assert state.completed_steps == ["welcome", "storage"]
        assert state.completed_by == "u-123"
        assert state.completed_at is not None
        assert state.updated_at is not None

        reread = repo.get_system_onboarding()
        assert reread.status == "completed"
        assert reread.completed_by == "u-123"

    @mock_aws
    def test_version_bump_persists(self):
        _create_config_table()
        repo = _repo()
        repo.update_system_onboarding({"version": 2}, actor="u-1")
        assert repo.get_system_onboarding().version == 2

    @mock_aws
    def test_reset_restores_pending(self):
        _create_config_table()
        repo = _repo()
        repo.update_system_onboarding({"status": "completed"}, actor="u-1")
        state = repo.reset_system_onboarding()
        assert state.status == "pending"
        assert repo.get_system_onboarding().status == "pending"

    @mock_aws
    def test_dismissed_status_records_actor(self):
        _create_config_table()
        repo = _repo()
        state = repo.update_system_onboarding({"status": "dismissed"}, actor="u-admin")
        assert state.status == "dismissed"
        assert state.completed_by == "u-admin"

    @mock_aws
    def test_enabled_defaults_true(self):
        _create_config_table()
        assert _repo().get_system_onboarding().enabled is True

    @mock_aws
    def test_disable_org_wide_keeps_status_pending(self):
        _create_config_table()
        repo = _repo()
        state = repo.update_system_onboarding({"enabled": False}, actor="u-admin")
        assert state.enabled is False
        # Disabling the experience must not mark setup complete.
        assert state.status == "pending"
        assert repo.get_system_onboarding().enabled is False


# =========================================================================
# Response mapping
# =========================================================================


class TestResponseMapping:
    def test_from_domain_maps_snake_to_camel(self):
        state = SystemOnboardingState(
            status="completed",
            completed_steps=["welcome"],
            version=3,
            enabled=False,
            completed_by="u-9",
            completed_at="2026-01-01T00:00:00+00:00",
            updated_at="2026-01-02T00:00:00+00:00",
        )
        resp = SystemOnboardingResponse.from_domain(state)
        dumped = resp.model_dump(mode="json", by_alias=True)
        assert dumped["status"] == "completed"
        assert dumped["completedSteps"] == ["welcome"]
        assert dumped["version"] == 3
        assert dumped["enabled"] is False
        assert dumped["completedBy"] == "u-9"
        assert dumped["completedAt"] == "2026-01-01T00:00:00+00:00"


# =========================================================================
# Tenant onboarding policy (per tenant)
# =========================================================================


class TestTenantOnboardingPolicy:
    @mock_aws
    def test_defaults_to_enabled_when_absent(self):
        _create_config_table()
        policy = _repo().get_tenant_onboarding_policy("t-a")
        assert policy.enabled is True
        assert policy.updated_by is None

    @mock_aws
    def test_set_and_reread_is_per_tenant(self):
        _create_config_table()
        repo = _repo()
        written = repo.set_tenant_onboarding_policy("t-a", enabled=False, actor="admin-1")
        assert written.enabled is False
        assert written.updated_by == "admin-1"
        assert written.updated_at is not None

        assert repo.get_tenant_onboarding_policy("t-a").enabled is False
        # Another tenant is untouched.
        assert repo.get_tenant_onboarding_policy("t-b").enabled is True

    @mock_aws
    def test_lives_in_the_tenant_partition_not_the_system_record(self):
        _create_config_table()
        repo = _repo()
        repo.set_tenant_onboarding_policy("t-a", enabled=False, actor="admin-1")
        # The deployment-wide switch is a different record and stays on.
        assert repo.get_system_onboarding().enabled is True
        items = (
            boto3.resource("dynamodb", region_name="us-east-1").Table(CONFIG_TABLE).scan()["Items"]
        )
        keys = {(i["PK"], i["SK"]) for i in items}
        assert ("TENANT#t-a", "ONBOARDING_POLICY") in keys


class TestTenantOnboardingPolicyRequest:
    def test_accepts_booleans_only(self):
        from config.api.models import UpdateTenantOnboardingPolicyRequest

        assert (
            UpdateTenantOnboardingPolicyRequest.model_validate({"enabled": False}).enabled is False
        )
        import pytest as _pytest
        from pydantic import ValidationError

        for bad in ("yes", 1, "true", None):
            with _pytest.raises(ValidationError):
                UpdateTenantOnboardingPolicyRequest.model_validate({"enabled": bad})


class TestPlatformRecordGate:
    """The deployment-wide onboarding record is writable by platform operators only.

    It used to be gated on ``ctx.is_admin``, which any tenant's admin (``*:*``)
    satisfies. Only a platform-plane scope (the platform-operators set) passes now.
    """

    def _gate(self, permissions):
        from unittest.mock import patch

        from routes import onboarding

        from shared_utilities.request_context import RequestContext

        ctx = RequestContext(tenant_id="t-1", user_id="u-1", permissions=permissions)
        with patch.object(onboarding, "get_current_context", return_value=ctx):
            return onboarding._require_platform_admin()

    def test_platform_operator_passes(self):
        assert self._gate(["platform.*:*"]).user_id == "u-1"

    def test_tenant_admin_is_refused(self):
        import pytest

        from shared_utilities.exceptions import ForbiddenError

        with pytest.raises(ForbiddenError):
            self._gate(["*:*"])
