"""Suspension propagation, real pre-token chain.

A tenant whose CONFIG status is not ``active`` (suspended / inactive) must have
its members' access revoked on their **next token refresh**: the pre-token
handler emits the identity claim (``custom:tenant_id``) but NO
``custom:permissions``, so the user holds zero scopes and every action in the
suspended tenant is denied fail-closed.

Drives the REAL ``pre_token_gen.handler`` against moto DynamoDB with a seeded
tenant CONFIG status row + the user's resolved permissions, proving:
  * active tenant → permissions ARE emitted (control / no regression);
  * suspended tenant → identity claim present, permissions ABSENT;
  * inactive tenant → same fail-closed revocation;
  * missing tenant CONFIG row → fail-closed (no permissions); a deleted tenant
    leaves exactly that state behind.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock

import boto3
from moto import mock_aws

USERS_TABLE_NAME = "test-users-susp"
PERMISSIONS_TABLE_NAME = "test-permissions-susp"
TENANTS_TABLE_NAME = "test-config-susp"
USER_SUB = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
TENANT = "tenant-suspendme"
TEAM = "Editors"


def _create_table(name: str):
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=name,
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


def _seed_active_tenant_pointer(users_table, tenant_id: str) -> None:
    users_table.put_item(
        Item={"PK": f"USER#{USER_SUB}", "SK": "ACTIVE_TENANT", "tenant_id": tenant_id}
    )
    users_table.put_item(
        Item={
            "PK": f"USER#{USER_SUB}",
            "SK": f"MEMBERSHIP#TENANT#{tenant_id}",
            "tenant_id": tenant_id,
            "role": "viewer",
        }
    )


def _seed_user_resolved(perms_table, tenant_id: str, scopes: list[str]) -> None:
    perms_table.put_item(
        Item={
            "PK": f"TENANT#{tenant_id}#USER#{USER_SUB}",
            "SK": "RESOLVED_PERMISSIONS",
            "type": "RESOLVED_PERMISSIONS",
            "tenant_id": tenant_id,
            "principal_type": "USER",
            "principal_id": USER_SUB,
            "permissions": scopes,
        }
    )


def _seed_tenant_status(tenants_table, tenant_id: str, status: str) -> None:
    tenants_table.put_item(
        Item={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG", "tenant_id": tenant_id, "status": status}
    )


def _event() -> dict:
    return {
        "version": "2",
        "triggerSource": "TokenGeneration_HostedAuth",
        "region": "us-east-1",
        "userPoolId": "us-east-1_test",
        "userName": USER_SUB,
        "request": {
            "userAttributes": {"sub": USER_SUB, "email": "u@example.com"},
            "groupConfiguration": {"groupsToOverride": []},
            "scopes": ["openid"],
        },
        "response": {},
    }


def _handler():
    import auth.pre_token_gen.handler as mod

    mod._dynamodb_client = None
    return mod.handler


def _setup(status: str):
    os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
    os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
    os.environ["TENANTS_TABLE_NAME"] = TENANTS_TABLE_NAME
    users = _create_table(USERS_TABLE_NAME)
    perms = _create_table(PERMISSIONS_TABLE_NAME)
    tenants = _create_table(TENANTS_TABLE_NAME)
    _seed_active_tenant_pointer(users, TENANT)
    _seed_user_resolved(perms, TENANT, ["assets:read", "collections:list"])
    if status is not None:
        _seed_tenant_status(tenants, TENANT, status)
    return _handler()


def _claims(result: dict) -> dict:
    return result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
        "claimsToAddOrOverride"
    ]


@mock_aws
def test_active_tenant_emits_permissions():
    """Control: an active tenant resolves permissions normally (no regression)."""
    handler = _setup("active")
    claims = _claims(handler(_event(), MagicMock()))
    assert claims.get("custom:tenant_id") == TENANT
    assert "custom:permissions" in claims
    assert {"assets:read", "collections:list"} <= set(claims["custom:permissions"].split(","))


@mock_aws
def test_suspended_tenant_revokes_permissions():
    """A suspended tenant → identity claim only, NO permissions."""
    handler = _setup("suspended")
    claims = _claims(handler(_event(), MagicMock()))
    assert claims.get("custom:tenant_id") == TENANT  # token still well-formed
    assert "custom:permissions" not in claims  # zero scopes → deny-all


@mock_aws
def test_inactive_tenant_revokes_permissions():
    """A deactivated (inactive) tenant is revoked the same way as suspended."""
    handler = _setup("inactive")
    claims = _claims(handler(_event(), MagicMock()))
    assert claims.get("custom:tenant_id") == TENANT
    assert "custom:permissions" not in claims


@mock_aws
def test_missing_tenant_config_withholds_permissions():
    """No CONFIG row → no permissions.

    Every provisioned tenant has a CONFIG row: the tenants service writes it on
    create, and the deploy-time seed writes it for ``default``. The row is gone
    only once the tenant has been deleted, and a deleted tenant's members must not
    keep minting grants from leftover permission rows.
    """
    handler = _setup(status=None)
    claims = _claims(handler(_event(), MagicMock()))
    assert claims.get("custom:tenant_id") == TENANT
    assert "custom:permissions" not in claims


@mock_aws
def test_reactivation_restores_permissions():
    """Control-reachability: flipping status back to active restores the grant
    (proves the gate is the status read, not an unrelated failure)."""
    os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
    os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
    os.environ["TENANTS_TABLE_NAME"] = TENANTS_TABLE_NAME
    users = _create_table(USERS_TABLE_NAME)
    perms = _create_table(PERMISSIONS_TABLE_NAME)
    tenants = _create_table(TENANTS_TABLE_NAME)
    _seed_active_tenant_pointer(users, TENANT)
    _seed_user_resolved(perms, TENANT, ["assets:read"])

    _seed_tenant_status(tenants, TENANT, "suspended")
    suspended = _claims(_handler()(_event(), MagicMock()))
    assert "custom:permissions" not in suspended

    _seed_tenant_status(tenants, TENANT, "active")  # reactivate (idempotent upsert)
    restored = _claims(_handler()(_event(), MagicMock()))
    assert "custom:permissions" in restored
    assert "assets:read" in restored["custom:permissions"].split(",")
