"""Tests for jwt_claims module — JWTClaims parsing, permissions, team membership."""

from __future__ import annotations

import pytest
from shared_utilities.jwt_claims import JWTClaims


def _make_rest_event(claims: dict) -> dict:
    """Build a REST API (v1) event with authorizer claims."""
    return {"requestContext": {"authorizer": {"claims": claims}}}


def _make_http_event(claims: dict) -> dict:
    """Build an HTTP API (v2) event with JWT claims."""
    return {"requestContext": {"authorizer": {"jwt": {"claims": claims}}}}


def _base_claims(**overrides) -> dict:
    """Build minimal valid claims dict."""
    base = {
        "sub": "user-123",
        "email": "user@example.com",
        "email_verified": "true",
        "iat": 1700000000,
        "exp": 1700003600,
        "iss": "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc",
    }
    base.update(overrides)
    return base


class TestFromEvent:
    """Test JWTClaims.from_event() extraction."""

    def test_rest_api_format(self):
        event = _make_rest_event(_base_claims())
        claims = JWTClaims.from_event(event)
        assert claims.sub == "user-123"
        assert claims.email == "user@example.com"

    def test_http_api_format(self):
        event = _make_http_event(_base_claims())
        claims = JWTClaims.from_event(event)
        assert claims.sub == "user-123"

    def test_lambda_authorizer_format(self):
        event = {
            "requestContext": {
                "authorizer": {
                    "userId": "user-456",
                    "email": "admin@example.com",
                    "tenantId": "t-1",
                }
            }
        }
        claims = JWTClaims.from_event(event)
        assert claims.sub == "user-456"
        assert claims.tenant_id == "t-1"

    def test_no_claims_raises(self):
        with pytest.raises(ValueError, match="No JWT claims"):
            JWTClaims.from_event({})

    def test_missing_sub_raises(self):
        event = _make_rest_event({"email": "test@example.com"})
        with pytest.raises(KeyError, match="sub"):
            JWTClaims.from_event(event)


class TestTeams:
    """Teams come from custom:teams; Cognito groups are ignored."""

    def test_comma_separated_teams(self):
        event = _make_rest_event(_base_claims(**{"custom:teams": "team_a,team_b"}))
        assert JWTClaims.from_event(event).teams == ["team_a", "team_b"]

    def test_no_teams(self):
        assert JWTClaims.from_event(_make_rest_event(_base_claims())).teams == []

    def test_cognito_groups_are_not_teams(self):
        """Groups are pool-wide names shared by every tenant (ML-001)."""
        event = _make_rest_event(_base_claims(**{"cognito:groups": ["Admins"]}))
        claims = JWTClaims.from_event(event)
        assert claims.teams == []
        assert claims.is_in_team("Admins") is False


class TestPermissions:
    """Test permission checking."""

    def test_exact_match(self):
        event = _make_rest_event(_base_claims(**{"custom:permissions": "assets:read,assets:write"}))
        claims = JWTClaims.from_event(event)
        assert claims.has_permission("assets:read") is True
        assert claims.has_permission("users:delete") is False

    def test_admin_wildcard_grants_tenant_not_platform(self):
        """``*:*`` grants any tenant scope but the carve-out denies ``platform.*``
         — ``has_permission`` routes through the ``permission_granted``
        matcher with no ``if "*:*": return True`` shortcut."""
        event = _make_rest_event(_base_claims(**{"custom:permissions": "*:*"}))
        claims = JWTClaims.from_event(event)
        assert claims.has_permission("assets:read") is True
        assert claims.has_permission("users:delete") is True
        # Carve-out: a tenant wildcard never reaches platform authority.
        assert claims.has_permission("platform.tenants:create") is False
        assert claims.has_permission("platform.members:write") is False

    def test_explicit_platform_grant_permits_platform(self):
        """An explicit ``platform.*:*`` grant permits platform scopes."""
        event = _make_rest_event(_base_claims(**{"custom:permissions": "*:*,platform.*:*"}))
        claims = JWTClaims.from_event(event)
        assert claims.has_permission("platform.tenants:create") is True
        assert claims.has_permission("assets:read") is True

    def test_resource_wildcard(self):
        event = _make_rest_event(_base_claims(**{"custom:permissions": "assets:*"}))
        claims = JWTClaims.from_event(event)
        assert claims.has_permission("assets:delete") is True
        assert claims.has_permission("users:read") is False


class TestConvenienceMethods:
    """Test convenience properties and methods."""

    def test_user_id_alias(self):
        event = _make_rest_event(_base_claims())
        claims = JWTClaims.from_event(event)
        assert claims.user_id == claims.sub

    def test_full_name(self):
        event = _make_rest_event(_base_claims(given_name="John", family_name="Doe"))
        claims = JWTClaims.from_event(event)
        assert claims.full_name == "John Doe"

    def test_full_name_none(self):
        event = _make_rest_event(_base_claims())
        claims = JWTClaims.from_event(event)
        assert claims.full_name is None

    def test_can_access_user(self):
        event = _make_rest_event(_base_claims())
        claims = JWTClaims.from_event(event)
        assert claims.can_access_user("user-123") is True
        assert claims.can_access_user("other-user") is False

    def test_is_in_team(self):
        event = _make_rest_event(_base_claims(**{"custom:teams": "editors"}))
        claims = JWTClaims.from_event(event)
        assert claims.is_in_team("editors") is True
        assert claims.is_in_team("admins") is False

    def test_has_tenant(self):
        event = _make_rest_event(_base_claims(**{"custom:tenant_id": "t-1"}))
        claims = JWTClaims.from_event(event)
        assert claims.has_tenant() is True

    def test_to_dict(self):
        event = _make_rest_event(_base_claims())
        claims = JWTClaims.from_event(event)
        d = claims.to_dict()
        assert d["sub"] == "user-123"
        assert "email" in d
