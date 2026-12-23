"""Unit tests for Pre-Token-Generation V2 Lambda handler.

Tests cover:
- V2 response format structure (Req 6.6)
- Claim injection into both access and ID tokens (Req 6.1, 6.3, 6.6)
- custom:teams claim (access token only, sorted, comma-separated)
- No tenant fabrication when the user has no ACTIVE_TENANT record
- Fail-closed on unexpected DynamoDB read faults
- Existing active tenant preservation
- Permission resolution from team RESOLVED_PERMISSIONS (Req 6.2, 6.3)
- Size guard for encoded permissions (Req 6.4)
- No custom:role claim (Req 6.7)

"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

USERS_TABLE_NAME = "test-users-table"
PERMISSIONS_TABLE_NAME = "test-permissions-table"
USER_SUB = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


TEAMS_TABLE_NAME = "test-teams-table"


@pytest.fixture(autouse=True)
def _no_teams_table_leak():
    """``_ensure_teams_table`` sets TEAMS_TABLE_NAME; other files' mocks lack the table."""
    yield
    os.environ.pop("TEAMS_TABLE_NAME", None)


def _ensure_teams_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    os.environ["TEAMS_TABLE_NAME"] = TEAMS_TABLE_NAME
    try:
        return dynamodb.create_table(
            TableName=TEAMS_TABLE_NAME,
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
    except dynamodb.meta.client.exceptions.ResourceInUseException:
        return dynamodb.Table(TEAMS_TABLE_NAME)


def _seed_teams(user_sub: str, tenant_id: str, teams: list[str]) -> None:
    """Teams' per-member projection: the user's active teams in one tenant."""
    _ensure_teams_table().put_item(
        Item={
            "PK": f"TENANT#{tenant_id}#USER#{user_sub}",
            "SK": "TEAMS",
            "team_ids": set(teams),
        }
    )


def _build_event(user_sub: str = USER_SUB, groups: list[str] | None = None) -> dict:
    """Build a Cognito V2_0 pre-token-generation trigger event.

    ``groups`` is test shorthand for "the user is in these teams": it writes
    Teams' per-member row in every tenant the user is a member of. Pre-token
    never reads Cognito groups (they are shared across tenants), so the event
    keeps them only to prove they are ignored.
    """
    if groups:
        users = boto3.resource("dynamodb", region_name="us-east-1").Table(USERS_TABLE_NAME)
        rows = users.query(
            KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
            ExpressionAttributeValues={":pk": f"USER#{user_sub}", ":sk": "MEMBERSHIP#TENANT#"},
        )["Items"]
        for row in rows:
            _seed_teams(user_sub, row["SK"][len("MEMBERSHIP#TENANT#") :], groups)
    return {
        "version": "2",
        "triggerSource": "TokenGeneration_HostedAuth",
        "region": "us-east-1",
        "userPoolId": "us-east-1_test",
        "userName": user_sub,
        "callerContext": {"awsSdkVersion": "3.0.0", "clientId": "test-client"},
        "request": {
            "userAttributes": {"sub": user_sub, "email": "test@example.com"},
            "groupConfiguration": {"groupsToOverride": groups or []},
            "scopes": ["openid", "profile"],
        },
        "response": {},
    }


def _create_users_table():
    """Create the mocked DynamoDB Users table (and the Teams table pre-token reads)."""
    _ensure_teams_table()
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=USERS_TABLE_NAME,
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


def _create_permissions_table():
    """Create the mocked DynamoDB Permissions table."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=PERMISSIONS_TABLE_NAME,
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


def _seed_active_tenant(table, user_sub: str, tenant_id: str, *, member: bool = True) -> None:
    """Seed an active tenant record in DynamoDB.

    A pointer is honoured only while the user is still a member of that tenant,
    so by default this also seeds the membership row. ``member=False`` seeds a
    stale pointer (left behind after the user was removed).
    """
    if member:
        _seed_membership(table, user_sub, tenant_id)
    table.put_item(
        Item={
            "PK": f"USER#{user_sub}",
            "SK": "ACTIVE_TENANT",
            "entityType": "ACTIVE_TENANT",
            "userId": user_sub,
            "tenantId": tenant_id,
            "updatedAt": "2024-01-01T00:00:00+00:00",
        }
    )


def _seed_membership(
    table, user_sub: str, tenant_id: str, role: str = "viewer", status: str | None = None
) -> None:
    """Seed a tenant-membership record (mirrors MeRepository.add_membership).

    Stores the tenant id under snake_case ``tenant_id`` — the format the pre-token
    handler's sole-membership fallback reads.
    """
    table.put_item(
        Item={
            "PK": f"USER#{user_sub}",
            "SK": f"MEMBERSHIP#TENANT#{tenant_id}",
            "GSI1PK": f"TENANT#{tenant_id}",
            "GSI1SK": f"MEMBER#{user_sub}",
            "entity_type": "TENANT_MEMBERSHIP",
            "user_id": user_sub,
            "tenant_id": tenant_id,
            "role": role,
            "joined_at": "2024-01-01T00:00:00+00:00",
            # No status means active (rows written before the status field).
            **({"status": status} if status else {}),
        }
    )


def _seed_resolved_permissions(
    table, tenant_id: str, team_name: str, permissions: list[str]
) -> None:
    """Seed a RESOLVED_PERMISSIONS record in the Permissions table."""
    table.put_item(
        Item={
            "PK": f"TENANT#{tenant_id}#TEAM#{team_name}",
            "SK": "RESOLVED_PERMISSIONS",
            "type": "RESOLVED_PERMISSIONS",
            "tenantId": tenant_id,
            "teamName": team_name,
            "permissions": permissions,
        }
    )


def _get_handler():
    """Import handler fresh, resetting the lazy-loaded tables."""
    import auth.pre_token_gen.handler as mod

    mod._dynamodb_client = None
    return mod.handler


# ---------------------------------------------------------------------------
# V2 Response Format Structure
# ---------------------------------------------------------------------------


class TestV2ResponseFormat:
    """Verify the handler returns a proper V2 response structure."""

    @mock_aws
    def test_response_has_claims_and_scope_override_details(self):
        """Response must contain the top-level claimsAndScopeOverrideDetails key."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=["Viewers"]), MagicMock())

        assert "claimsAndScopeOverrideDetails" in result["response"]

    @mock_aws
    def test_response_has_access_token_generation(self):
        """Response must include accessTokenGeneration section."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=["Viewers"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]

        assert "accessTokenGeneration" in override

    @mock_aws
    def test_response_has_id_token_generation(self):
        """Response must include idTokenGeneration section."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=["Viewers"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]

        assert "idTokenGeneration" in override

    @mock_aws
    def test_access_token_has_scope_fields(self):
        """accessTokenGeneration must include scopesToAdd and scopesToSuppress."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=["Viewers"]), MagicMock())
        access = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"]

        assert "scopesToAdd" in access
        assert "scopesToSuppress" in access
        assert isinstance(access["scopesToAdd"], list)
        assert isinstance(access["scopesToSuppress"], list)

    @mock_aws
    def test_response_has_group_override_details(self):
        """Response must include groupOverrideDetails section."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=["Viewers"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]

        assert "groupOverrideDetails" in override
        assert override["groupOverrideDetails"]["groupsToOverride"] is None


# ---------------------------------------------------------------------------
# No custom:role Claim
# ---------------------------------------------------------------------------


class TestNoRoleClaim:
    """Verify the handler does NOT set custom:role claim."""

    @mock_aws
    def test_no_role_claim_with_groups(self):
        """custom:role must NOT appear in claims even with groups."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=["Admins", "Editors"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert "custom:role" not in claims

    @mock_aws
    def test_no_role_claim_without_groups(self):
        """custom:role must NOT appear in claims with no groups."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=[]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert "custom:role" not in claims


# ---------------------------------------------------------------------------
# Claim Injection — Only tenant_id and permissions
# ---------------------------------------------------------------------------


class TestClaimInjection:
    """Verify claims are injected into both access and ID tokens."""

    @mock_aws
    def test_tenant_id_in_access_token(self):
        """custom:tenant_id must appear in accessTokenGeneration claims."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(table, USER_SUB, "t-myorg")

        result = _get_handler()(_build_event(groups=[]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert claims["custom:tenant_id"] == "t-myorg"

    @mock_aws
    def test_tenant_id_in_id_token(self):
        """custom:tenant_id must appear in idTokenGeneration claims."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(table, USER_SUB, "t-myorg")

        result = _get_handler()(_build_event(groups=[]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["idTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert claims["custom:tenant_id"] == "t-myorg"

    @mock_aws
    def test_permissions_only_in_access_token(self):
        """custom:permissions must be in the access token but NOT the ID token."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")
        _seed_resolved_permissions(perms_table, "t-abc", "TeamA", ["assets:read", "teams:list"])

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]
        access_claims = override["accessTokenGeneration"]["claimsToAddOrOverride"]
        id_claims = override["idTokenGeneration"]["claimsToAddOrOverride"]

        # Both tokens carry tenant context; only the access token carries permissions.
        assert access_claims["custom:tenant_id"] == "t-abc"
        assert id_claims["custom:tenant_id"] == "t-abc"
        assert "custom:permissions" in access_claims
        assert "custom:permissions" not in id_claims

    @mock_aws
    def test_only_tenant_id_teams_and_permissions_claims(self):
        """Only custom:tenant_id, custom:teams, and custom:permissions should be set."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")
        _seed_resolved_permissions(perms_table, "t-abc", "TeamA", ["assets:read"])

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        # `email` is the deliberate exception: an informational (never an
        # authority) claim so downstream attribution surfaces can show a
        # human-readable actor instead of a raw sub.
        allowed_keys = {"custom:tenant_id", "custom:teams", "custom:permissions", "email"}
        assert set(claims.keys()) <= allowed_keys

    @mock_aws
    def test_teams_only_in_access_token(self):
        """custom:teams must be in the access token but NOT the ID token."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=["Editors", "Marketing"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]
        access_claims = override["accessTokenGeneration"]["claimsToAddOrOverride"]
        id_claims = override["idTokenGeneration"]["claimsToAddOrOverride"]

        assert "custom:teams" in access_claims
        assert "custom:teams" not in id_claims

    @mock_aws
    def test_teams_are_sorted_and_comma_joined(self):
        """custom:teams equals the sorted, comma-joined groupsToOverride."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=["Marketing", "Editors"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert claims["custom:teams"] == "Editors,Marketing"

    @mock_aws
    def test_no_groups_means_no_teams_claim(self):
        """With no team groups, custom:teams is not set."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=[]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert "custom:teams" not in claims


# ---------------------------------------------------------------------------
# Permission Resolution
# ---------------------------------------------------------------------------


class TestPermissionResolution:
    """Verify team permissions are resolved from RESOLVED_PERMISSIONS records."""

    @mock_aws
    def test_single_team_permissions(self):
        """Permissions from a single team are encoded in the claim."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")
        _seed_resolved_permissions(perms_table, "t-abc", "TeamA", ["assets:read", "teams:list"])

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert claims["custom:permissions"] == "assets:read,teams:list"

    @mock_aws
    def test_multiple_teams_union_permissions(self):
        """Permissions from multiple teams are unioned and sorted."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")
        _seed_resolved_permissions(perms_table, "t-abc", "TeamA", ["assets:read", "teams:list"])
        _seed_resolved_permissions(perms_table, "t-abc", "TeamB", ["assets:create", "assets:read"])

        result = _get_handler()(_build_event(groups=["TeamA", "TeamB"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert claims["custom:permissions"] == "assets:create,assets:read,teams:list"

    @mock_aws
    def test_no_resolved_permissions_means_no_claim(self):
        """If no RESOLVED_PERMISSIONS exist, custom:permissions is not set."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert "custom:permissions" not in claims

    @mock_aws
    def test_permissions_are_sorted(self):
        """Permissions must be sorted alphabetically."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")
        _seed_resolved_permissions(
            perms_table, "t-abc", "TeamA", ["teams:list", "assets:read", "assets:create"]
        )

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        perms = claims["custom:permissions"].split(",")
        assert perms == sorted(perms)

    @mock_aws
    def test_permissions_are_deduplicated(self):
        """Duplicate permissions across teams are deduplicated."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")
        _seed_resolved_permissions(perms_table, "t-abc", "TeamA", ["assets:read"])
        _seed_resolved_permissions(perms_table, "t-abc", "TeamB", ["assets:read"])

        result = _get_handler()(_build_event(groups=["TeamA", "TeamB"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert claims["custom:permissions"] == "assets:read"

    @mock_aws
    def test_no_groups_means_no_permissions(self):
        """With no team groups, custom:permissions is not set."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=[]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert "custom:permissions" not in claims


# ---------------------------------------------------------------------------
# Size Guard
# ---------------------------------------------------------------------------


class TestSizeGuard:
    """Verify the 2048-byte size guard on encoded permissions."""

    @mock_aws
    def test_permissions_within_limit_succeed(self):
        """Permissions within 2048 bytes should succeed."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")
        _seed_resolved_permissions(perms_table, "t-abc", "TeamA", ["assets:read", "teams:list"])

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert "custom:permissions" in claims

    @mock_aws
    def test_permissions_exceeding_limit_truncates_not_raises(self):
        """Non-collapsible permissions over 2048 bytes are truncated, not raised."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")

        # 150 distinct resource:action scopes — no wildcard collapse possible.
        large_perms = [f"resource{i:04d}:action{i:04d}" for i in range(150)]
        _seed_resolved_permissions(perms_table, "t-abc", "TeamA", large_perms)

        # Must NOT raise — fail-closed truncation instead.
        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert "custom:permissions" in claims
        assert len(claims["custom:permissions"].encode("utf-8")) <= 2048

    @mock_aws
    def test_wildcard_collapse_keeps_claim_small(self):
        """A 'has everything' permission set collapses to *:* (not enumerated)."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")
        # *:* dominates the rest -> collapses to just *:*.
        _seed_resolved_permissions(
            perms_table, "t-abc", "TeamA", ["*:*", "assets:read", "teams:list", "collections:*"]
        )

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert claims["custom:permissions"] == "*:*"

    @mock_aws
    def test_vertical_wildcard_collapse(self):
        """`*:read` absorbs per-resource reads (action/vertical axis)."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")
        _seed_resolved_permissions(
            perms_table, "t-abc", "TeamA", ["*:read", "assets:read", "teams:read", "assets:create"]
        )

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        # assets:read and teams:read are absorbed by *:read; assets:create remains.
        assert claims["custom:permissions"] == "*:read,assets:create"


# ---------------------------------------------------------------------------
# No Tenant Fabrication
# ---------------------------------------------------------------------------


class TestNoTenantFabrication:
    """Verify a user with no ACTIVE_TENANT record gets NO fabricated tenant.

    The pre-token path never fabricates a membership or falls back to
    ``default``. A tenant-less user yields no tenant/teams/permissions claims;
    no records are written to DynamoDB; the response is still a well-formed V2
    envelope (the edge authorizer then routes them to the no-tenant lobby).
    """

    @mock_aws
    def test_no_active_tenant_emits_no_tenant_claims(self):
        """No ACTIVE_TENANT → no custom:tenant_id/teams/permissions claims."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        _create_users_table()
        _create_permissions_table()

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]
        access_claims = override["accessTokenGeneration"]["claimsToAddOrOverride"]
        id_claims = override["idTokenGeneration"]["claimsToAddOrOverride"]

        assert "custom:tenant_id" not in access_claims
        assert "custom:teams" not in access_claims
        assert "custom:permissions" not in access_claims
        assert "custom:tenant_id" not in id_claims

    @mock_aws
    def test_no_records_written_to_dynamodb(self):
        """No membership or active-tenant record is written for a tenant-less user."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()

        _get_handler()(_build_event(groups=[]), MagicMock())

        active = table.get_item(Key={"PK": f"USER#{USER_SUB}", "SK": "ACTIVE_TENANT"})
        membership = table.get_item(
            Key={"PK": f"USER#{USER_SUB}", "SK": "MEMBERSHIP#TENANT#default"}
        )
        assert active.get("Item") is None
        assert membership.get("Item") is None

    @mock_aws
    def test_response_is_well_formed_v2_envelope(self):
        """Even with no tenant, the response is a valid V2 envelope."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        _create_users_table()
        _create_permissions_table()

        result = _get_handler()(_build_event(groups=[]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]

        assert "accessTokenGeneration" in override
        assert "idTokenGeneration" in override
        assert "groupOverrideDetails" in override
        # A tenant-less (lobby) user gets NO tenancy/authority claims. `email`
        # is identity attribution, not authority — it is emitted regardless.
        assert override["accessTokenGeneration"]["claimsToAddOrOverride"] == {
            "email": "test@example.com"
        }


# ---------------------------------------------------------------------------
# Fail-Closed on Unexpected Read Errors
# ---------------------------------------------------------------------------


class TestFailClosed:
    """Verify unexpected read faults fail closed (raise); absence does not."""

    @mock_aws
    def test_users_table_read_fault_raises(self):
        """A Users-table GetItem fault must propagate so token issuance fails closed."""
        import auth.pre_token_gen.handler as mod

        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        _create_users_table()
        _create_permissions_table()

        # Force the Users table read to raise, through the one shared client.
        broken_client = MagicMock()
        broken_client.get_item.side_effect = RuntimeError("DynamoDB unavailable")
        mod._dynamodb_client = broken_client

        import pytest as _pytest

        with _pytest.raises(RuntimeError):
            mod.handler(_build_event(groups=[]), MagicMock())

    @mock_aws
    def test_absent_active_tenant_does_not_raise(self):
        """An absent ACTIVE_TENANT item returns None without raising."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        _create_users_table()
        _create_permissions_table()

        # Must not raise — legitimate tenant-less state.
        result = _get_handler()(_build_event(groups=[]), MagicMock())
        access_claims = result["response"]["claimsAndScopeOverrideDetails"][
            "accessTokenGeneration"
        ]["claimsToAddOrOverride"]
        assert "custom:tenant_id" not in access_claims


# ---------------------------------------------------------------------------
# Existing Active Tenant Preservation
# ---------------------------------------------------------------------------


class TestExistingTenantPreservation:
    """Verify existing active tenant is preserved and not overwritten."""

    @mock_aws
    def test_existing_tenant_is_used(self):
        """Handler must use the existing active tenant, not 'default'."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(table, USER_SUB, "t-existing")

        result = _get_handler()(_build_event(groups=[]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert claims["custom:tenant_id"] == "t-existing"

    @mock_aws
    def test_existing_tenant_record_not_modified(self):
        """The DynamoDB active tenant record must not be changed."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(table, USER_SUB, "t-existing")

        _get_handler()(_build_event(groups=[]), MagicMock())

        resp = table.get_item(Key={"PK": f"USER#{USER_SUB}", "SK": "ACTIVE_TENANT"})
        item = resp["Item"]
        assert item["tenantId"] == "t-existing"
        assert item["updatedAt"] == "2024-01-01T00:00:00+00:00"

    @mock_aws
    def test_no_membership_created_for_existing_user(self):
        """No default membership should be created when active tenant exists."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(table, USER_SUB, "t-existing")

        _get_handler()(_build_event(groups=[]), MagicMock())

        resp = table.get_item(Key={"PK": f"USER#{USER_SUB}", "SK": "MEMBERSHIP#TENANT#default"})
        assert resp.get("Item") is None


# ---------------------------------------------------------------------------
# Fail-Closed on the Permissions-Read Path
# ---------------------------------------------------------------------------


class TestPermissionsReadFailClosed:
    """Verify a BatchGetItem fault on the permissions path fails closed (raises).

    requires the permission-resolution read to propagate infrastructure
    faults (fail-closed — never mint an under-scoped token silently), while an
    empty result set legitimately yields no permissions claim. This complements
    ``TestFailClosed`` (which covers the Users-table read) — without it, the
    permissions read half of AC #3 was verified only by inspection.
    """

    @mock_aws
    def test_batch_get_item_fault_propagates(self):
        """A BatchGetItem fault must propagate so token issuance fails closed."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")

        # The permissions path calls boto3.client("dynamodb").batch_get_item
        # directly (handler.py:208). Force that low-level call to fault.
        broken_client = MagicMock()
        broken_client.batch_get_item.side_effect = RuntimeError("DynamoDB unavailable")

        handler = _get_handler()
        with patch("boto3.client", return_value=broken_client):
            with pytest.raises(RuntimeError):
                handler(_build_event(groups=["TeamA"]), MagicMock())

    @mock_aws
    def test_empty_permissions_result_does_not_raise(self):
        """An empty RESOLVED_PERMISSIONS result yields no claim, without raising."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")

        # Team has a group but no RESOLVED_PERMISSIONS record — legitimate empty
        # set, not a fault. Must not raise; simply emits no permissions claim.
        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert "custom:permissions" not in claims
        # teams claim is still emitted (source is the group list, not the read).
        assert claims["custom:teams"] == "TeamA"


# ---------------------------------------------------------------------------
# Claim Schema Conformance
# ---------------------------------------------------------------------------


class TestClaimSchemaConformance:
    """Verify claims conform to the documented v2 claim contract (AC #2).

    The canonical v2 surface is exactly three claims. Beyond the existing
    ``custom:role`` guard, v2 must NOT emit ``custom:user-permission-set``
    (superseded) or ``custom:idp_source`` (federation), and
    ``custom:permissions`` entries must be ``resource:action`` capability
    strings.
    """

    @mock_aws
    def test_no_superseded_or_out_of_scope_claims(self):
        """custom:user-permission-set and custom:idp_source must NOT be emitted."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")
        _seed_resolved_permissions(perms_table, "t-abc", "TeamA", ["assets:read"])

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]
        access_claims = override["accessTokenGeneration"]["claimsToAddOrOverride"]
        id_claims = override["idTokenGeneration"]["claimsToAddOrOverride"]

        for forbidden in ("custom:user-permission-set", "custom:idp_source", "custom:role"):
            assert forbidden not in access_claims
            assert forbidden not in id_claims

    @mock_aws
    def test_permissions_entries_are_resource_action_strings(self):
        """Every custom:permissions entry is a resource:action capability string."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")
        _seed_resolved_permissions(
            perms_table, "t-abc", "TeamA", ["assets:read", "collections:create", "teams:list"]
        )

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        entries = claims["custom:permissions"].split(",")
        for entry in entries:
            # Exactly one ':' separating a non-empty resource from a non-empty action.
            resource, sep, action = entry.partition(":")
            assert sep == ":", f"entry {entry!r} is not resource:action"
            assert resource and action, f"entry {entry!r} has empty resource or action"

    @mock_aws
    def test_tenant_id_is_single_string_in_both_tokens(self):
        """custom:tenant_id is a single string present in BOTH access and ID tokens."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]
        access_tenant = override["accessTokenGeneration"]["claimsToAddOrOverride"][
            "custom:tenant_id"
        ]
        id_tenant = override["idTokenGeneration"]["claimsToAddOrOverride"]["custom:tenant_id"]

        assert isinstance(access_tenant, str)
        assert isinstance(id_tenant, str)
        assert access_tenant == id_tenant == "t-abc"


# ---------------------------------------------------------------------------
# Current-Membership Coherence
# ---------------------------------------------------------------------------


class TestCurrentMembershipCoherence:
    """Verify permissions reflect ONLY the user's current teams (AC #1).

    AC #1 requires claims reflect the user's current membership and grants —
    never fabricated or defaulted. Permissions must be the union of exactly the
    teams the user belongs to; a team the user is NOT in must not leak its
    scopes into the token.
    """

    @mock_aws
    def test_permissions_exclude_teams_user_is_not_in(self):
        """Scopes from a team absent from groupsToOverride must NOT appear."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")
        # User is in TeamA only; TeamSecret exists in the tenant but is not theirs.
        _seed_resolved_permissions(perms_table, "t-abc", "TeamA", ["assets:read"])
        _seed_resolved_permissions(perms_table, "t-abc", "TeamSecret", ["assets:delete"])

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert claims["custom:permissions"] == "assets:read"
        assert "assets:delete" not in claims["custom:permissions"]
        assert claims["custom:teams"] == "TeamA"

    @mock_aws
    def test_teams_and_permissions_derive_from_same_group_set(self):
        """custom:teams and custom:permissions stay coherent (same group source)."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")
        _seed_resolved_permissions(perms_table, "t-abc", "Editors", ["assets:read"])
        _seed_resolved_permissions(perms_table, "t-abc", "Marketing", ["collections:read"])

        result = _get_handler()(_build_event(groups=["Editors", "Marketing"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        # Every team named in custom:teams contributed to the permission union.
        assert claims["custom:teams"] == "Editors,Marketing"
        assert claims["custom:permissions"] == "assets:read,collections:read"


# ---------------------------------------------------------------------------
# Sole-Membership Auto-Bind
# ---------------------------------------------------------------------------


class TestSoleMembershipAutoBind:
    """Verify the pre-token path binds a single-tenant user's sole membership.

    AC #2: a user who belongs to exactly one tenant and has no
    ACTIVE_TENANT pointer is auto-bound to that existing membership for the
    token. AC #3: a multi-tenant user with no pointer is NOT bucketed into an
    arbitrary tenant (no claim emitted → picker/lobby). Binding is in-memory
    only — no ACTIVE_TENANT record is written (the Lambda stays read-only).
    """

    @mock_aws
    def test_single_membership_auto_bound_in_both_tokens(self):
        """One membership, no pointer → custom:tenant_id == that tenant, both tokens."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_membership(users_table, USER_SUB, "t-alpha")
        # Team scopes for t-alpha so teams/permissions resolve for the bound tenant.
        _seed_resolved_permissions(perms_table, "t-alpha", "TeamA", ["assets:read"])

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]
        access_claims = override["accessTokenGeneration"]["claimsToAddOrOverride"]
        id_claims = override["idTokenGeneration"]["claimsToAddOrOverride"]

        assert access_claims["custom:tenant_id"] == "t-alpha"
        assert id_claims["custom:tenant_id"] == "t-alpha"
        # Teams/permissions resolve for the auto-bound tenant.
        assert access_claims["custom:teams"] == "TeamA"
        assert access_claims["custom:permissions"] == "assets:read"

    @mock_aws
    def test_single_membership_bind_writes_nothing(self):
        """Auto-bind is in-memory: no ACTIVE_TENANT record is written."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_membership(users_table, USER_SUB, "t-alpha")

        _get_handler()(_build_event(groups=[]), MagicMock())

        # No ACTIVE_TENANT pointer persisted by the login-critical read-only Lambda.
        active = users_table.get_item(Key={"PK": f"USER#{USER_SUB}", "SK": "ACTIVE_TENANT"})
        assert active.get("Item") is None
        # The sole membership is untouched (never a default fabricated).
        default = users_table.get_item(
            Key={"PK": f"USER#{USER_SUB}", "SK": "MEMBERSHIP#TENANT#default"}
        )
        assert default.get("Item") is None

    @mock_aws
    def test_zero_membership_emits_no_tenant_and_no_default(self):
        """No memberships, no pointer → no custom:tenant_id; 'default' never fabricated."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]
        access_claims = override["accessTokenGeneration"]["claimsToAddOrOverride"]
        id_claims = override["idTokenGeneration"]["claimsToAddOrOverride"]

        assert "custom:tenant_id" not in access_claims
        assert "custom:tenant_id" not in id_claims
        assert "custom:teams" not in access_claims
        assert "custom:permissions" not in access_claims
        # Nothing written; no 'default' membership or pointer fabricated.
        active = users_table.get_item(Key={"PK": f"USER#{USER_SUB}", "SK": "ACTIVE_TENANT"})
        default = users_table.get_item(
            Key={"PK": f"USER#{USER_SUB}", "SK": "MEMBERSHIP#TENANT#default"}
        )
        assert active.get("Item") is None
        assert default.get("Item") is None

    @mock_aws
    def test_multi_membership_no_pointer_does_not_bind(self):
        """Two memberships, no pointer → no custom:tenant_id (picker/lobby, not a guess)."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_membership(users_table, USER_SUB, "t-alpha")
        _seed_membership(users_table, USER_SUB, "t-beta")

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]
        access_claims = override["accessTokenGeneration"]["claimsToAddOrOverride"]
        id_claims = override["idTokenGeneration"]["claimsToAddOrOverride"]

        assert "custom:tenant_id" not in access_claims
        assert "custom:tenant_id" not in id_claims
        assert "custom:teams" not in access_claims
        assert "custom:permissions" not in access_claims

    @mock_aws
    def test_multi_membership_with_pointer_binds_pointer_only(self):
        """Two memberships + ACTIVE_TENANT → t-beta; teams/permissions scoped to t-beta only."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_membership(users_table, USER_SUB, "t-alpha")
        _seed_membership(users_table, USER_SUB, "t-beta")
        _seed_active_tenant(users_table, USER_SUB, "t-beta")
        # Same team name exists in both tenants with different scopes; only the
        # active tenant's scopes must appear (no cross-tenant union).
        _seed_resolved_permissions(perms_table, "t-alpha", "TeamA", ["assets:delete"])
        _seed_resolved_permissions(perms_table, "t-beta", "TeamA", ["assets:read"])

        result = _get_handler()(_build_event(groups=["TeamA"]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert claims["custom:tenant_id"] == "t-beta"
        # Scoped to t-beta only — t-alpha's assets:delete must not leak in.
        assert claims["custom:permissions"] == "assets:read"
        assert "assets:delete" not in claims["custom:permissions"]

    @mock_aws
    def test_existing_pointer_wins_over_another_membership(self):
        """A pointer to a tenant the user belongs to wins over their other memberships."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_membership(users_table, USER_SUB, "t-member")
        _seed_active_tenant(users_table, USER_SUB, "t-pointer")

        result = _get_handler()(_build_event(groups=[]), MagicMock())
        claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert claims["custom:tenant_id"] == "t-pointer"

    @mock_aws
    def test_stale_pointer_falls_back_to_the_sole_membership(self):
        """A pointer left behind after removal must not keep the old tenant in the token.

        Member removal clears the pointer best-effort only; if that delete is
        lost, the user would otherwise keep minting tokens for a tenant they no
        longer belong to.
        """
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_membership(users_table, USER_SUB, "t-member")
        _seed_active_tenant(users_table, USER_SUB, "t-removed", member=False)
        _seed_resolved_permissions(perms_table, "t-removed", "Editors", ["assets:delete"])
        _seed_resolved_permissions(perms_table, "t-member", "Editors", ["assets:read"])

        result = _get_handler()(_build_event(groups=["Editors"]), MagicMock())
        access = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]
        id_claims = result["response"]["claimsAndScopeOverrideDetails"]["idTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert access["custom:tenant_id"] == "t-member"
        assert id_claims["custom:tenant_id"] == "t-member"
        assert access["custom:permissions"] == "assets:read"

    @mock_aws
    def test_stale_pointer_with_no_other_membership_emits_no_tenant(self):
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-removed", member=False)
        _seed_resolved_permissions(perms_table, "t-removed", "Editors", ["assets:delete"])

        result = _get_handler()(_build_event(groups=["Editors"]), MagicMock())
        access = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        assert "custom:tenant_id" not in access
        assert "custom:permissions" not in access
        assert "custom:teams" not in access
        # The static attribute must not leak into the ID token either: the SPA
        # reads the active tenant from it.
        id_gen = result["response"]["claimsAndScopeOverrideDetails"]["idTokenGeneration"]
        assert "custom:tenant_id" not in id_gen["claimsToAddOrOverride"]
        assert id_gen["claimsToSuppress"] == ["custom:tenant_id"]

    @mock_aws
    def test_a_resolved_tenant_is_not_suppressed(self):
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-live")

        result = _get_handler()(_build_event(groups=[]), MagicMock())
        id_gen = result["response"]["claimsAndScopeOverrideDetails"]["idTokenGeneration"]
        assert id_gen["claimsToAddOrOverride"]["custom:tenant_id"] == "t-live"
        assert id_gen["claimsToSuppress"] == []

    @mock_aws
    def test_pointer_present_does_not_query_memberships(self):
        """When a pointer exists, the sole-membership Query is not run at all."""
        import auth.pre_token_gen.handler as mod

        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-pointer")

        # Spy on the module-level helper to ensure the fallback is skipped.
        with patch.object(mod, "_get_sole_membership") as spy:
            _get_handler()(_build_event(groups=[]), MagicMock())
            spy.assert_not_called()

    @mock_aws
    def test_membership_query_fault_fails_closed(self):
        """A membership Query fault must propagate so token issuance fails closed."""
        import auth.pre_token_gen.handler as mod

        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        _create_users_table()
        _create_permissions_table()

        # Force the Users-table Query to raise while GetItem (the pointer read)
        # legitimately returns no item — both through the one shared client.
        broken_client = MagicMock()
        broken_client.get_item.return_value = {}  # no ACTIVE_TENANT pointer
        broken_client.query.side_effect = RuntimeError("DynamoDB unavailable")
        mod._dynamodb_client = broken_client

        with pytest.raises(RuntimeError):
            mod.handler(_build_event(groups=[]), MagicMock())

    @mock_aws
    def test_empty_membership_result_does_not_raise(self):
        """An empty membership result is legitimate absence — returns None, no raise."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        _create_users_table()
        _create_permissions_table()

        # No pointer, no memberships — must not raise.
        result = _get_handler()(_build_event(groups=[]), MagicMock())
        access_claims = result["response"]["claimsAndScopeOverrideDetails"][
            "accessTokenGeneration"
        ]["claimsToAddOrOverride"]
        assert "custom:tenant_id" not in access_claims

    @mock_aws
    def test_sole_membership_stored_as_camelcase_tenant_id_binds(self):
        """A membership item that stores the tenant under camelCase ``tenantId`` binds.

        ``_get_sole_membership`` reads ``item.get("tenant_id") or item.get("tenantId")``
        (handler.py) to tolerate either spelling. Every other test seeds snake_case
        ``tenant_id``; this locks the camelCase fallback branch so a membership
        writer that used the API/JSON spelling still auto-binds (AC #2) rather than
        silently stranding the user in the lobby.
        """
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        # Seed a membership WITHOUT snake_case tenant_id — only camelCase tenantId.
        users_table.put_item(
            Item={
                "PK": f"USER#{USER_SUB}",
                "SK": "MEMBERSHIP#TENANT#t-camel",
                "entity_type": "TENANT_MEMBERSHIP",
                "user_id": USER_SUB,
                "tenantId": "t-camel",
                "role": "viewer",
            }
        )

        result = _get_handler()(_build_event(groups=[]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]
        access_claims = override["accessTokenGeneration"]["claimsToAddOrOverride"]
        id_claims = override["idTokenGeneration"]["claimsToAddOrOverride"]

        assert access_claims["custom:tenant_id"] == "t-camel"
        assert id_claims["custom:tenant_id"] == "t-camel"

    @mock_aws
    def test_non_membership_records_under_pk_do_not_count(self):
        """One membership + unrelated USER# records → still auto-binds the sole tenant.

        The sole-membership Query keys on ``SK begins_with MEMBERSHIP#TENANT#``, so
        other per-user records (profile rows, preferences, etc.) sharing the same
        ``USER#{sub}`` partition must NOT be miscounted toward the "exactly one vs
        two-or-more" decision. Without this, an unrelated sibling record could push
        the count to ``>=2`` and wrongly send a single-tenant user to the picker.
        """
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_membership(users_table, USER_SUB, "t-solo")
        # Unrelated records under the same PK that must be excluded by the SK prefix.
        users_table.put_item(
            Item={"PK": f"USER#{USER_SUB}", "SK": "PROFILE", "displayName": "Test User"}
        )
        users_table.put_item(Item={"PK": f"USER#{USER_SUB}", "SK": "PREFERENCES", "theme": "dark"})

        result = _get_handler()(_build_event(groups=[]), MagicMock())
        access_claims = result["response"]["claimsAndScopeOverrideDetails"][
            "accessTokenGeneration"
        ]["claimsToAddOrOverride"]

        assert access_claims["custom:tenant_id"] == "t-solo"


# ---------------------------------------------------------------------------
# Bootstrapped Platform Admin — end-to-end claim chain
# ---------------------------------------------------------------------------


def _seed_active_tenant_snake_case(table, user_sub: str, tenant_id: str) -> None:
    """Seed an ACTIVE_TENANT pointer in the exact snake_case shape the deploy-time
        bootstrap seed writes (UsersServiceStack._seed_initial_user_tenant, post
    ) — i.e. what MeRepository.set_active_tenant persists.

        Distinct from ``_seed_active_tenant`` (legacy camelCase) so this test locks the
        real bootstrap shape, not the coincidence the camelCase seed used to rely on.
        The bootstrap seed writes the membership row alongside, so this does too.
    """
    _seed_membership(table, user_sub, tenant_id)
    table.put_item(
        Item={
            "PK": f"USER#{user_sub}",
            "SK": "ACTIVE_TENANT",
            "entity_type": "ACTIVE_TENANT",
            "user_id": user_sub,
            "tenant_id": tenant_id,
            "updated_at": "2024-01-01T00:00:00+00:00",
        }
    )


class TestBootstrappedPlatformAdminClaimChain:
    """AC #4 — the seeded first admin's ACCESS token carries platform claims.

    This is the load-bearing regression lock for the bootstrap claim chain:
      InitialUserStack adds the user to the ``PlatformAdministrators`` Cognito group
      → Cognito passes it in ``groupsToOverride``
      → the pre-token Lambda writes ``custom:teams`` (access token)
      → and reads ``TENANT#default#TEAM#PlatformAdministrators / RESOLVED_PERMISSIONS``
        (seeded by ``seed_permission_sets`` with ``platform.*:*``)
      → normalizes and writes ``custom:permissions`` (access token).
    ``custom:tenant_id=default`` comes from the seeded snake_case ACTIVE_TENANT
    pointer (must keep ``_get_active_tenant`` resolving it).
    """

    @mock_aws
    def test_seeded_admin_access_token_carries_platform_scoped_claims(self):
        """The bootstrapped admin's access token carries the full platform claim set."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()

        # Bootstrap seed: snake_case ACTIVE_TENANT pointer on the default tenant.
        _seed_active_tenant_snake_case(users_table, USER_SUB, "default")
        # Bootstrap seed: the tenant-administrators RESOLVED_PERMISSIONS the
        # seed_permission_sets custom resource writes for the PlatformAdministrators
        # team on the default tenant — carrying BOTH tenant-wide and platform scopes.
        _seed_resolved_permissions(
            perms_table, "default", "PlatformAdministrators", ["*:*", "platform.*:*"]
        )

        result = _get_handler()(_build_event(groups=["PlatformAdministrators"]), MagicMock())
        access_claims = result["response"]["claimsAndScopeOverrideDetails"][
            "accessTokenGeneration"
        ]["claimsToAddOrOverride"]

        # (a) active tenant resolves to default (snake_case pointer read).
        assert access_claims["custom:tenant_id"] == "default"
        # (b) the PlatformAdministrators team is present in custom:teams.
        assert "PlatformAdministrators" in access_claims["custom:teams"].split(",")
        # (c) custom:permissions carries platform.*:* after normalization. The
        #     platform carve-out means tenant-wide *:* does NOT absorb platform.*,
        #     so both survive as distinct scopes.
        perms = access_claims["custom:permissions"].split(",")
        assert "platform.*:*" in perms
        assert "*:*" in perms

    @mock_aws
    def test_seeded_admin_platform_claims_absent_from_id_token(self):
        """teams/permissions stay access-token-only for the seeded admin (1.2/1.3 contract)."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        perms_table = _create_permissions_table()
        _seed_active_tenant_snake_case(users_table, USER_SUB, "default")
        _seed_resolved_permissions(
            perms_table, "default", "PlatformAdministrators", ["*:*", "platform.*:*"]
        )

        result = _get_handler()(_build_event(groups=["PlatformAdministrators"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]
        id_claims = override["idTokenGeneration"]["claimsToAddOrOverride"]

        # Tenant context is fine in the ID token; teams/permissions are NOT.
        assert id_claims["custom:tenant_id"] == "default"
        assert "custom:teams" not in id_claims
        assert "custom:permissions" not in id_claims


# ---------------------------------------------------------------------------
# Federated-user claim-shape regression
# ---------------------------------------------------------------------------


class TestFederatedUserClaimShapeUnchanged:
    """A federated user's claims come out of the EXISTING team-resolution chain.

    Once JIT has made a federated user's membership + team-group
    memberships exist, the pre-token Lambda produces the SAME 3-claim shape with
    ZERO federation-specific code. These tests lock that: a federated event (one
    carrying request.userAttributes.identities) is treated identically to a native
    user with the same membership + groups, and the presence of federation
    provenance / IdP-asserted claims never changes the output.

    Validates: the standard claim contract via the existing Lambda, and that
    custom:permissions is never sourced from an IdP claim.
    """

    def _federated_event(self, groups, extra_attrs=None):
        event = _build_event(groups=groups)
        event["triggerSource"] = "TokenGeneration_HostedAuth"
        attrs = event["request"]["userAttributes"]
        attrs["identities"] = (
            '[{"providerName": "okta-corp", "providerType": "SAML", "userId": "jane"}]'
        )
        attrs["custom:idp_source"] = "okta-corp"
        if extra_attrs:
            attrs.update(extra_attrs)
        return event

    @mock_aws
    def test_federated_user_gets_standard_claim_contract(self):
        """Validates: a federated user resolves the standard 3 claims."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users = _create_users_table()
        perms = _create_permissions_table()
        # JIT wrote the membership; a team-group exists with resolved permissions.
        _seed_membership(users, USER_SUB, "acme", role="viewer")
        _seed_resolved_permissions(perms, "acme", "eng-team", ["assets:read", "assets:create"])

        result = _get_handler()(self._federated_event(groups=["eng-team"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]
        access = override["accessTokenGeneration"]["claimsToAddOrOverride"]
        id_claims = override["idTokenGeneration"]["claimsToAddOrOverride"]

        # custom:tenant_id resolved from the sole membership (auto-bind), both tokens.
        assert access["custom:tenant_id"] == "acme"
        assert id_claims["custom:tenant_id"] == "acme"
        # teams + permissions access-token-only, from the existing chain.
        assert access["custom:teams"] == "eng-team"
        assert "assets:read" in access["custom:permissions"]
        assert "custom:teams" not in id_claims
        assert "custom:permissions" not in id_claims

    @mock_aws
    def test_idp_asserted_permission_claim_ignored_by_pre_token(self):
        """Validates: an IdP-asserted permission claim changes nothing."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users = _create_users_table()
        perms = _create_permissions_table()
        _seed_membership(users, USER_SUB, "acme", role="viewer")
        _seed_resolved_permissions(perms, "acme", "eng-team", ["assets:read"])

        # The event carries a hostile IdP-asserted permission/role claim.
        event = self._federated_event(
            groups=["eng-team"],
            extra_attrs={"custom:permissions": "*:*", "roles": "PlatformAdmin"},
        )
        result = _get_handler()(event, MagicMock())
        access = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]

        # Permissions come ONLY from the team-resolution chain, never the IdP claim.
        assert access["custom:permissions"] == "assets:read"
        assert access["custom:permissions"] != "*:*"

    @mock_aws
    def test_idp_source_never_emitted_as_claim_by_pre_token(self):
        """Validates: pre-token never emits custom:idp_source.

        Provenance is stamped by the JIT Lambda as a user attribute; the pre-token
        Lambda must not surface it as a token claim (it is not authz-relevant).
        """
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users = _create_users_table()
        _create_permissions_table()
        _seed_membership(users, USER_SUB, "acme", role="viewer")

        result = _get_handler()(self._federated_event(groups=["eng-team"]), MagicMock())
        override = result["response"]["claimsAndScopeOverrideDetails"]
        access = override["accessTokenGeneration"]["claimsToAddOrOverride"]
        id_claims = override["idTokenGeneration"]["claimsToAddOrOverride"]

        assert "custom:idp_source" not in access
        assert "custom:idp_source" not in id_claims


# ---------------------------------------------------------------------------
# Actor attribution: `email` in the ACCESS token (informational, never authority)
# ---------------------------------------------------------------------------


class TestEmailClaim:
    """Access tokens carry `email` for downstream attribution surfaces.

    The authorizer's JWT strategy → context `email` → middleware `ctx.email`
    chain was fully plumbed but permanently empty because access tokens carry
    no email claim by default — so history/audit surfaces could only show raw
    subs. The pre-token Lambda now emits it from Cognito user attributes.
    """

    @mock_aws
    def test_email_added_to_access_token(self):
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=[]), MagicMock())
        access = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]
        assert access["email"] == "test@example.com"

    @mock_aws
    def test_missing_email_attribute_emits_no_claim(self):
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")

        event = _build_event(groups=[])
        del event["request"]["userAttributes"]["email"]
        result = _get_handler()(event, MagicMock())
        access = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]
        assert "email" not in access

    @mock_aws
    def test_display_name_added_to_access_token(self):
        """The Activity log names people, not addresses: the access token carries ``name``."""
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")

        event = _build_event(groups=[])
        event["request"]["userAttributes"].update({"given_name": "Ann", "family_name": "Smith"})
        result = _get_handler()(event, MagicMock())
        access = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]
        assert access["name"] == "Ann Smith"

    @mock_aws
    def test_no_name_attributes_emits_no_name_claim(self):
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users_table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(users_table, USER_SUB, "t-abc")

        result = _get_handler()(_build_event(groups=[]), MagicMock())
        access = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
            "claimsToAddOrOverride"
        ]
        assert "name" not in access


