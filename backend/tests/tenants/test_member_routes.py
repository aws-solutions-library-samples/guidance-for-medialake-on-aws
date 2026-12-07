"""Tenant member routes: add, role, suspend, reactivate, remove (real chain on moto).

Drives the registered route handlers in ``routes.manage_members`` against a
moto users table through the real ``MemberRepository`` and ``MembershipStore``.
Only the caller's request context and ``publish_event`` are replaced.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, PropertyMock, patch

import boto3
import pytest
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src")
_tenants_api = str(Path(__file__).resolve().parents[2] / "src" / "tenants" / "api")
for _p in (_src, _tenants_api):
    if _p not in sys.path:
        sys.path.insert(0, _p)

TENANTS_TABLE = "test-members-tenants"
USERS_TABLE = "test-members-users"


def _table(name, *, gsi=False):
    params = {
        "TableName": name,
        "KeySchema": [
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        "AttributeDefinitions": [
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        "BillingMode": "PAY_PER_REQUEST",
    }
    if gsi:
        params["AttributeDefinitions"] += [
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ]
        params["GlobalSecondaryIndexes"] = [
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ]
    return boto3.resource("dynamodb", region_name="us-east-1").create_table(**params)


def _ctx(user_id="admin-1"):
    from shared_utilities.request_context import RequestContext

    return RequestContext(tenant_id="acme", user_id=user_id, request_id="r-1", permissions=["*:*"])


def _event(method, path, body=None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {"requestId": "r-1", "identity": {}, "stage": "test"},
    }


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "tenants")
    with mock_aws():
        tenants = _table(TENANTS_TABLE)
        _table(USERS_TABLE, gsi=True)
        tenants.put_item(
            Item={
                "PK": "TENANT#acme",
                "SK": "CONFIG",
                "entity_type": "TENANT",
                "tenant_id": "acme",
                "name": "Acme",
                "status": "active",
            }
        )
        import routes.manage_members as mm
        from handler import app
        from infra.repository import MemberRepository, TenantRepository

        mm.repository = TenantRepository(TENANTS_TABLE)
        mm.member_repository = MemberRepository(USERS_TABLE)
        events: list = []
        with patch.object(mm, "publish_event", side_effect=events.append):
            yield app, mm.member_repository, events


def _call(app, method, path, body=None, *, user="admin-1"):
    import routes.manage_members as mm

    with (
        patch.object(mm, "get_current_context", return_value=_ctx(user)),
        patch("shared_utilities.request_context.get_request_context", return_value=_ctx(user)),
    ):
        response = app.resolve(_event(method, path, body), {})
    body_str = response.get("body") or ""
    return response["statusCode"], (json.loads(body_str) if body_str else {})


def _payload(body):
    return body.get("data", body)


class TestAdd:
    def test_add_creates_an_active_membership_and_records_the_inviter(self, env):
        app, repo, events = env
        status, body = _call(
            app, "POST", "/tenants/acme/members", {"userId": "u-1", "role": "none"}
        )
        assert status == 201
        assert _payload(body)["status"] == "active" and _payload(body)["role"] == "none"
        assert repo.get_member("acme", "u-1").invited_by == "admin-1"
        assert type(events[-1]).__name__ == "MemberAdded"

    def test_duplicate_add_is_409_already_a_member(self, env):
        app, repo, _ = env
        repo.add_member("acme", "u-1")
        status, body = _call(app, "POST", "/tenants/acme/members", {"userId": "u-1"})
        assert status == 409
        assert body["error"]["code"] == "ALREADY_A_MEMBER"


@pytest.fixture
def pool(env, monkeypatch):
    """A moto user pool the tenants API reads the member's identity from."""
    cognito = boto3.client("cognito-idp", region_name="us-east-1")
    pool_id = cognito.create_user_pool(PoolName="members", UsernameAttributes=["email"])[
        "UserPool"
    ]["Id"]
    monkeypatch.setenv("COGNITO_USER_POOL_ID", pool_id)
    return cognito, pool_id


def _create_user(cognito, pool_id, username, email, **names):
    attrs = [{"Name": "email", "Value": email}] + [
        {"Name": k, "Value": v} for k, v in names.items()
    ]
    user = cognito.admin_create_user(UserPoolId=pool_id, Username=username, UserAttributes=attrs)
    return next(a["Value"] for a in user["User"]["Attributes"] if a["Name"] == "sub")


def _membership_row(user_id, tenant_id="acme"):
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(USERS_TABLE)
    key = {"PK": f"USER#{user_id}", "SK": f"MEMBERSHIP#TENANT#{tenant_id}"}
    return table.get_item(Key=key)["Item"]


def _listed_ids(tenant_id="acme"):
    """The users list's index query (rows with an email), with no read-repair.

    That is what a lagging GSI1 leaves the list with, so a row the add wrote
    must already carry the email for the user to be listed.
    """
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(USERS_TABLE)
    items = table.query(
        IndexName="GSI1",
        KeyConditionExpression=Key("GSI1PK").eq(f"TENANT#{tenant_id}")
        & Key("GSI1SK").begins_with("MEMBER#"),
        FilterExpression=Attr("email").exists(),
    )["Items"]
    return [i["user_id"] for i in items]


