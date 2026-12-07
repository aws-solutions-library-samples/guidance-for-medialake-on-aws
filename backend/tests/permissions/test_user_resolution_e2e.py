"""AC #1 end-to-end: a user-direct assignment reaches ``custom:permissions``.

Drives the **real** components — no re-implemented resolver, no re-implemented
union:

  1. The real ``PermissionsRepository`` (moto DynamoDB) persists a permission
     set and a USER principal assignment.
  2. The real resolution worker ``resolve_principal`` +
     ``compute_resolved_permissions`` materializes the user's
     ``TENANT#{t}#USER#{sub}`` / ``RESOLVED_PERMISSIONS`` item.
  3. The real ``pre_token_gen`` handler unions that item into the access
     token's ``custom:permissions`` claim — proving the assignment reaches the
     token on the next refresh, even when the user belongs to no team.

If any link in the chain were missing the assignment would silently never
reach the token (a completion lie), so this is the load-bearing AC #1 test.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
from unittest.mock import MagicMock

import boto3
from moto import mock_aws

TENANT = "tenant-e2e"
USER_SUB = "11111111-2222-3333-4444-555555555555"
PERMISSIONS_TABLE_NAME = "test-permissions-e2e"
USERS_TABLE_NAME = "test-users-e2e"

# parents[2] is the backend/ package root (backend/tests/permissions/<file>).
_BACKEND_ROOT = pathlib.Path(__file__).resolve().parents[2]
_WORKER_HANDLER = _BACKEND_ROOT / "src/permissions/workers/resolve_team_permissions/handler.py"


def _load_worker():
    """Load the resolution worker by file path (avoids handler.py name clashes)."""
    spec = importlib.util.spec_from_file_location("_e2e_worker_handler", _WORKER_HANDLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


def _build_pre_token_event(user_sub: str, groups: list[str] | None = None) -> dict:
    return {
        "version": "2",
        "triggerSource": "TokenGeneration_HostedAuth",
        "region": "us-east-1",
        "userPoolId": "us-east-1_test",
        "userName": user_sub,
        "request": {
            "userAttributes": {"sub": user_sub, "email": "e2e@example.com"},
            "groupConfiguration": {"groupsToOverride": groups or []},
            "scopes": ["openid"],
        },
        "response": {},
    }


def _get_pre_token_handler():
    import auth.pre_token_gen.handler as mod

    mod._users_table = None
    mod._permissions_table = None
    mod._dynamodb_resource = None
    return mod


@mock_aws
def test_user_assignment_resolves_into_custom_permissions():
    os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
    os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME

    _create_table(PERMISSIONS_TABLE_NAME)
    users_table = _create_table(USERS_TABLE_NAME)

    # The user's active tenant so the pre-token handler emits claims.
    users_table.put_item(
        Item={
            "PK": f"USER#{USER_SUB}",
            "SK": "ACTIVE_TENANT",
            "tenant_id": TENANT,
        }
    )
    # A pointer is honoured only with a matching membership row.
    users_table.put_item(
        Item={"PK": f"USER#{USER_SUB}", "SK": f"MEMBERSHIP#TENANT#{TENANT}", "tenant_id": TENANT}
    )

    # --- persist a permission set + a USER assignment (real repo)
    from permissions.domain.models import PermissionSet
    from permissions.infra.repositories import PermissionsRepository

    repo = PermissionsRepository(PERMISSIONS_TABLE_NAME)
    ps = PermissionSet(
        permission_set_id="ps-e2e",
        tenant_id=TENANT,
        name="Editors",
        description="",
        permissions={"assets:read": True, "collections:list": True},
    )
    repo.create_permission_set(ps)
    repo.assign_principal_permission_set(
        TENANT, "USER", USER_SUB, "ps-e2e", assigned_by="admin", assigned_at="2026-01-01T00:00:00Z"
    )

    # --- real worker materializes the USER resolved item
    worker = _load_worker()
    worker.PERMISSIONS_TABLE_NAME = PERMISSIONS_TABLE_NAME
    worker.resolve_principal(repo, TENANT, "USER", USER_SUB)

    # Sanity: the user's own RESOLVED_PERMISSIONS item now exists.
    resolved = repo.get_principal_resolved_permissions(TENANT, "USER", USER_SUB)
    assert resolved is not None
    assert set(resolved) == {"assets:read", "collections:list"}

    # --- real pre_token_gen unions it into custom:permissions
    # No team groups → this ONLY passes if the user-direct read is wired.
    mod = _get_pre_token_handler()
    result = mod.handler(_build_pre_token_event(USER_SUB, groups=[]), MagicMock())

    access_claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
        "claimsToAddOrOverride"
    ]
    assert "custom:permissions" in access_claims
    scopes = set(access_claims["custom:permissions"].split(","))
    assert {"assets:read", "collections:list"} <= scopes


@mock_aws
def test_user_and_team_permissions_are_unioned_in_the_token():
    """The token unions the user's DIRECT scopes with their TEAM scopes."""
    os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
    os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME

    _create_table(PERMISSIONS_TABLE_NAME)
    users_table = _create_table(USERS_TABLE_NAME)
    users_table.put_item(
        Item={"PK": f"USER#{USER_SUB}", "SK": "ACTIVE_TENANT", "tenant_id": TENANT}
    )
    # A pointer is honoured only with a matching membership row.
    users_table.put_item(
        Item={"PK": f"USER#{USER_SUB}", "SK": f"MEMBERSHIP#TENANT#{TENANT}", "tenant_id": TENANT}
    )

    from permissions.domain.models import PermissionSet
    from permissions.infra.repositories import PermissionsRepository

    repo = PermissionsRepository(PERMISSIONS_TABLE_NAME)

    # Direct user assignment → assets:read.
    ps_user = PermissionSet(
        permission_set_id="ps-user",
        tenant_id=TENANT,
        name="UserSet",
        description="",
        permissions={"assets:read": True},
    )
    repo.create_permission_set(ps_user)
    repo.assign_principal_permission_set(
        TENANT, "USER", USER_SUB, "ps-user", assigned_by="a", assigned_at="2026-01-01T00:00:00Z"
    )
    worker = _load_worker()
    worker.PERMISSIONS_TABLE_NAME = PERMISSIONS_TABLE_NAME
    worker.resolve_principal(repo, TENANT, "USER", USER_SUB)

    # Team assignment → collections:list, resolved onto the team item.
    ps_team = PermissionSet(
        permission_set_id="ps-team",
        tenant_id=TENANT,
        name="TeamSet",
        description="",
        permissions={"collections:list": True},
    )
    repo.create_permission_set(ps_team)
    repo.assign_principal_permission_set(
        TENANT, "TEAM", "Editors", "ps-team", assigned_by="a", assigned_at="2026-01-01T00:00:00Z"
    )
    worker.resolve_principal(repo, TENANT, "TEAM", "Editors")

    # The user is in the team: Teams' per-member row, which pre-token reads.
    os.environ["TEAMS_TABLE_NAME"] = "test-teams-user-e2e"
    _create_table("test-teams-user-e2e").put_item(
        Item={"PK": f"TENANT#{TENANT}#USER#{USER_SUB}", "SK": "TEAMS", "team_ids": {"Editors"}}
    )

    mod = _get_pre_token_handler()
    try:
        result = mod.handler(_build_pre_token_event(USER_SUB), MagicMock())
    finally:
        os.environ.pop("TEAMS_TABLE_NAME", None)
    access_claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
        "claimsToAddOrOverride"
    ]
    scopes = set(access_claims["custom:permissions"].split(","))
    # Union of the direct (assets:read) and team (collections:list) scopes.
    assert {"assets:read", "collections:list"} <= scopes