# ---------------------------------------------------------------------------
# Only an ACTIVE membership earns tenant claims
# ---------------------------------------------------------------------------


def _claims(groups: list[str] | None = None) -> dict:
    result = _get_handler()(_build_event(groups=groups or []), MagicMock())
    return result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
        "claimsToAddOrOverride"
    ]


class TestMembershipStatus:
    """Suspended, invited and removing members get no tenant claims."""

    def _setup(self):
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        table = _create_users_table()
        _create_permissions_table()
        return table

    def _point_at(self, table, tenant_id: str) -> None:
        table.put_item(
            Item={"PK": f"USER#{USER_SUB}", "SK": "ACTIVE_TENANT", "tenant_id": tenant_id}
        )

    @mock_aws
    @pytest.mark.parametrize("status", ["suspended", "invited", "removing"])
    def test_pointer_to_a_non_active_membership_is_ignored(self, status):
        table = self._setup()
        _seed_membership(table, USER_SUB, "t-abc", status=status)
        self._point_at(table, "t-abc")
        assert "custom:tenant_id" not in _claims()

    @mock_aws
    def test_pointer_to_an_active_membership_is_honoured(self):
        table = self._setup()
        _seed_membership(table, USER_SUB, "t-abc", status="active")
        self._point_at(table, "t-abc")
        assert _claims()["custom:tenant_id"] == "t-abc"

    @mock_aws
    def test_membership_without_status_counts_as_active(self):
        table = self._setup()
        _seed_membership(table, USER_SUB, "t-abc")
        self._point_at(table, "t-abc")
        assert _claims()["custom:tenant_id"] == "t-abc"

    @mock_aws
    def test_sole_suspended_membership_is_not_auto_bound(self):
        table = self._setup()
        _seed_membership(table, USER_SUB, "t-abc", status="suspended")
        assert "custom:tenant_id" not in _claims()

    @mock_aws
    def test_auto_binds_the_one_active_membership_among_suspended_ones(self):
        """One active + one suspended is a single choice, not the tenant picker."""
        table = self._setup()
        _seed_membership(table, USER_SUB, "t-off", status="suspended")
        _seed_membership(table, USER_SUB, "t-on", status="active")
        assert _claims()["custom:tenant_id"] == "t-on"

    @mock_aws
    def test_two_active_memberships_go_to_the_picker(self):
        table = self._setup()
        _seed_membership(table, USER_SUB, "t-a")
        _seed_membership(table, USER_SUB, "t-b", status="active")
        assert "custom:tenant_id" not in _claims()


