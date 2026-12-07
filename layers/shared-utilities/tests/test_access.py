"""Tests for shared_utilities.access — the access resolver helpers.

Validates: access_resolver, team_snapshot.tenant_filter, team_admin_check
(team-admin authority); tenant safety (every read is tenant-scoped). These are PURE
functions over the read shapes
(``contracts/auth/access-resolver-reads.schema.json`` and the team rows): no
boto3 is imported here, and a repository read is supplied as an injected callable.
"""

from __future__ import annotations

import pytest
from shared_utilities.access import (
    is_team_admin,
    keep_tenant_teams,
    resolve_effective_access,
)
from shared_utilities.exceptions import ValidationError

# --- The two row shapes resolve_effective_access reads (access_resolver_reads) ---


def _active_tenant_row() -> dict:
    return {"PK": "TENANT#t-1", "SK": "CONFIG", "status": "active"}


def _resolved_row(pk: str, perms: list[str]) -> dict:
    return {"PK": pk, "SK": "RESOLVED_PERMISSIONS", "permissions": perms}


class TestResolveEffectiveAccess:
    """``resolve_effective_access`` unions the user and snapshot-team permission
    rows under the tenant's status, reading only through the injected callable.
    """

    def _reader_from(self, rows: dict[tuple[str, str], dict]):
        """Build a BatchGet-style reader: keys -> row (missing keys absent)."""

        def read(keys: list[tuple[str, str]]) -> list[dict]:
            return [rows[k] for k in keys if k in rows]

        return read

    def test_resolve_effective_access(self):
        rows = {
            ("TENANT#t-1", "CONFIG"): _active_tenant_row(),
            ("TENANT#t-1#USER#u-1", "RESOLVED_PERMISSIONS"): _resolved_row(
                "TENANT#t-1#USER#u-1", ["assets:read", "agents:invoke"]
            ),
            ("TENANT#t-1#TEAM#Editors", "RESOLVED_PERMISSIONS"): _resolved_row(
                "TENANT#t-1#TEAM#Editors", ["agents:invoke", "skills:create"]
            ),
        }
        result = resolve_effective_access(
            tenant_id="t-1",
            user_id="u-1",
            teams=["Editors"],
            read=self._reader_from(rows),
        )
        # Effective permissions union user- and team-inherited grants.
        assert set(result["permissions"]) == {
            "assets:read",
            "agents:invoke",
            "skills:create",
        }

    def test_the_members_role_is_the_baseline(self):
        """Main 28324c16c: the membership role carries the baseline permission
        set (a ROLE principal's RESOLVED_PERMISSIONS row). A gateway call for a
        user with no direct grants got no permissions at all (dev check of the
        merge, 2026-11-09: granted_permissions_count 0 on every tool call)."""
        rows = {
            ("TENANT#t-1", "CONFIG"): _active_tenant_row(),
            ("TENANT#t-1#ROLE#editor", "RESOLVED_PERMISSIONS"): _resolved_row(
                "TENANT#t-1#ROLE#editor", ["assets:read", "search:read"]
            ),
        }
        result = resolve_effective_access(
            tenant_id="t-1", user_id="u-1", teams=[], role="editor", read=self._reader_from(rows)
        )
        assert set(result["permissions"]) == {"assets:read", "search:read"}
        none = resolve_effective_access(
            tenant_id="t-1", user_id="u-1", teams=[], role=None, read=self._reader_from(rows)
        )
        assert none["permissions"] == []

    def test_pipeline_actor_has_no_user_row(self):
        """A pipeline actor (user_id None) resolves only team-inherited grants."""
        rows = {
            ("TENANT#t-1", "CONFIG"): _active_tenant_row(),
            ("TENANT#t-1#TEAM#Editors", "RESOLVED_PERMISSIONS"): _resolved_row(
                "TENANT#t-1#TEAM#Editors", ["agents:invoke"]
            ),
        }
        result = resolve_effective_access(
            tenant_id="t-1", user_id=None, teams=["Editors"], read=self._reader_from(rows)
        )
        assert result["permissions"] == ["agents:invoke"]

    def test_suspended_tenant_yields_no_permissions(self):
        rows = {
            ("TENANT#t-1", "CONFIG"): {"PK": "TENANT#t-1", "SK": "CONFIG", "status": "suspended"},
            ("TENANT#t-1#USER#u-1", "RESOLVED_PERMISSIONS"): _resolved_row(
                "TENANT#t-1#USER#u-1", ["assets:read"]
            ),
        }
        result = resolve_effective_access(
            tenant_id="t-1", user_id="u-1", teams=[], read=self._reader_from(rows)
        )
        assert result["permissions"] == []

    def test_missing_tenant_row_does_not_revoke(self):
        """A missing config row or attribute does not revoke (pre_token_gen parity)."""
        rows = {
            ("TENANT#t-1#USER#u-1", "RESOLVED_PERMISSIONS"): _resolved_row(
                "TENANT#t-1#USER#u-1", ["assets:read"]
            ),
        }
        result = resolve_effective_access(
            tenant_id="t-1", user_id="u-1", teams=[], read=self._reader_from(rows)
        )
        assert result["permissions"] == ["assets:read"]

    def test_refuses_missing_tenant(self):
        with pytest.raises(ValidationError, match="Tenant"):
            resolve_effective_access(tenant_id="", user_id="u-1", teams=[], read=lambda k: [])


class TestIsTeamAdmin:
    """``is_team_admin`` is a point read of the teams ``ADMIN#`` row for
    (tenant, team, user), built from the key shape. The row read is injected.
    """

    def test_is_team_admin(self):
        def read(pk: str, sk: str) -> dict | None:
            if pk == "TENANT#t-1#TEAM#team-a" and sk == "ADMIN#u-1":
                return {"PK": pk, "SK": sk}
            return None

        assert is_team_admin(tenant_id="t-1", team_id="team-a", user_id="u-1", read=read) is True

    def test_not_team_admin_when_row_absent(self):
        assert (
            is_team_admin(tenant_id="t-1", team_id="team-a", user_id="u-2", read=lambda p, s: None)
            is False
        )

    def test_refuses_missing_tenant(self):
        with pytest.raises(ValidationError, match="Tenant"):
            is_team_admin(tenant_id="", team_id="team-a", user_id="u-1", read=lambda p, s: None)


class TestKeepTenantTeams:
    """``keep_tenant_teams`` keeps a snapshot's teams to the custom teams that
    exist in this tenant (tenant_filter). The existence check is injected.
    """

    def test_keep_tenant_teams_filters_other_tenants(self):
        # Only team-a exists as a custom team row in this tenant.
        existing = {"team-a"}

        kept = keep_tenant_teams(
            tenant_id="t-1",
            teams=["team-a", "team-ghost"],
            team_exists=lambda tid, team: team in existing,
        )
        assert "team-a" in kept
        assert "team-ghost" not in kept

    def test_former_system_team_names_are_not_special(self):
        """Teams are tenant rows (main 0062063aa): a former Cognito system team
        name is kept only if a row for it exists, like any other team."""
        kept = keep_tenant_teams(
            tenant_id="t-1", teams=["Editors"], team_exists=lambda tid, team: False
        )
        assert kept == []

    def test_refuses_missing_tenant(self):
        with pytest.raises(ValidationError, match="Tenant"):
            keep_tenant_teams(tenant_id="", teams=["team-a"], team_exists=lambda t, x: True)
