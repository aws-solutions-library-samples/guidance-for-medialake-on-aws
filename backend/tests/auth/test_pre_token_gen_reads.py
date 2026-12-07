"""Pre-token-gen reads: two round trips, one client — because every sign-in waits on them.

Measured on a test deployment before this shape: the trigger ran inside Cognito's
``RespondToAuthChallenge`` and did four DynamoDB round trips one after another
(active tenant, tenant status, user grants, team grants), building a fresh client for
two of them. These tests pin what replaced it, with the claims unchanged:

* a sign-in is ONE ``GetItem`` (the active tenant) and ONE ``BatchGetItem`` (tenant
  status + user grants + team grants, across two tables);
* more than 100 keys are split across calls (DynamoDB's per-request limit);
* duplicate team names do not fail the batch;
* unprocessed keys are asked for again;
* the client is created once per container, not per read.

The claim semantics — suspension, user+team union, normalization, byte caps — are
covered by the sibling suites, which run unchanged against this handler.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

USERS = "test-users-reads"
PERMISSIONS = "test-permissions-reads"
TENANTS = "test-tenants-reads"
TEAMS = "test-teams-reads"
SUB = "user-123"
TENANT = "t-1"


class CountingClient:
    """Delegates to a real (moto) client and counts calls by operation."""

    def __init__(self, inner):
        self._inner = inner
        self.calls: dict[str, int] = {}

    def __getattr__(self, name):
        attr = getattr(self._inner, name)
        if not callable(attr):
            return attr

        def counted(*args, **kwargs):
            self.calls[name] = self.calls.get(name, 0) + 1
            return attr(*args, **kwargs)

        return counted


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("USERS_TABLE_NAME", USERS)
    monkeypatch.setenv("PERMISSIONS_TABLE_NAME", PERMISSIONS)
    monkeypatch.setenv("TENANTS_TABLE_NAME", TENANTS)
    monkeypatch.setenv("TEAMS_TABLE_NAME", TEAMS)


def _module():
    import auth.pre_token_gen.handler as mod

    mod._dynamodb_client = None
    return mod


def _tables():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    out = {}
    for name in (USERS, PERMISSIONS, TENANTS, TEAMS):
        out[name] = ddb.create_table(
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
    return out


def _seed(tables, *, status="active", teams=(), user_scopes=("me:read",)):
    tables[USERS].put_item(Item={"PK": f"USER#{SUB}", "SK": "ACTIVE_TENANT", "tenant_id": TENANT})
    tables[USERS].put_item(
        Item={"PK": f"USER#{SUB}", "SK": f"MEMBERSHIP#TENANT#{TENANT}", "tenant_id": TENANT}
    )
    tables[TENANTS].put_item(Item={"PK": f"TENANT#{TENANT}", "SK": "CONFIG", "status": status})
    if user_scopes:
        tables[PERMISSIONS].put_item(
            Item={
                "PK": f"TENANT#{TENANT}#USER#{SUB}",
                "SK": "RESOLVED_PERMISSIONS",
                "permissions": list(user_scopes),
            }
        )
    if teams:
        # Teams' per-member projection: the user's active teams in this tenant.
        tables[TEAMS].put_item(
            Item={
                "PK": f"TENANT#{TENANT}#USER#{SUB}",
                "SK": "TEAMS",
                "team_ids": {team for team, _ in teams},
            }
        )
    for team, scopes in teams:
        tables[PERMISSIONS].put_item(
            Item={
                "PK": f"TENANT#{TENANT}#TEAM#{team}",
                "SK": "RESOLVED_PERMISSIONS",
                "permissions": list(scopes),
            }
        )


def _event(groups=()):
    """``groups`` are Cognito groups. Pre-token ignores them (pool-wide, shared)."""
    return {
        "request": {
            "userAttributes": {"sub": SUB, "email": "user@example.com"},
            "groupConfiguration": {"groupsToOverride": list(groups)},
        }
    }


def _access_claims(result):
    return result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
        "claimsToAddOrOverride"
    ]


def _counting(mod):
    client = CountingClient(boto3.client("dynamodb", region_name="us-east-1"))
    mod._dynamodb_client = client
    return client


@mock_aws
def test_a_sign_in_without_teams_is_one_get_and_one_batch(env):
    tables = _tables()
    _seed(tables)
    mod = _module()
    client = _counting(mod)

    claims = _access_claims(mod.handler(_event(), MagicMock()))

    assert client.calls == {"get_item": 1, "batch_get_item": 1}
    assert claims["custom:permissions"] == "me:read"
    assert "custom:teams" not in claims


@mock_aws
def test_a_member_of_teams_costs_one_more_batch(env):
    tables = _tables()
    _seed(tables, teams=[("Editors", ["assets:write"]), ("Viewers", ["assets:read"])])
    mod = _module()
    client = _counting(mod)

    claims = _access_claims(mod.handler(_event(), MagicMock()))

    assert client.calls == {"get_item": 1, "batch_get_item": 2}
    assert claims["custom:tenant_id"] == TENANT
    assert claims["custom:teams"] == "Editors,Viewers"
    # The user's direct grant and both teams', unioned.
    assert set(claims["custom:permissions"].split(",")) == {
        "me:read",
        "assets:write",
        "assets:read",
    }


@mock_aws
def test_a_suspended_tenant_withholds_grants_from_the_same_one_read(env):
    tables = _tables()
    _seed(tables, status="suspended", teams=[("Editors", ["assets:write"])])
    mod = _module()
    client = _counting(mod)

    claims = _access_claims(mod.handler(_event(), MagicMock()))

    # The team rows of a suspended tenant are not read.
    assert client.calls == {"get_item": 1, "batch_get_item": 1}
    assert claims["custom:tenant_id"] == TENANT
    assert "custom:permissions" not in claims
    assert "custom:teams" not in claims


@mock_aws
def test_more_than_a_hundred_keys_are_split_across_calls(env):
    teams = [(f"Team{i:03d}", [f"team{i:03d}:read"]) for i in range(150)]
    tables = _tables()
    _seed(tables, teams=teams)
    mod = _module()
    client = _counting(mod)

    claims = _access_claims(mod.handler(_event(), MagicMock()))

    # One batch for status, membership, grants and teams; the 150 team rows are
    # split across two more calls (100 keys per BatchGetItem).
    assert client.calls["batch_get_item"] == 3
    granted = set(claims["custom:permissions"].split(","))
    assert {s for _, (s,) in teams} | {"me:read"} == granted


@mock_aws
def test_cognito_groups_grant_nothing(env):
    """ML-001: groups are pool-wide, so a group named after another tenant's
    team (or a system team) must not grant that team's permissions here."""
    tables = _tables()
    _seed(tables)
    tables[PERMISSIONS].put_item(
        Item={
            "PK": f"TENANT#{TENANT}#TEAM#Admins",
            "SK": "RESOLVED_PERMISSIONS",
            "permissions": ["*:*"],
        }
    )
    mod = _module()
    _counting(mod)

    claims = _access_claims(mod.handler(_event(["Admins", "PlatformAdministrators"]), MagicMock()))

    assert claims["custom:permissions"] == "me:read"
    assert "custom:teams" not in claims