# ---------------------------------------------------------------------------
# The membership role is the baseline permission set
# ---------------------------------------------------------------------------


def _seed_role_rows(perms_table, tenant_id: str) -> None:
    for role, scopes in (
        ("viewer", ["assets:read"]),
        ("editor", ["assets:read", "assets:write"]),
        ("admin", ["*:*"]),
    ):
        perms_table.put_item(
            Item={
                "PK": f"TENANT#{tenant_id}#ROLE#{role}",
                "SK": "RESOLVED_PERMISSIONS",
                "permissions": scopes,
            }
        )


class TestRoleBaseline:
    def _setup(self, role: str, status: str | None = None):
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
        users = _create_users_table()
        perms = _create_permissions_table()
        _seed_role_rows(perms, "t-abc")
        _seed_membership(users, USER_SUB, "t-abc", role=role, status=status)
        users.put_item(Item={"PK": f"USER#{USER_SUB}", "SK": "ACTIVE_TENANT", "tenant_id": "t-abc"})
        return perms

    @mock_aws
    @pytest.mark.parametrize(
        ("role", "expected"),
        [
            ("viewer", {"assets:read"}),
            ("editor", {"assets:read", "assets:write"}),
            ("admin", {"*:*"}),
        ],
    )
    def test_role_grants_its_set(self, role, expected):
        self._setup(role)
        assert set(_claims()["custom:permissions"].split(",")) == expected

    @mock_aws
    def test_role_none_grants_nothing(self):
        self._setup("none")
        claims = _claims()
        assert claims["custom:tenant_id"] == "t-abc"
        assert "custom:permissions" not in claims

    @mock_aws
    def test_role_adds_to_team_and_direct_grants(self):
        perms = self._setup("viewer")
        _seed_resolved_permissions(perms, "t-abc", "team_x", ["collections:write"])
        perms.put_item(
            Item={
                "PK": f"TENANT#t-abc#USER#{USER_SUB}",
                "SK": "RESOLVED_PERMISSIONS",
                "permissions": ["reviews:create"],
            }
        )
        scopes = set(_claims(groups=["team_x"])["custom:permissions"].split(","))
        assert scopes == {"assets:read", "collections:write", "reviews:create"}

    @mock_aws
    def test_suspended_member_gets_no_role_scopes(self):
        self._setup("admin", status="suspended")
        claims = _claims()
        assert "custom:permissions" not in claims
        assert "custom:tenant_id" not in claims

    @mock_aws
    def test_another_tenants_role_rows_are_not_used(self):
        perms = self._setup("viewer")
        _seed_role_rows(perms, "t-other")
        perms.put_item(
            Item={
                "PK": "TENANT#t-other#ROLE#viewer",
                "SK": "RESOLVED_PERMISSIONS",
                "permissions": ["*:*"],
            }
        )
        assert _claims()["custom:permissions"] == "assets:read"


def test_pre_token_role_list_matches_the_shared_mapping():
    """Pre-token is a standalone Lambda; its role list must match the source of truth."""
    import auth.pre_token_gen.handler as mod
    from shared_utilities.system_permission_sets import ROLE_PERMISSION_SETS

    assert set(mod._ROLES_WITH_SETS) == set(ROLE_PERMISSION_SETS)
