"""Tenant selection: the tenantless picker, the membership-conditioned switch, and
the caller-type guard, exercised through the real Me handler against moto.

The request context is the one the custom authorizer produces, so these cover the
shared middleware's tenant gate as well as the route.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

TABLE = "test-me-tenant-switch"
USER = "u-1"


def _table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    return ddb.create_table(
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


def _membership(table, tenant_id: str, role: str = "viewer") -> None:
    table.put_item(
        Item={
            "PK": f"USER#{USER}",
            "SK": f"MEMBERSHIP#TENANT#{tenant_id}",
            "user_id": USER,
            "tenant_id": tenant_id,
            "role": role,
            "entity_type": "TENANT_MEMBERSHIP",
        }
    )


def _pointer(table) -> str | None:
    item = table.get_item(Key={"PK": f"USER#{USER}", "SK": "ACTIVE_TENANT"}).get("Item")
    return item["tenant_id"] if item else None


def _event(method: str, path: str, *, body=None, tenant="", tenantless=True, principal="user"):
    authorizer = {"userId": USER if principal == "user" else "", "tenantId": tenant}
    authorizer["principalType"] = principal
    authorizer["principalId"] = USER if principal == "user" else "key-1"
    if tenantless:
        authorizer["tenantlessRoute"] = "true"
    return {
        "resource": "/me/{proxy+}",
        "path": path,
        "httpMethod": method,
        "headers": {"Content-Type": "application/json"},
        "requestContext": {"requestId": "r-1", "authorizer": authorizer},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _lambda_ctx() -> MagicMock:
    c = MagicMock()
    c.function_name, c.memory_limit_in_mb = "users-api", 512
    c.invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:users-api"
    c.aws_request_id = "req-1"
    return c


@pytest.fixture
def me(monkeypatch):
    """The Me handler bound to a fresh moto table (route modules hold a repository)."""
    with mock_aws():
        table = _table()
        import handler
        from infra.self_service_repository import SelfServiceRepository as MeRepository
        from routes import me_tenants as tenants_route

        repo = MeRepository(TABLE)
        monkeypatch.setattr(tenants_route, "_repository", repo)
        # The tenant display lookup is a signed cross-domain call; not under test.
        monkeypatch.setattr(repo, "prime_tenant_displays", lambda ids: None)
        monkeypatch.setattr(repo, "get_tenant", lambda tid: None)
        yield handler, table, repo


def _call(handler, event):
    response = handler.handler(event, _lambda_ctx())
    body = json.loads(response["body"]) if response.get("body") else None
    return response["statusCode"], body


class TestSwitchIsConditionalOnMembership:
    def test_member_can_switch(self, me):
        _handler, table, repo = me
        _membership(table, "t-a")
        repo.set_active_tenant(USER, "t-a")
        assert _pointer(table) == "t-a"

    def test_non_member_cannot_switch(self, me):
        from shared_utilities.membership import MembershipNotFoundError

        _handler, table, repo = me
        with pytest.raises(MembershipNotFoundError):
            repo.set_active_tenant(USER, "t-a")
        assert _pointer(table) is None

    def test_suspended_member_cannot_switch(self, me):
        from shared_utilities.membership import MembershipNotActiveError

        _handler, table, repo = me
        _membership(table, "t-a")
        table.update_item(
            Key={"PK": f"USER#{USER}", "SK": "MEMBERSHIP#TENANT#t-a"},
            UpdateExpression="SET #s = :s",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": "suspended"},
        )
        with pytest.raises(MembershipNotActiveError):
            repo.set_active_tenant(USER, "t-a")
        assert _pointer(table) is None

    def test_removal_between_check_and_write_leaves_no_pointer(self, me):
        """The race: the route reads the membership, then it is removed, then it writes."""
        handler, table, repo = me
        _membership(table, "t-a")
        real_get_membership = repo.get_membership

        def read_then_remove(user_id, tenant_id):
            found = real_get_membership(user_id, tenant_id)
            table.delete_item(Key={"PK": f"USER#{USER}", "SK": f"MEMBERSHIP#TENANT#{tenant_id}"})
            return found

        with patch.object(repo, "get_membership", side_effect=read_then_remove):
            status, body = _call(
                handler, _event("PUT", "/me/active-tenant", body={"tenantId": "t-a"})
            )

        assert status == 403
        assert body["error"]["code"] == "NOT_A_MEMBER"
        assert _pointer(table) is None


class TestActiveTenantNeedsAnActiveMembership:
    """GET /me/active-tenant agrees with the token: a suspended membership's pointer is ignored."""

    def _suspend(self, table, tenant_id):
        table.update_item(
            Key={"PK": f"USER#{USER}", "SK": f"MEMBERSHIP#TENANT#{tenant_id}"},
            UpdateExpression="SET #s = :s",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": "suspended"},
        )

    def test_pointer_to_a_suspended_membership_falls_back_to_the_sole_active_one(self, me):
        handler, table, repo = me
        _membership(table, "t-a", role="admin")
        _membership(table, "t-b", role="editor")
        repo.set_active_tenant(USER, "t-a")
        self._suspend(table, "t-a")

        status, body = _call(handler, _event("GET", "/me/active-tenant"))
        assert status == 200
        assert (body["data"]["tenantId"], body["data"]["role"]) == ("t-b", "editor")

    def test_pointer_to_a_suspended_membership_with_no_fallback_is_the_lobby(self, me):
        handler, table, repo = me
        _membership(table, "t-a", role="admin")
        repo.set_active_tenant(USER, "t-a")
        self._suspend(table, "t-a")

        status, body = _call(handler, _event("GET", "/me/active-tenant"))
        assert status == 200
        assert body["data"]["tenantId"] == ""

    def test_active_pointer_reports_the_members_role(self, me):
        handler, table, repo = me
        _membership(table, "t-a", role="admin")
        repo.set_active_tenant(USER, "t-a")

        _, body = _call(handler, _event("GET", "/me/active-tenant"))
        assert (body["data"]["tenantId"], body["data"]["role"]) == ("t-a", "admin")


