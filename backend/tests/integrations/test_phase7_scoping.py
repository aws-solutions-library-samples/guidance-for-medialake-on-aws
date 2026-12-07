"""Scoping data model, the server-side create gate, and the cache window.

* The ``scope`` / ``team_id`` / ``shares`` shape exists now (behaving
  tenant-wide) so enforcement can be switched on later without a data migration.
  The server-side ``integrations:create`` gate is covered at the route level in
  ``test_api_routes.py`` — asserting it through ``RequestContext.has_permission``
  here only tested a shared utility and could not detect the gate's removal.
* The credential cache window is the agreed 15 minutes, and rotation
  busts it explicitly.
"""

from __future__ import annotations

from datetime import UTC, datetime

from integrations.domain.models import (
    Integration,
    IntegrationScope,
    IntegrationShare,
    IntegrationStatus,
    IntegrationType,
    ShareAccess,
)
from integrations.domain.services import CACHE_TTL_SECONDS


def _integration(**overrides) -> Integration:
    base = {
        "tenant_id": "t-1",
        "integration_id": "int-1",
        "name": "prod-key",
        "type": IntegrationType.PIPELINE_NODE,
        "auth_method": "api_key",
        "secret_arn": "arn:aws:secretsmanager:::secret:x",
        "owner": "u-1",
        "created_by": "u-1",
        "created_at": datetime.now(UTC),
        "updated_at": datetime.now(UTC),
    }
    base.update(overrides)
    return Integration(**base)


class TestScopingDataModel:
    def test_defaults_to_tenant_scope(self):
        """Tenant-wide is today's enforced behaviour, so it must be the default."""
        assert _integration().scope is IntegrationScope.TENANT

    def test_scope_vocabulary(self):
        assert {s.value for s in IntegrationScope} == {"tenant", "team", "owner"}

    def test_team_scope_can_carry_a_team(self):
        record = _integration(scope=IntegrationScope.TEAM, team_id="team-7")
        assert record.scope is IntegrationScope.TEAM
        assert record.team_id == "team-7"

    def test_shares_default_empty(self):
        assert _integration().shares == []

    def test_shares_accept_principal_and_access(self):
        record = _integration(
            shares=[IntegrationShare(principal="user:u-2", access=ShareAccess.MANAGE)]
        )
        assert record.shares[0].principal == "user:u-2"
        assert record.shares[0].access is ShareAccess.MANAGE

    def test_share_access_defaults_to_use(self):
        """A share should not silently confer management rights."""
        assert IntegrationShare(principal="team:t-9").access is ShareAccess.USE

    def test_owner_is_recorded_for_future_owner_scope(self):
        assert _integration().owner == "u-1"

    def test_scoping_fields_survive_serialization(self):
        """The fields must round-trip, or enforcement later reads nothing."""
        record = _integration(
            scope=IntegrationScope.OWNER,
            shares=[IntegrationShare(principal="user:u-3")],
        )
        dumped = record.model_dump(mode="json")
        assert dumped["scope"] == "owner"
        assert dumped["shares"][0]["principal"] == "user:u-3"
        assert Integration(**record.model_dump()).scope is IntegrationScope.OWNER


class TestStatusUnaffected:
    def test_default_status_still_active(self):
        assert _integration().status is IntegrationStatus.ACTIVE


class TestCredentialCacheWindow:
    def test_cache_ttl_is_fifteen_minutes(self):
        """Agreed revocation exposure bound (warm-container lifetime)."""
        assert CACHE_TTL_SECONDS == 15 * 60

    def test_rotation_busts_the_cache(self):
        """TTL alone would leave a rotated credential live for up to 15 minutes."""
        from integrations.domain import services
        from integrations.domain.models import ResolvedCredential

        resolved = ResolvedCredential(
            integration_id="int-1",
            secret_arn="arn:aws:secretsmanager:::secret:x",
            auth_method="api_key",
            status=IntegrationStatus.ACTIVE,
        )
        key = "t-1:id:int-1"
        services._credential_cache[key] = (resolved, 1 << 62)
        assert key in services._credential_cache

        services.invalidate_credential_cache("t-1", "int-1")

        assert key not in services._credential_cache