class TestAddWritesTheListRow:
    def test_add_writes_the_complete_list_row(self, env, pool):
        app, _, _ = env
        cognito, pool_id = pool
        sub = _create_user(cognito, pool_id, "ada@example.com", "ada@example.com", given_name="Ada")

        status, _ = _call(app, "POST", "/tenants/acme/members", {"userId": sub})

        assert status == 201
        row = _membership_row(sub)
        assert row["email"] == "ada@example.com"
        assert row["given_name"] == "Ada"
        assert row["enabled"] is True
        assert row["user_status"] == "FORCE_CHANGE_PASSWORD"
        assert row["created_at"]
        assert row["search_text"] == "ada ada@example.com"
        from shared_utilities.membership_projection import MIRROR_VERSION

        assert row["mirror_version"] == MIRROR_VERSION
        # Pending: no stamp, so the users list still re-reads it after sign-in.
        assert "identity_synced_at" not in row
        assert row["role"] == "viewer" and row["status"] == "active"
        assert _listed_ids() == [sub]

    def test_add_of_an_unknown_identity_still_adds_without_a_projection(self, env, pool):
        app, repo, _ = env

        status, _ = _call(app, "POST", "/tenants/acme/members", {"userId": "u-unknown"})

        assert status == 201
        assert "email" not in _membership_row("u-unknown")
        assert repo.get_member("acme", "u-unknown") is not None

    def test_add_when_cognito_fails_still_adds(self, env, pool):
        import infra.identity_directory as directory

        app, _, _ = env
        failing = MagicMock()
        failing.admin_get_user.side_effect = ClientError(
            {"Error": {"Code": "TooManyRequestsException", "Message": "slow down"}},
            "AdminGetUser",
        )
        with patch.object(
            directory.IdentityDirectory, "client", new_callable=PropertyMock, return_value=failing
        ):
            status, _ = _call(app, "POST", "/tenants/acme/members", {"userId": "u-1"})

        assert status == 201
        assert "email" not in _membership_row("u-1")

    def test_add_of_a_federated_user_is_found_by_sub(self, env, monkeypatch):
        app, _, _ = env
        cognito = boto3.client("cognito-idp", region_name="us-east-1")
        # No email alias: a federated user's username is ``{Provider}_{id}``.
        pool_id = cognito.create_user_pool(PoolName="federated")["UserPool"]["Id"]
        monkeypatch.setenv("COGNITO_USER_POOL_ID", pool_id)
        sub = _create_user(cognito, pool_id, "AcmeSSO_person", "person@example.com")

        status, _ = _call(app, "POST", "/tenants/acme/members", {"userId": sub})

        assert status == 201
        assert _membership_row(sub)["email"] == "person@example.com"
        assert _listed_ids() == [sub]

    def test_without_a_configured_pool_the_add_writes_no_projection(self, env, monkeypatch):
        app, _, _ = env
        monkeypatch.delenv("COGNITO_USER_POOL_ID", raising=False)

        status, _ = _call(app, "POST", "/tenants/acme/members", {"userId": "u-1"})

        assert status == 201
        assert "email" not in _membership_row("u-1")


class TestSuspendReactivate:
    def test_suspend_then_reactivate(self, env):
        app, repo, events = env
        repo.add_member("acme", "u-1")
        status, body = _call(app, "POST", "/tenants/acme/members/u-1/suspend")
        assert status == 200 and _payload(body)["status"] == "suspended"
        assert type(events[-1]).__name__ == "MemberSuspended"

        status, body = _call(app, "POST", "/tenants/acme/members/u-1/suspend")
        assert status == 409 and body["error"]["code"] == "MEMBERSHIP_NOT_ACTIVE"

        status, body = _call(app, "POST", "/tenants/acme/members/u-1/reactivate")
        assert status == 200 and _payload(body)["status"] == "active"
        assert type(events[-1]).__name__ == "MemberReactivated"

    def test_cannot_suspend_self_or_the_last_admin(self, env):
        app, repo, _ = env
        repo.add_member("acme", "admin-1", role="admin")
        status, body = _call(app, "POST", "/tenants/acme/members/admin-1/suspend")
        assert status == 409 and body["error"]["code"] == "SELF_TARGET"

        from domain.models import MembershipStatus

        repo.add_member("acme", "admin-2", role="admin")
        repo.set_member_status(
            "acme", "admin-1", MembershipStatus.SUSPENDED, expected={MembershipStatus.ACTIVE}
        )
        # admin-2 is now the only ACTIVE admin.
        status, body = _call(app, "POST", "/tenants/acme/members/admin-2/suspend", user="u-x")
        assert status == 409 and body["error"]["code"] == "CANNOT_REMOVE_LAST_ADMIN"

    def test_suspended_member_cannot_be_pointed_at(self, env):
        app, repo, _ = env
        repo.add_member("acme", "u-1")
        _call(app, "POST", "/tenants/acme/members/u-1/suspend")
        from shared_utilities.membership import MembershipNotActiveError

        with pytest.raises(MembershipNotActiveError):
            repo.set_active_tenant("u-1", "acme")

    def test_unknown_member_is_404(self, env):
        app, _, _ = env
        status, body = _call(app, "POST", "/tenants/acme/members/ghost/reactivate")
        assert status == 404 and body["error"]["code"] == "NOT_A_MEMBER"