class TestTenantlessPicker:
    """A user with no active tenant can list memberships and choose one."""

    def test_lists_memberships_without_a_tenant_claim(self, me):
        handler, table, _repo = me
        _membership(table, "t-a")
        _membership(table, "t-b")
        status, body = _call(handler, _event("GET", "/me/tenants"))
        assert status == 200
        assert sorted(m["tenantId"] for m in body["data"]["items"]) == ["t-a", "t-b"]

    def test_selects_a_tenant_without_a_tenant_claim(self, me):
        handler, table, _repo = me
        _membership(table, "t-a")
        _membership(table, "t-b")
        published = []
        with patch("routes.me_tenants.publish_event", side_effect=published.append):
            status, body = _call(
                handler, _event("PUT", "/me/active-tenant", body={"tenantId": "t-b"})
            )
        assert status == 200
        assert body["data"]["tenantId"] == "t-b"
        assert _pointer(table) == "t-b"
        # Filed under the tenant being entered: a lobby switch has no current tenant.
        (event,) = published
        assert event.tenant_id == "t-b"
        assert event.previous_tenant_id == ""

    def test_tenantless_request_without_the_authorizer_flag_is_rejected(self, me):
        handler, table, _repo = me
        _membership(table, "t-a")
        from shared_utilities.exceptions import ForbiddenError

        with pytest.raises(ForbiddenError):
            handler.handler(_event("GET", "/me/tenants", tenantless=False), _lambda_ctx())


class TestOnlyUsersReachMe:
    def test_api_key_principal_is_refused(self, me):
        handler, _table_, _repo = me
        status, body = _call(
            handler,
            _event("GET", "/me/tenants", tenant="t-a", tenantless=False, principal="api_key"),
        )
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"


class TestUnavailableTenants:
    """A suspended or inactive tenant cannot be entered, and the UI is told so."""

    @staticmethod
    def _tenants(monkeypatch, repo, unavailable: set[str]):
        monkeypatch.setattr(
            repo,
            "get_tenant",
            lambda tid: {"id": tid, "name": tid.upper(), "available": tid not in unavailable},
        )

    def test_switching_to_an_unavailable_tenant_is_refused(self, me, monkeypatch):
        handler, table, repo = me
        _membership(table, "t-a")
        self._tenants(monkeypatch, repo, {"t-a"})
        status, body = _call(handler, _event("PUT", "/me/active-tenant", body={"tenantId": "t-a"}))
        assert status == 403
        assert body["error"]["code"] == "TENANT_INACTIVE"
        assert _pointer(table) is None

    def test_switching_to_an_available_tenant_works(self, me, monkeypatch):
        handler, table, repo = me
        _membership(table, "t-a")
        self._tenants(monkeypatch, repo, set())
        with patch("routes.me_tenants.publish_event"):
            status, _ = _call(handler, _event("PUT", "/me/active-tenant", body={"tenantId": "t-a"}))
        assert status == 200
        assert _pointer(table) == "t-a"

    def test_an_unreadable_tenant_display_does_not_block_switching(self, me):
        """The token is the real gate; a tenants-API outage must not stop switching."""
        handler, table, _repo = me  # the fixture's get_tenant returns None
        _membership(table, "t-a")
        with patch("routes.me_tenants.publish_event"):
            status, _ = _call(handler, _event("PUT", "/me/active-tenant", body={"tenantId": "t-a"}))
        assert status == 200

    def test_the_active_tenant_of_a_suspended_tenant_is_the_lobby(self, me, monkeypatch):
        handler, table, repo = me
        _membership(table, "t-a")
        repo.set_active_tenant(USER, "t-a")
        self._tenants(monkeypatch, repo, {"t-a"})
        _, body = _call(handler, _event("GET", "/me/active-tenant"))
        assert body["data"]["tenantId"] == ""

    def test_the_tenant_list_marks_unavailable_tenants(self, me, monkeypatch):
        handler, table, repo = me
        _membership(table, "t-a")
        _membership(table, "t-b")
        self._tenants(monkeypatch, repo, {"t-b"})
        _, body = _call(handler, _event("GET", "/me/tenants"))
        available = {m["tenantId"]: m["available"] for m in body["data"]["items"]}
        assert available == {"t-a": True, "t-b": False}


def test_display_availability_maps_through_the_repository(monkeypatch):
    from infra.self_service_repository import SelfServiceRepository as MeRepository

    client = MagicMock()
    client.get_tenant_display.side_effect = lambda tid: {
        "name": tid,
        **({"available": False} if tid == "off" else {}),
    }
    monkeypatch.setattr("infra.self_service_repository.get_tenant_display_client", lambda: client)
    repo = MeRepository.__new__(MeRepository)
    assert repo.get_tenant("off")["available"] is False
    # An older tenants deployment without the flag: treat as available.
    assert repo.get_tenant("on")["available"] is True
