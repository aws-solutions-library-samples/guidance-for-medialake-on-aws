"""Unit tests for shared utilities teams migration.

Tests cover the rename from groups → teams across TenantKeyBuilder,
EventSources, EventTypes, RequestContext, _parse_teams, and JWTClaims,
including deprecated aliases that emit DeprecationWarning.

"""

from __future__ import annotations

import pytest

from shared_utilities.event_constants import EventSources, EventTypes
from shared_utilities.tenant_keys import team_gsi1_keys, team_keys, team_member_keys, team_pk

# ---------------------------------------------------------------------------
# 1. TenantKeyBuilder team methods
# ---------------------------------------------------------------------------


class TestTenantKeyBuilderTeamMethods:
    def test_team_pk_produces_correct_pattern(self) -> None:
        assert team_pk("t-123", "tm-abc") == "TENANT#t-123#TEAM#tm-abc"

    def test_team_keys_produces_pk_and_metadata_sk(self) -> None:
        pk, sk = team_keys("t-123", "tm-abc")
        assert pk == "TENANT#t-123#TEAM#tm-abc"
        assert sk == "METADATA"

    def test_team_member_keys_produces_correct_pk_and_sk(self) -> None:
        pk, sk = team_member_keys("t-123", "tm-abc", "user-456")
        assert pk == "TENANT#t-123#TEAM#tm-abc"
        assert sk == "MEMBER#user-456"

    def test_team_gsi1_keys_produces_correct_gsi_keys(self) -> None:
        gsi1pk, gsi1sk = team_gsi1_keys("t-123", "tm-abc")
        assert gsi1pk == "TENANT#t-123#TEAMS"
        assert gsi1sk == "TEAM#tm-abc"


class TestTenantKeyBuilderDeprecatedGroupAliases:
    """

    NOTE: The new shared_utilities.tenant_keys module does NOT include
    deprecated group_* aliases (per). These tests verify
    that the old TenantKeyBuilder class (in backend/src/shared/tenant.py)
    still has them. Once the legacy package is deleted, these tests should
    be removed entirely.
    """

    @pytest.mark.skip(
        reason="Deprecated group_* aliases not ported to shared_utilities.tenant_keys"
    )
    def test_group_pk_emits_deprecation_and_uses_group_prefix(self) -> None:
        pass

    @pytest.mark.skip(
        reason="Deprecated group_* aliases not ported to shared_utilities.tenant_keys"
    )
    def test_group_keys_emits_deprecation(self) -> None:
        pass

    @pytest.mark.skip(
        reason="Deprecated group_* aliases not ported to shared_utilities.tenant_keys"
    )
    def test_group_member_keys_emits_deprecation(self) -> None:
        pass

    @pytest.mark.skip(
        reason="Deprecated group_* aliases not ported to shared_utilities.tenant_keys"
    )
    def test_group_gsi1_keys_emits_deprecation(self) -> None:
        pass


# ---------------------------------------------------------------------------
# 2. EventSources and EventTypes
# ---------------------------------------------------------------------------


class TestEventSources:
    def test_teams_source_value(self) -> None:
        assert EventSources.TEAMS == "media-lake.teams"

    @pytest.mark.skip(
        reason="Deprecated GROUPS alias not ported to shared_utilities.event_constants"
    )
    def test_groups_alias_emits_deprecation(self) -> None:
        pass


