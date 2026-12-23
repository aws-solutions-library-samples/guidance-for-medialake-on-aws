"""Unit tests for the groups -> teams rename in shared utilities.

Covers EventSources, EventTypes, RequestContext, _parse_teams and JWTClaims. The team key
functions (``team_pk`` and friends) are tested in ``test_tenant_keys.py`` and
``test_tenant_team_keys_properties.py``. The deprecated ``group_*`` aliases were never
ported to ``shared_utilities``, so nothing here tests them.
"""

from __future__ import annotations

from shared_utilities.event_constants import EventSources, EventTypes

# ---------------------------------------------------------------------------
# 1. EventSources and EventTypes
# ---------------------------------------------------------------------------


class TestEventSources:
    def test_teams_source_value(self) -> None:
        assert EventSources.TEAMS == "media-lake.teams"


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


# ---------------------------------------------------------------------------
# 2. RequestContext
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
# 3. _parse_teams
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
# 4. JWTClaims
# ---------------------------------------------------------------------------


class TestJWTClaims:
    def _make_claims(self, teams: list[str] | None = None):
        from shared_utilities.jwt_claims import JWTClaims

        return JWTClaims(
            sub="user-1",
            email="test@example.com",
            email_verified=True,
            given_name="Test",
            family_name="User",
            teams=teams or [],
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