@mock_aws
def test_resolved_permissions_items_are_durable_no_ttl():
    """Worker-written RESOLVED_PERMISSIONS items must carry NO ttl attribute.

    Regression: the worker once stamped a 1-hour ``ttl``. DynamoDB collected
    the item after expiry and — since the pre-token Lambda has no recompute
    fallback — every token minted afterwards silently lost
    ``custom:permissions`` until the next unrelated permission event (observed
    live on a dev environment: a viewer's claims vanished ~1h after assignment). The
    resolved item is a durable event-driven projection, not a cache; the
    bootstrap seed already writes it TTL-less.
    """
    os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
    os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME

    table = _create_table(PERMISSIONS_TABLE_NAME)
    _create_table(USERS_TABLE_NAME)

    from permissions.domain.models import PermissionSet
    from permissions.infra.repositories import PermissionsRepository

    repo = PermissionsRepository(PERMISSIONS_TABLE_NAME)
    repo.create_permission_set(
        PermissionSet(
            permission_set_id="ps-ttl",
            tenant_id=TENANT,
            name="Viewers",
            description="",
            permissions={"connectors:read": True},
        )
    )
    repo.assign_principal_permission_set(
        TENANT, "USER", USER_SUB, "ps-ttl", assigned_by="admin", assigned_at="2026-01-01T00:00:00Z"
    )

    worker = _load_worker()
    worker.PERMISSIONS_TABLE_NAME = PERMISSIONS_TABLE_NAME
    worker.resolve_principal(repo, TENANT, "USER", USER_SUB)

    item = table.get_item(
        Key={"PK": f"TENANT#{TENANT}#USER#{USER_SUB}", "SK": "RESOLVED_PERMISSIONS"}
    )["Item"]
    assert "ttl" not in item, "resolved projection must be durable (no ttl attribute)"

    # The empty-assignment path must be TTL-less too.
    worker.resolve_principal(repo, TENANT, "USER", "no-assignments-user")
    empty_item = table.get_item(
        Key={"PK": f"TENANT#{TENANT}#USER#no-assignments-user", "SK": "RESOLVED_PERMISSIONS"}
    )["Item"]
    assert "ttl" not in empty_item
    assert empty_item["permissions"] == []