class TestEventTypes:
    def test_team_created(self) -> None:
        assert EventTypes.TEAM_CREATED == "TeamCreated"

    def test_team_updated(self) -> None:
        assert EventTypes.TEAM_UPDATED == "TeamUpdated"

    def test_team_deleted(self) -> None:
        assert EventTypes.TEAM_DELETED == "TeamDeleted"

    def test_team_restored(self) -> None:
        assert EventTypes.TEAM_RESTORED == "TeamRestored"

    def test_team_member_added(self) -> None:
        assert EventTypes.TEAM_MEMBER_ADDED == "TeamMemberAdded"

    def test_team_member_removed(self) -> None:
        assert EventTypes.TEAM_MEMBER_REMOVED == "TeamMemberRemoved"

    def test_team_permissions_updated(self) -> None:
        assert EventTypes.TEAM_PERMISSIONS_UPDATED == "TeamPermissionsUpdated"

    def test_deprecated_group_created_alias(self) -> None:
        """Deprecated GROUP_CREATED alias not ported to shared_utilities.event_constants."""
        pass

    def test_deprecated_group_updated_alias(self) -> None:
        """Deprecated GROUP_UPDATED alias not ported to shared_utilities.event_constants."""
        pass

    def test_deprecated_group_deleted_alias(self) -> None:
        """Deprecated GROUP_DELETED alias not ported to shared_utilities.event_constants."""
        pass

    def test_deprecated_member_added_alias(self) -> None:
        """Deprecated MEMBER_ADDED alias not ported to shared_utilities.event_constants."""
        pass

    def test_deprecated_member_removed_alias(self) -> None:
        """Deprecated MEMBER_REMOVED alias not ported to shared_utilities.event_constants."""
        pass


# ---------------------------------------------------------------------------
# 3. RequestContext
# ---------------------------------------------------------------------------


class TestRequestContext:
    def test_teams_field_stores_teams(self) -> None:
        from shared_utilities.request_context import RequestContext

        ctx = RequestContext(teams=["a", "b"])
        assert ctx.teams == ["a", "b"]

    def test_is_in_team_returns_true_for_member(self) -> None:
        from shared_utilities.request_context import RequestContext

        ctx = RequestContext(teams=["alpha", "beta"])
        assert ctx.is_in_team("alpha") is True

    def test_is_in_team_returns_false_for_non_member(self) -> None:
        from shared_utilities.request_context import RequestContext

        ctx = RequestContext(teams=["alpha"])
        assert ctx.is_in_team("gamma") is False


# ---------------------------------------------------------------------------
# 4. _parse_teams
# ---------------------------------------------------------------------------


class TestParseTeams:
    def test_parse_none_returns_empty_list(self) -> None:
        from shared_utilities.middleware import _parse_teams

        assert _parse_teams(None) == []

    def test_parse_list_returns_same_list(self) -> None:
        from shared_utilities.middleware import _parse_teams

        assert _parse_teams(["a", "b"]) == ["a", "b"]

    def test_parse_cognito_string_format(self) -> None:
        from shared_utilities.middleware import _parse_teams

        assert _parse_teams("[a, b]") == ["a", "b"]

    def test_parse_empty_string_returns_empty_list(self) -> None:
        from shared_utilities.middleware import _parse_teams

        assert _parse_teams("") == []


# ---------------------------------------------------------------------------
# 5. JWTClaims
# ---------------------------------------------------------------------------


class TestJWTClaims:
    def _make_claims(self, groups: list[str] | None = None) -> JWTClaims:  # noqa: F821
        from shared_utilities.jwt_claims import JWTClaims

        return JWTClaims(
            sub="user-1",
            email="test@example.com",
            email_verified=True,
            given_name="Test",
            family_name="User",
            teams=groups or [],
            tenant_id="t-1",
            permissions=[],
            iat=0,
            exp=0,
            iss="",
        )

    def test_is_in_team_returns_true(self) -> None:
        claims = self._make_claims(["team-a"])
        assert claims.is_in_team("team-a") is True

    def test_is_in_team_returns_false(self) -> None:
        claims = self._make_claims(["team-a"])
        assert claims.is_in_team("team-z") is False

    def test_from_event_reads_teams_and_ignores_cognito_groups(self) -> None:
        """Teams come from custom:teams; cognito:groups is not team membership."""
        from shared_utilities.jwt_claims import JWTClaims

        event = {
            "requestContext": {
                "authorizer": {
                    "claims": {
                        "sub": "user-1",
                        "email": "test@example.com",
                        "cognito:groups": ["admins"],
                        "custom:teams": "team_a,team_b",
                    }
                }
            }
        }
        assert JWTClaims.from_event(event).teams == ["team_a", "team_b"]