class TestRemove:
    def test_remove_clears_the_pointer_and_records_the_actor(self, env):
        app, repo, events = env
        repo.add_member("acme", "u-1")
        repo.set_active_tenant("u-1", "acme")
        status, _ = _call(app, "DELETE", "/tenants/acme/members/u-1")
        assert status == 204
        assert repo.get_member("acme", "u-1") is None
        assert repo.get_active_tenant("u-1") is None
        assert events[-1].removed_by == "admin-1"


# ---------------------------------------------------------------------------
# Last-admin rule: admin counted from role, team and direct grant
# ---------------------------------------------------------------------------

PERMS_TABLE = "test-members-perms"
TEAMS_TABLE = "test-members-teams"


@pytest.fixture
def full_env(env):
    """``env`` plus the Permissions and Teams tables, so the route uses the real
    tenant-admin directory instead of the role-only fallback."""
    import routes.manage_members as mm

    from shared_utilities.system_permission_sets import seed_tenant_system_sets
    from shared_utilities.tenant_admins import TenantAdmins

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    perms = ddb.create_table(
        TableName=PERMS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": a, "AttributeType": "S"}
            for a in ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK")
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": g,
                "KeySchema": [
                    {"AttributeName": f"{g}PK", "KeyType": "HASH"},
                    {"AttributeName": f"{g}SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
            for g in ("GSI1", "GSI2")
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    teams = _table(TEAMS_TABLE)
    seed_tenant_system_sets(perms, "acme", is_default=False)
    admins = TenantAdmins(
        users_table=ddb.Table(USERS_TABLE), permissions_table=perms, teams_table=teams
    )
    app, repo, events = env
    with patch.object(mm, "tenant_admins_or_none", return_value=admins):
        yield app, repo, perms, teams


def _admin_by_team(perms, teams, user):
    teams.put_item(Item={"PK": "TENANT#acme#TEAM#ops", "SK": "METADATA", "status": "active"})
    teams.put_item(Item={"PK": "TENANT#acme#TEAM#ops", "SK": f"MEMBER#{user}"})
    perms.put_item(
        Item={
            "PK": "TENANT#acme#TEAM#ops",
            "SK": "PS_ASSIGNMENT#tenant-administrators",
            "GSI2PK": "TENANT#acme#PS#tenant-administrators",
            "GSI2SK": "TEAM#ops",
        }
    )


class TestLastAdminAnyRoute:
    def test_the_only_admin_cannot_be_demoted(self, full_env):
        app, repo, _, _ = full_env
        repo.add_member("acme", "a", role="admin")
        status, body = _call(
            app, "PATCH", "/tenants/acme/members/a/role", {"role": "viewer"}, user="u-x"
        )
        assert status == 409 and body["error"]["code"] == "CANNOT_REMOVE_LAST_ADMIN"

    def test_demoting_is_fine_when_admin_also_comes_from_a_team(self, full_env):
        app, repo, perms, teams = full_env
        repo.add_member("acme", "a", role="admin")
        _admin_by_team(perms, teams, "a")
        status, _ = _call(
            app, "PATCH", "/tenants/acme/members/a/role", {"role": "none"}, user="u-x"
        )
        assert status == 200

    def test_a_team_only_admin_cannot_be_removed_or_suspended(self, full_env):
        """Role "none", admin through a team: still the last admin."""
        app, repo, perms, teams = full_env
        repo.add_member("acme", "a", role="none")
        _admin_by_team(perms, teams, "a")
        status, body = _call(app, "DELETE", "/tenants/acme/members/a", user="u-x")
        assert status == 409 and body["error"]["code"] == "CANNOT_REMOVE_LAST_ADMIN"
        status, body = _call(app, "POST", "/tenants/acme/members/a/suspend", user="u-x")
        assert status == 409 and body["error"]["code"] == "CANNOT_REMOVE_LAST_ADMIN"

    def test_removing_an_admin_is_fine_while_another_remains(self, full_env):
        app, repo, perms, teams = full_env
        repo.add_member("acme", "a", role="admin")
        repo.add_member("acme", "b", role="none")
        _admin_by_team(perms, teams, "b")
        status, _ = _call(app, "DELETE", "/tenants/acme/members/a", user="u-x")
        assert status == 204
