"""Membership-scoped tenant isolation in the users domain.

Covers the repository primitives that replaced the ``custom:tenant_id``
home-attribute check, and the route-level boundary checks around them:

- membership reads decide tenant scope (the Cognito attribute does not);
- the orphan cleanup removes one tenant's rows, never another tenant's;
- the ``ACTIVE_TENANT`` pointer is only cleared while it still names the tenant;
- a cascade read/delete failure propagates instead of reporting a partial count;
- batch ids reject emails and blanks at the request boundary;
- admin routes check the exact capability, not a team-name heuristic.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

_SRC = str(Path(__file__).resolve().parents[2] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_API = str(Path(__file__).resolve().parents[2] / "src" / "users" / "api")
if _API not in sys.path:
    sys.path.insert(0, _API)

TABLE = "test-users-membership-scope"


def _table():
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    return boto3.resource("dynamodb", region_name="us-east-1").create_table(
        TableName=TABLE,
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


def _repo(tenant_id: str = "acme"):
    from users.infra.repositories import UserRepository

    return UserRepository(table_name=TABLE, tenant_id=tenant_id)


def _member(table, user_id: str, tenant_id: str) -> None:
    table.put_item(
        Item={
            "PK": f"USER#{user_id}",
            "SK": f"MEMBERSHIP#TENANT#{tenant_id}",
            "user_id": user_id,
            "tenant_id": tenant_id,
        }
    )


class TestMembershipReads:
    @mock_aws
    def test_membership_lookup_is_per_tenant(self):
        table = _table()
        _member(table, "u-1", "acme")
        repo = _repo()

        assert repo.get_tenant_membership("u-1", "acme")["tenant_id"] == "acme"
        assert repo.get_tenant_membership("u-1", "globex") is None
        # An email is not a key the membership index knows.
        assert repo.get_tenant_membership("u1@example.com", "acme") is None

    @mock_aws
    def test_lists_every_membership_tenant(self):
        table = _table()
        _member(table, "u-1", "acme")
        _member(table, "u-1", "globex")
        table.put_item(Item={"PK": "USER#u-1", "SK": "ACTIVE_TENANT", "tenant_id": "acme"})

        assert sorted(_repo().list_membership_tenant_ids("u-1")) == ["acme", "globex"]


class TestTenantLocalCleanup:
    @mock_aws
    def test_removes_only_the_callers_tenant(self):
        table = _table()
        _member(table, "u-1", "acme")
        _member(table, "u-1", "globex")
        table.put_item(Item={"PK": "TENANT#acme#USER#u-1", "SK": "PROFILE", "x": 1})
        table.put_item(Item={"PK": "TENANT#globex#USER#u-1", "SK": "PROFILE", "x": 1})
        table.put_item(Item={"PK": "USER#u-1", "SK": "ACTIVE_TENANT", "tenant_id": "acme"})

        deleted = _repo().delete_tenant_member_rows("acme", "u-1")

        assert deleted == 3  # acme PROFILE + acme membership + pointer at acme
        keys = {(i["PK"], i["SK"]) for i in table.scan()["Items"]}
        assert keys == {
            ("USER#u-1", "MEMBERSHIP#TENANT#globex"),
            ("TENANT#globex#USER#u-1", "PROFILE"),
        }

    @mock_aws
    def test_keeps_a_pointer_that_names_another_tenant(self):
        table = _table()
        _member(table, "u-1", "acme")
        _member(table, "u-1", "globex")
        table.put_item(Item={"PK": "USER#u-1", "SK": "ACTIVE_TENANT", "tenant_id": "globex"})

        _repo().delete_tenant_member_rows("acme", "u-1")

        pointer = table.get_item(Key={"PK": "USER#u-1", "SK": "ACTIVE_TENANT"}).get("Item")
        assert pointer is not None and pointer["tenant_id"] == "globex"

    @mock_aws
    def test_clear_active_tenant_if_is_conditional(self):
        table = _table()
        table.put_item(Item={"PK": "USER#u-1", "SK": "ACTIVE_TENANT", "tenant_id": "globex"})
        repo = _repo()

        assert repo.clear_active_tenant_if("u-1", "acme") is False
        assert repo.clear_active_tenant_if("u-1", "globex") is True
        assert "Item" not in table.get_item(Key={"PK": "USER#u-1", "SK": "ACTIVE_TENANT"})


class TestCascadeFailurePropagates:
    @mock_aws
    def test_query_failure_is_not_reported_as_a_partial_delete(self):
        _table()
        repo = _repo()

        def boom(**_kwargs):
            raise ClientError(
                {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}},
                "Query",
            )

        with patch.object(repo._table, "query", side_effect=boom), pytest.raises(ClientError):
            repo.cascade_delete_user("acme", "u-1")


class TestMirrorWrites:
    @mock_aws
    def test_mirror_write_never_fabricates_a_membership(self):
        table = _table()
        assert _repo().update_member_mirror("u-1", "acme", {"enabled": False}) is False
        assert table.scan()["Items"] == []


# ---------------------------------------------------------------------------
# Request boundary (models)
# ---------------------------------------------------------------------------


class TestBatchIdBoundary:
    def test_rejects_email_and_blank_ids(self):
        from pydantic import ValidationError

        from models import BatchUserIdsRequest

        with pytest.raises(ValidationError):
            BatchUserIdsRequest(userIds=["someone@example.com"])
        with pytest.raises(ValidationError):
            BatchUserIdsRequest(userIds=["  "])
        assert BatchUserIdsRequest(userIds=["00000000-0000-4000"]).userIds == ["00000000-0000-4000"]

    def test_create_takes_a_role_not_teams(self):
        """Teams belong to the Teams API; creating a user sets their role."""
        from pydantic import ValidationError

        from models import CreateUserRequest

        assert CreateUserRequest(email="a@example.com").role.value == "viewer"
        assert CreateUserRequest(email="a@example.com", role="none").role.value == "none"
        with pytest.raises(ValidationError):
            CreateUserRequest(email="a@example.com", role="owner")
        with pytest.raises(ValidationError):
            CreateUserRequest(email="a@example.com", teams=["team_a"])


# ---------------------------------------------------------------------------
# Route capability checks
# ---------------------------------------------------------------------------


def _get_event(path: str) -> dict:
    return {
        "httpMethod": "GET",
        "path": path,
        "resource": path,
        "headers": {},
        "queryStringParameters": None,
        "requestContext": {"requestId": "r-1"},
        "body": None,
        "isBase64Encoded": False,
    }


def _ctx(permissions: list[str], tenant_id: str = "acme"):
    from shared_utilities.request_context import RequestContext

    return RequestContext(
        tenant_id=tenant_id, user_id="caller-1", permissions=permissions, teams=["Admins"]
    )


class TestCapabilityChecks:
    def test_available_tenants_requires_platform_authority(self):
        """A tenant admin (``*:*``, ``Admins`` team) must not enumerate every tenant."""
        from routes import _access, admin_users

        with (
            patch.object(_access, "get_current_context", return_value=_ctx(["*:*"])),
            patch.object(admin_users, "_list_active_tenants", return_value=[]) as listed,
        ):
            response = admin_users.app.resolve(_get_event("/users/available-tenants"), MagicMock())

        assert response["statusCode"] == 403
        listed.assert_not_called()

    def test_available_tenants_allows_platform_authority(self):
        from routes import _access, admin_users

        with (
            patch.object(_access, "get_current_context", return_value=_ctx(["platform.*:*"])),
            patch.object(
                admin_users,
                "_list_active_tenants",
                return_value=[{"tenant_id": "t-1", "name": "One"}],
            ),
        ):
            response = admin_users.app.resolve(_get_event("/users/available-tenants"), MagicMock())

        assert response["statusCode"] == 200
        assert json.loads(response["body"])["data"]["tenants"] == [
            {"tenantId": "t-1", "name": "One"}
        ]

    def test_admin_team_name_alone_grants_nothing(self):
        """``is_admin`` came from the ``Admins`` team NAME; the route now checks scopes."""
        from routes import _access, admin_users

        with patch.object(_access, "get_current_context", return_value=_ctx([])):
            response = admin_users.app.resolve(_get_event("/users/u-1"), MagicMock())

        assert response["statusCode"] == 403


# ---------------------------------------------------------------------------
# Self-target guard and stable 409 codes
# ---------------------------------------------------------------------------


class _IdentityCognito:
    def __init__(self):
        self.deleted: list[str] = []
        self.disabled: list[str] = []

    def get_user(self, user_id):
        return {
            "sub": user_id,
            "username": user_id,
            "email": f"{user_id}@x.com",
            "enabled": True,
            "user_status": "CONFIRMED",
            "created_at": "",
            "last_modified": "",
        }

    def delete_user(self, username):
        self.deleted.append(username)

    def disable_user(self, username):
        self.disabled.append(username)


def _svc(memberships):
    from domain.services import UsersService

    from tests.users._fakes import MembershipRepo

    cognito = _IdentityCognito()
    return UsersService(repository=MembershipRepo(memberships), cognito_client=cognito), cognito


class TestSelfTarget:
    def test_an_admin_cannot_delete_their_own_account(self):
        from domain.services import SelfTargetError

        svc, cognito = _svc({"admin-1": ["acme"]})
        with pytest.raises(SelfTargetError) as exc:
            svc.delete_user("admin-1", "acme", deleted_by="admin-1")
        assert exc.value.error_code == "SELF_TARGET"
        assert exc.value.status_code == 409
        assert cognito.deleted == []

    def test_an_admin_cannot_disable_their_own_account(self):
        from domain.services import SelfTargetError

        svc, cognito = _svc({"admin-1": ["acme"]})
        with pytest.raises(SelfTargetError):
            svc.disable_user("admin-1", "acme", actor="admin-1")
        assert cognito.disabled == []

    def test_batch_reports_self_target_and_still_processes_the_rest(self):
        svc, cognito = _svc({"admin-1": ["acme"], "u-2": ["acme"]})
        result = svc.batch_delete(["admin-1", "u-2"], "acme", actor="admin-1")
        reasons = {r["userId"]: r.get("error", {}).get("reason") for r in result["results"]}
        assert reasons == {"admin-1": "SELF_TARGET", "u-2": None}
        assert cognito.deleted == ["u-2"]

    def test_a_shared_identity_has_its_own_code_on_single_routes(self):
        from domain.services import MultiTenantIdentityError

        svc, _ = _svc({"u-1": ["acme", "globex"]})
        with pytest.raises(MultiTenantIdentityError) as exc:
            svc.disable_user("u-1", "acme", actor="admin-1")
        assert exc.value.error_code == "MULTI_TENANT_IDENTITY"


# ---------------------------------------------------------------------------
# A user's teams come from the Teams API, not Cognito groups
# ---------------------------------------------------------------------------


class TestNoTeamsFromGroups:
    def test_get_user_does_not_report_teams(self):
        from domain.services import UsersService

        from tests.users._fakes import MembershipRepo

        user = UsersService(
            repository=MembershipRepo({"u-1": ["acme"]}), cognito_client=_IdentityCognito()
        ).get_user("u-1", "acme")
        assert "teams" not in user


class TestGlobalEmailSearch:
    def test_prefix_becomes_a_cognito_filter(self):
        from infra.cognito_client import CognitoUsersClient

        client = MagicMock()
        client.list_users.return_value = {"Users": []}
        CognitoUsersClient("pool-1", cognito_client=client).list_users(
            limit=10, email_prefix="ada@"
        )
        assert client.list_users.call_args.kwargs["Filter"] == 'email ^= "ada@"'

    @pytest.mark.parametrize("bad", ['a"b', "a\\b"])
    def test_filter_injection_is_refused(self, bad):
        from infra.cognito_client import CognitoUsersClient

        client = MagicMock()
        with pytest.raises(ValueError):
            CognitoUsersClient("pool-1", cognito_client=client).list_users(email_prefix=bad)
        client.list_users.assert_not_called()