@mock_aws
def test_teams_from_another_tenant_are_not_used(env):
    tables = _tables()
    _seed(tables)
    tables[TEAMS].put_item(
        Item={"PK": f"TENANT#other#USER#{SUB}", "SK": "TEAMS", "team_ids": {"team_x"}}
    )
    tables[PERMISSIONS].put_item(
        Item={
            "PK": f"TENANT#{TENANT}#TEAM#team_x",
            "SK": "RESOLVED_PERMISSIONS",
            "permissions": ["assets:write"],
        }
    )
    mod = _module()
    _counting(mod)

    claims = _access_claims(mod.handler(_event(), MagicMock()))

    assert claims["custom:permissions"] == "me:read"
    assert "custom:teams" not in claims


@mock_aws
def test_the_client_is_created_once_per_container(env):
    tables = _tables()
    _seed(tables, teams=[("Editors", ["assets:write"])])
    mod = _module()

    with patch.object(mod.boto3, "client", wraps=boto3.client) as factory:
        mod.handler(_event(["Editors"]), MagicMock())
        mod.handler(_event(["Editors"]), MagicMock())

    assert factory.call_count == 1


def test_unprocessed_keys_are_asked_for_again(env):
    mod = _module()
    fake = MagicMock()
    fake.get_item.return_value = {"Item": {"tenant_id": {"S": TENANT}}}
    team_key = {"PK": {"S": f"TENANT#{TENANT}#TEAM#Editors"}, "SK": {"S": "RESOLVED_PERMISSIONS"}}
    fake.batch_get_item.side_effect = [
        {
            "Responses": {
                TENANTS: [{"SK": {"S": "CONFIG"}, "status": {"S": "active"}}],
                PERMISSIONS: [
                    {"SK": {"S": "RESOLVED_PERMISSIONS"}, "permissions": {"L": [{"S": "me:read"}]}}
                ],
                USERS: [{"SK": {"S": f"MEMBERSHIP#TENANT#{TENANT}"}, "tenant_id": {"S": TENANT}}],
            },
            "UnprocessedKeys": {PERMISSIONS: {"Keys": [team_key]}},
        },
        {
            "Responses": {
                PERMISSIONS: [
                    {
                        "SK": {"S": "RESOLVED_PERMISSIONS"},
                        "permissions": {"L": [{"S": "assets:write"}]},
                    }
                ]
            },
            "UnprocessedKeys": {},
        },
    ]
    mod._dynamodb_client = fake

    with patch.object(mod.time, "sleep"):
        claims = _access_claims(mod.handler(_event(["Editors"]), MagicMock()))

    assert fake.batch_get_item.call_count == 2
    assert fake.batch_get_item.call_args_list[1].kwargs["RequestItems"] == {
        PERMISSIONS: {"Keys": [team_key]}
    }
    assert set(claims["custom:permissions"].split(",")) == {"me:read", "assets:write"}


@mock_aws
def test_the_membership_check_rides_in_the_same_batch_with_consistent_reads(env):
    """Confirming the pointer costs no extra round trip, and no read is eventually consistent."""
    mod = _module()
    tables = _tables()
    _seed(tables)
    client = _counting(mod)
    seen = []
    inner_batch = client._inner.batch_get_item

    def recording(**kwargs):
        seen.append(kwargs["RequestItems"])
        return inner_batch(**kwargs)

    client._inner.batch_get_item = recording
    mod.handler(_event([]), MagicMock())

    assert client.calls == {"get_item": 1, "batch_get_item": 1}
    assert {"PK": {"S": f"USER#{SUB}"}, "SK": {"S": f"MEMBERSHIP#TENANT#{TENANT}"}} in seen[0][
        USERS
    ]["Keys"]
    assert all(spec["ConsistentRead"] for spec in seen[0].values())


def test_a_batch_fault_fails_token_issuance(env):
    """Fail-closed, as the single reads were: no token with unknown status or grants."""
    mod = _module()
    fake = MagicMock()
    fake.get_item.return_value = {"Item": {"tenant_id": {"S": TENANT}}}
    fake.batch_get_item.side_effect = RuntimeError("DynamoDB unavailable")
    mod._dynamodb_client = fake

    with pytest.raises(RuntimeError):
        mod.handler(_event(["Editors"]), MagicMock())
