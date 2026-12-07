"""Property-based tests for V2 token generation (Properties 1 & 2).

V2 Token Generation Completeness — for any user authentication event
with a valid user sub and active tenant, the Pre_Token_Gen_Lambda response SHALL
contain ``claimsAndScopeOverrideDetails`` with both ``accessTokenGeneration`` and
``idTokenGeneration`` sections, and both sections SHALL contain ``custom:tenant_id``
set to the user's active tenant. No ``custom:role`` claim is set.

Active Tenant Preservation — for any user who already has an active
tenant record in DynamoDB, the Pre_Token_Gen_Lambda SHALL inject that existing
tenant_id into the token claims without modifying the active tenant record.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import boto3
from hypothesis import given, settings
from hypothesis import strategies as st
from moto import mock_aws

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# User sub: UUID-like strings
user_sub_strategy = st.from_regex(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    fullmatch=True,
)

# Tenant IDs: realistic tenant identifiers (non-empty)
tenant_id_strategy = st.from_regex(r"t-[a-z0-9]{4,16}", fullmatch=True)

# Team group names (Cognito groups representing teams)
team_group_strategy = st.lists(
    st.from_regex(r"[A-Z][a-zA-Z]{2,15}", fullmatch=True),
    min_size=0,
    max_size=5,
    unique=True,
)

USERS_TABLE_NAME = "test-users-table"
PERMISSIONS_TABLE_NAME = "test-permissions-table"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_cognito_event(user_sub: str, groups: list[str]) -> dict:
    """Build a Cognito V2_0 pre-token-generation trigger event."""
    return {
        "version": "2",
        "triggerSource": "TokenGeneration_HostedAuth",
        "region": "us-east-1",
        "userPoolId": "us-east-1_test",
        "userName": user_sub,
        "callerContext": {"awsSdkVersion": "3.0.0", "clientId": "test-client"},
        "request": {
            "userAttributes": {"sub": user_sub, "email": "test@example.com"},
            "groupConfiguration": {"groupsToOverride": groups},
            "scopes": ["openid", "profile"],
        },
        "response": {},
    }


def _create_users_table():
    """Create the mocked DynamoDB Users table."""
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


def _seed_active_tenant(table, user_sub: str, tenant_id: str) -> dict:
    """Seed an active tenant record (plus its membership) and return the pointer.

    A pointer is honoured only while the membership exists, so a valid pointer
    always comes with one.
    """
    _seed_membership(table, user_sub, tenant_id)
    item = {
        "PK": f"USER#{user_sub}",
        "SK": "ACTIVE_TENANT",
        "entityType": "ACTIVE_TENANT",
        "userId": user_sub,
        "tenantId": tenant_id,
        "updatedAt": "2024-01-01T00:00:00+00:00",
    }
    table.put_item(Item=item)
    return item


def _seed_membership(table, user_sub: str, tenant_id: str) -> None:
    """Seed a tenant-membership record (mirrors MeRepository.add_membership)."""
    table.put_item(
        Item={
            "PK": f"USER#{user_sub}",
            "SK": f"MEMBERSHIP#TENANT#{tenant_id}",
            "GSI1PK": f"TENANT#{tenant_id}",
            "GSI1SK": f"MEMBER#{user_sub}",
            "entity_type": "TENANT_MEMBERSHIP",
            "user_id": user_sub,
            "tenant_id": tenant_id,
            "role": "viewer",
            "joined_at": "2024-01-01T00:00:00+00:00",
        }
    )


def _get_handler():
    """Import handler fresh, resetting the lazy-loaded tables."""
    import auth.pre_token_gen.handler as mod

    # Reset the lazy-loaded tables so each test gets a fresh connection
    mod._dynamodb_client = None
    return mod.handler


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestV2TokenGenerationCompleteness:
    """V2 Token Generation Completeness.

    For any user authentication event with a valid user sub and active tenant,
    the response SHALL contain ``claimsAndScopeOverrideDetails`` with both
    ``accessTokenGeneration`` and ``idTokenGeneration`` sections, and both
    sections SHALL contain ``custom:tenant_id``. No ``custom:role`` is set.

    """

    @settings(max_examples=50, deadline=None)
    @given(
        user_sub=user_sub_strategy,
        tenant_id=tenant_id_strategy,
        groups=team_group_strategy,
    )
    @mock_aws
    def test_v2_response_contains_both_token_sections_with_correct_claims(
        self, user_sub, tenant_id, groups
    ):
        """

        For any valid user sub and active tenant, the handler returns a V2
        response with both accessTokenGeneration and idTokenGeneration
        sections containing custom:tenant_id. No custom:role is set.
        """
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME

        # Setup: create tables and seed active tenant
        table = _create_users_table()
        _create_permissions_table()
        _seed_active_tenant(table, user_sub, tenant_id)

        handler = _get_handler()
        event = _build_cognito_event(user_sub, groups)
        result = handler(event, MagicMock())

        # V2 response structure must exist
        response = result.get("response", {})
        override = response.get("claimsAndScopeOverrideDetails")
        assert override is not None, "Response missing claimsAndScopeOverrideDetails"

        # Both token generation sections must exist
        access_gen = override.get("accessTokenGeneration")
        id_gen = override.get("idTokenGeneration")
        assert access_gen is not None, "Response missing accessTokenGeneration"
        assert id_gen is not None, "Response missing idTokenGeneration"

        # Both sections must have claimsToAddOrOverride
        access_claims = access_gen.get("claimsToAddOrOverride", {})
        id_claims = id_gen.get("claimsToAddOrOverride", {})

        # custom:tenant_id must be present and match the active tenant
        assert access_claims.get("custom:tenant_id") == tenant_id, (
            f"accessTokenGeneration custom:tenant_id mismatch: "
            f"expected={tenant_id!r}, got={access_claims.get('custom:tenant_id')!r}"
        )
        assert id_claims.get("custom:tenant_id") == tenant_id, (
            f"idTokenGeneration custom:tenant_id mismatch: "
            f"expected={tenant_id!r}, got={id_claims.get('custom:tenant_id')!r}"
        )

        # custom:role must NOT be present (Req 6.7)
        assert "custom:role" not in access_claims, (
            f"custom:role should not be in access claims: {access_claims}"
        )
        assert "custom:role" not in id_claims, (
            f"custom:role should not be in id claims: {id_claims}"
        )

        # The ID token carries identity context ONLY (custom:tenant_id). Teams and
        # permissions are access-token-only (authorization reads them from the
        # access token), so the ID claims are exactly {custom:tenant_id: <tenant>}.
        assert id_claims == {"custom:tenant_id": tenant_id}, (
            f"idTokenGeneration must carry identity only: {id_claims}"
        )

        # The access token is a superset of the ID token; any extra keys beyond
        # tenant_id are teams/permissions (never role).
        assert id_claims.items() <= access_claims.items(), (
            "accessTokenGeneration must include all idTokenGeneration claims: "
            f"access={access_claims}, id={id_claims}"
        )
        assert set(access_claims.keys()) <= {
            "custom:tenant_id",
            "custom:teams",
            "custom:permissions",
            # Informational attribution claim (never an authority input) so
            # downstream surfaces can show a human-readable actor, not a sub.
            "email",
        }, f"access claims contain unexpected keys: {access_claims}"

        # accessTokenGeneration must also have scope fields
        assert "scopesToAdd" in access_gen, "accessTokenGeneration missing scopesToAdd"
        assert "scopesToSuppress" in access_gen, "accessTokenGeneration missing scopesToSuppress"

        # groupOverrideDetails must be present
        assert "groupOverrideDetails" in override, "Response missing groupOverrideDetails"


class TestActiveTenantPreservation:
    """Active Tenant Preservation.

    For any user who already has an active tenant record in DynamoDB, the
    Pre_Token_Gen_Lambda SHALL inject that existing tenant_id into the token
    claims without modifying the active tenant record.

    """

    @settings(max_examples=50, deadline=None)
    @given(
        user_sub=user_sub_strategy,
        tenant_id=tenant_id_strategy,
        groups=team_group_strategy,
    )
    @mock_aws
    def test_existing_active_tenant_preserved_without_modification(
        self, user_sub, tenant_id, groups
    ):
        """

        For any user with a pre-existing active tenant record, the handler
        injects that tenant_id into claims and does NOT modify the DynamoDB
        record (all attributes remain identical).
        """
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME

        # Setup: create tables and seed active tenant
        table = _create_users_table()
        _create_permissions_table()
        original_item = _seed_active_tenant(table, user_sub, tenant_id)

        handler = _get_handler()
        event = _build_cognito_event(user_sub, groups)
        result = handler(event, MagicMock())

        # Verify the tenant_id was injected into claims
        response = result.get("response", {})
        override = response.get("claimsAndScopeOverrideDetails", {})
        access_claims = override.get("accessTokenGeneration", {}).get("claimsToAddOrOverride", {})
        assert access_claims.get("custom:tenant_id") == tenant_id, (
            f"Handler did not inject existing tenant_id: "
            f"expected={tenant_id!r}, got={access_claims.get('custom:tenant_id')!r}"
        )

        # Verify the DynamoDB record was NOT modified
        db_response = table.get_item(Key={"PK": f"USER#{user_sub}", "SK": "ACTIVE_TENANT"})
        stored_item = db_response.get("Item")
        assert stored_item is not None, "Active tenant record was deleted"

        # Compare all original attributes — none should have changed
        for key, value in original_item.items():
            assert stored_item.get(key) == value, (
                f"Active tenant record attribute '{key}' was modified: "
                f"original={value!r}, current={stored_item.get(key)!r}"
            )

        # Ensure no extra attributes were added
        assert set(stored_item.keys()) == set(original_item.keys()), (
            f"Active tenant record has unexpected attributes: "
            f"original_keys={set(original_item.keys())}, "
            f"current_keys={set(stored_item.keys())}"
        )


class TestSoleMembershipBinding:
    """Sole-Membership Auto-Bind.

    For any user with **exactly one** membership and no ACTIVE_TENANT pointer,
    the token's ``custom:tenant_id`` equals that membership's tenant. For any
    user with **two or more** memberships and no pointer, no ``custom:tenant_id``
    is emitted (picker/lobby — never an arbitrary pick). The existing "at most
    one tenant id" and "no custom:role" invariants are preserved.

    Covers: tenant binding with no active-tenant pointer
    """

    @settings(max_examples=50, deadline=None)
    @given(
        user_sub=user_sub_strategy,
        tenant_id=tenant_id_strategy,
        groups=team_group_strategy,
    )
    @mock_aws
    def test_single_membership_no_pointer_binds_that_tenant(self, user_sub, tenant_id, groups):
        """Covers: a single membership binds that tenant

        Exactly one membership and no pointer → custom:tenant_id is that tenant
        in both tokens; at most one tenant id; no custom:role.
        """
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME

        table = _create_users_table()
        _create_permissions_table()
        _seed_membership(table, user_sub, tenant_id)

        handler = _get_handler()
        result = handler(_build_cognito_event(user_sub, groups), MagicMock())

        override = result["response"]["claimsAndScopeOverrideDetails"]
        access_claims = override["accessTokenGeneration"]["claimsToAddOrOverride"]
        id_claims = override["idTokenGeneration"]["claimsToAddOrOverride"]

        assert access_claims.get("custom:tenant_id") == tenant_id
        assert id_claims.get("custom:tenant_id") == tenant_id
        # Exactly one tenant id (a single string), never a union/list.
        assert isinstance(access_claims["custom:tenant_id"], str)
        assert "custom:role" not in access_claims
        assert "custom:role" not in id_claims

    @settings(max_examples=50, deadline=None)
    @given(
        user_sub=user_sub_strategy,
        tenant_ids=st.lists(tenant_id_strategy, min_size=2, max_size=6, unique=True),
        groups=team_group_strategy,
    )
    @mock_aws
    def test_multi_membership_no_pointer_emits_no_tenant(self, user_sub, tenant_ids, groups):
        """Covers: multiple memberships emit no tenant

        Two or more memberships and no pointer → no custom:tenant_id in either
        token (picker/lobby); no teams/permissions leak.
        """
        os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
        os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME

        table = _create_users_table()
        _create_permissions_table()
        for tid in tenant_ids:
            _seed_membership(table, user_sub, tid)

        handler = _get_handler()
        result = handler(_build_cognito_event(user_sub, groups), MagicMock())

        override = result["response"]["claimsAndScopeOverrideDetails"]
        access_claims = override["accessTokenGeneration"]["claimsToAddOrOverride"]
        id_claims = override["idTokenGeneration"]["claimsToAddOrOverride"]

        assert "custom:tenant_id" not in access_claims
        assert "custom:tenant_id" not in id_claims
        assert "custom:teams" not in access_claims
        assert "custom:permissions" not in access_claims
