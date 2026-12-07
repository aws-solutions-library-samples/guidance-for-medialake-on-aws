"""The token and the last-admin rule agree on who is a tenant admin.

Pre-token builds ``custom:permissions`` from resolved rows; the shared
tenant-admin directory (``shared_utilities.tenant_admins``) decides the
last-admin rule from sets and assignments. Pre-token is a standalone Lambda
without the shared layer, so the two are separate code. This pins them
together: for members who are admin by role, by team, by direct grant, or not
at all, ``*:*`` is in the token exactly when the directory lists them.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock

import boto3
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from moto import mock_aws

from shared_utilities.membership import MembershipStatus, MembershipStore
from shared_utilities.membership_types import MemberRole
from shared_utilities.system_permission_sets import (
    TENANT_ADMINISTRATORS_ID,
    seed_tenant_system_sets,
)
from shared_utilities.tenant_admins import TenantAdmins

T = "t-parity"
TABLES = {
    "USERS_TABLE_NAME": ("parity-users", ("GSI1",)),
    "PERMISSIONS_TABLE_NAME": ("parity-perms", ("GSI1", "GSI2")),
    "TEAMS_TABLE_NAME": ("parity-teams", ("GSI1",)),
    "TENANTS_TABLE_NAME": ("parity-tenants", ()),
}


def _create(ddb, name, gsis):
    attrs = [{"AttributeName": a, "AttributeType": "S"} for a in ("PK", "SK")]
    indexes = []
    for g in gsis:
        attrs += [{"AttributeName": f"{g}{k}", "AttributeType": "S"} for k in ("PK", "SK")]
        indexes.append(
            {
                "IndexName": g,
                "KeySchema": [
                    {"AttributeName": f"{g}PK", "KeyType": "HASH"},
                    {"AttributeName": f"{g}SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        )
    params = {
        "TableName": name,
        "KeySchema": [
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        "AttributeDefinitions": attrs,
        "BillingMode": "PAY_PER_REQUEST",
    }
    if indexes:
        params["GlobalSecondaryIndexes"] = indexes
    return ddb.create_table(**params)


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        t = {}
        for env, (name, gsis) in TABLES.items():
            monkeypatch.setenv(env, name)
            t[env] = _create(ddb, name, gsis)
        users, perms, teams = (
            t["USERS_TABLE_NAME"],
            t["PERMISSIONS_TABLE_NAME"],
            t["TEAMS_TABLE_NAME"],
        )
        t["TENANTS_TABLE_NAME"].put_item(
            Item={"PK": f"TENANT#{T}", "SK": "CONFIG", "status": "active"}
        )
        seed_tenant_system_sets(perms, T, is_default=False)
        store = MembershipStore(users)

        # by-role: the admin role.
        store.add("by-role", T, role=MemberRole.ADMIN)
        # by-team: role none, in a team holding the admin set.
        store.add("by-team", T, role=MemberRole.NONE)
        teams.put_item(Item={"PK": f"TENANT#{T}#TEAM#ops", "SK": "METADATA", "status": "active"})
        teams.put_item(Item={"PK": f"TENANT#{T}#TEAM#ops", "SK": "MEMBER#by-team"})
        teams.put_item(Item={"PK": f"TENANT#{T}#USER#by-team", "SK": "TEAMS", "team_ids": {"ops"}})
        _assign(perms, "TEAM", "ops", ["*:*"])
        # by-grant: a viewer with a direct grant of the admin set.
        store.add("by-grant", T, role=MemberRole.VIEWER)
        _assign(perms, "USER", "by-grant", ["*:*"])
        # not-admin: a plain editor.
        store.add("not-admin", T, role=MemberRole.EDITOR)
        # suspended-admin: admin role, suspended.
        store.add("suspended-admin", T, role=MemberRole.ADMIN)
        store.set_status(
            "suspended-admin", T, MembershipStatus.SUSPENDED, expected={MembershipStatus.ACTIVE}
        )
        yield TenantAdmins(users_table=users, permissions_table=perms, teams_table=teams)


def _assign(perms, principal_type, principal_id, resolved):
    """An assignment of the admin set plus the row the resolution worker writes."""
    pk = f"TENANT#{T}#{principal_type}#{principal_id}"
    perms.put_item(
        Item={
            "PK": pk,
            "SK": f"PS_ASSIGNMENT#{TENANT_ADMINISTRATORS_ID}",
            "GSI2PK": f"TENANT#{T}#PS#{TENANT_ADMINISTRATORS_ID}",
            "GSI2SK": f"{principal_type}#{principal_id}",
        }
    )
    perms.put_item(Item={"PK": pk, "SK": "RESOLVED_PERMISSIONS", "permissions": resolved})


def _token_has_wildcard(user: str) -> bool:
    import auth.pre_token_gen.handler as mod

    mod._dynamodb_client = None
    users = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLES["USERS_TABLE_NAME"][0])
    users.put_item(Item={"PK": f"USER#{user}", "SK": "ACTIVE_TENANT", "tenant_id": T})
    event = {"request": {"userAttributes": {"sub": user, "email": f"{user}@example.com"}}}
    claims = mod.handler(event, MagicMock())["response"]["claimsAndScopeOverrideDetails"][
        "accessTokenGeneration"
    ]["claimsToAddOrOverride"]
    return "*:*" in claims.get("custom:permissions", "").split(",")


def test_token_and_directory_agree(world):
    holders = world.holders(T)
    assert holders == {"by-role", "by-team", "by-grant"}
    for user in ("by-role", "by-team", "by-grant", "not-admin", "suspended-admin"):
        assert _token_has_wildcard(user) == (user in holders), user


# ---------------------------------------------------------------------------
# Property: the same agreement over generated tenants.
# ---------------------------------------------------------------------------

_ROLES = [MemberRole.ADMIN, MemberRole.EDITOR, MemberRole.VIEWER, MemberRole.NONE]
_STATUSES = [MembershipStatus.ACTIVE, MembershipStatus.SUSPENDED]
_TEAMS = ["red", "blue", "green"]

_member = st.fixed_dictionaries(
    {
        "role": st.sampled_from(_ROLES),
        "status": st.sampled_from(_STATUSES),
        "teams": st.sets(st.sampled_from(_TEAMS)),
        "direct_admin": st.booleans(),
    }
)
_tenant = st.fixed_dictionaries(
    {
        "members": st.lists(_member, min_size=1, max_size=4),
        # Per team: does it carry the admin set, and is it active (not soft-deleted)?
        "teams": st.fixed_dictionaries(
            {t: st.tuples(st.booleans(), st.booleans()) for t in _TEAMS}
        ),
    }
)


def _build(spec):
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    t = {env: _create(ddb, name, gsis) for env, (name, gsis) in TABLES.items()}
    users, perms, teams = (
        t["USERS_TABLE_NAME"],
        t["PERMISSIONS_TABLE_NAME"],
        t["TEAMS_TABLE_NAME"],
    )
    t["TENANTS_TABLE_NAME"].put_item(Item={"PK": f"TENANT#{T}", "SK": "CONFIG", "status": "active"})
    seed_tenant_system_sets(perms, T, is_default=False)
    for team, (is_admin_team, is_active_team) in spec["teams"].items():
        teams.put_item(
            Item={
                "PK": f"TENANT#{T}#TEAM#{team}",
                "SK": "METADATA",
                "status": "active" if is_active_team else "deleted",
            }
        )
        if is_admin_team:
            _assign(perms, "TEAM", team, ["*:*"])
    store = MembershipStore(users)
    names = []
    for i, m in enumerate(spec["members"]):
        user = f"u{i}"
        names.append(user)
        store.add(user, T, role=m["role"])
        if m["status"] != MembershipStatus.ACTIVE:
            store.set_status(user, T, m["status"], expected={MembershipStatus.ACTIVE})
        # The Teams projection drops soft-deleted teams, as Teams does on delete.
        live = {team for team in m["teams"] if spec["teams"][team][1]}
        for team in m["teams"]:
            teams.put_item(Item={"PK": f"TENANT#{T}#TEAM#{team}", "SK": f"MEMBER#{user}"})
        if live:
            teams.put_item(Item={"PK": f"TENANT#{T}#USER#{user}", "SK": "TEAMS", "team_ids": live})
        if m["direct_admin"]:
            _assign(perms, "USER", user, ["*:*"])
    return names, TenantAdmins(users_table=users, permissions_table=perms, teams_table=teams)


@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(spec=_tenant)
def test_token_and_directory_agree_for_any_tenant(spec, monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    for env, (name, _) in TABLES.items():
        monkeypatch.setenv(env, name)
    with mock_aws():
        names, directory = _build(spec)
        holders = directory.holders(T)
        for user in names:
            assert _token_has_wildcard(user) == (user in holders), (user, spec)


@pytest.fixture(autouse=True)
def _clean_env():
    yield
    for key in TABLES:
        os.environ.pop(key, None)
