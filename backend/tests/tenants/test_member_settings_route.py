"""``GET /tenants/member-settings``: a member reads their own tenant's on/off settings.

The route takes no tenant id. It answers for the caller's ACTIVE tenant, taken from the request
context the authorizer built, never from the path, a query string, a body or a header. These
tests run the real resolver over a moto table, so they also prove the static route is not
swallowed by the dynamic ``GET /tenants/<tenant_id>``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src")
_tenants_api = str(Path(__file__).resolve().parents[2] / "src" / "tenants" / "api")
for _p in (_src, _tenants_api):
    if _p not in sys.path:
        sys.path.insert(0, _p)

TABLE = "test-member-settings"


def _create_table():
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


def _put_tenant(table, tenant_id: str, *, api_keys_enabled: bool | None, name: str = "Acme"):
    item = {
        "PK": f"TENANT#{tenant_id}",
        "SK": "CONFIG",
        "entity_type": "TENANT",
        "tenant_id": tenant_id,
        "name": name,
        "status": "active",
        "is_default": False,
        "limits": {"max_users": 7},
        "branding": {},
        "settings": {
            "collections_tenant_wide_grants_enabled": False,
            "collections_max_per_tenant": 5,
        },
        "created_by": "somebody-secret",
    }
    if api_keys_enabled is not None:
        item["settings"]["api_keys_enabled"] = api_keys_enabled
    table.put_item(Item=item)


def _ctx(tenant_id: str):
    from shared_utilities.request_context import RequestContext

    return RequestContext(
        tenant_id=tenant_id,
        user_id="u-member",
        correlation_id="c",
        request_id="r",
        is_admin=False,
        permissions=[],
    )


def _event(
    path: str = "/tenants/member-settings",
    *,
    method: str = "GET",
    query: dict | None = None,
    headers: dict | None = None,
) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": query,
        "headers": {"Content-Type": "application/json", **(headers or {})},
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "r",
            "identity": {},
            "resourcePath": path,
            "httpMethod": method,
            "accountId": "123456789012",
            "apiId": "test",
        },
        "stageVariables": None,
    }


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("TENANTS_TABLE_NAME", TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "tenants")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "TenantsService")
    with mock_aws():
        table = _create_table()
        import routes.get_member_settings as ms
        import routes.manage_tenants as mt
        from handler import app
        from infra.repository import TenantRepository

        repo = TenantRepository(TABLE)
        ms.repository = repo
        mt.repository = repo
        yield app, table


def _resolve(app, event, tenant_id: str):
    import routes.get_member_settings as ms
    import routes.manage_tenants as mt

    ctx = _ctx(tenant_id)
    with (
        patch("shared_utilities.request_context.get_request_context", return_value=ctx),
        patch.object(ms, "get_current_context", return_value=ctx),
        patch.object(mt, "get_current_context", return_value=ctx),
    ):
        resp = app.resolve(event, {})
    body = resp.get("body", "")
    parsed = (json.loads(body) if isinstance(body, str) else body) if body else {}
    return resp.get("statusCode", 200), parsed


def _data(body: dict) -> dict:
    return body.get("data", body)


class TestTheAnswer:
    def test_a_member_gets_the_two_fields_for_their_own_tenant(self, env):
        app, table = env
        _put_tenant(table, "acme", api_keys_enabled=False)
        status, body = _resolve(app, _event(), "acme")
        assert status == 200
        assert _data(body) == {"tenantId": "acme", "apiKeysEnabled": False}

    def test_a_tenant_with_no_stored_value_answers_the_default_on(self, env):
        app, table = env
        _put_tenant(table, "acme", api_keys_enabled=None)
        status, body = _resolve(app, _event(), "acme")
        assert status == 200
        assert _data(body)["apiKeysEnabled"] is True

    def test_nothing_else_about_the_tenant_is_served(self, env):
        app, table = env
        _put_tenant(table, "acme", api_keys_enabled=True)
        _, body = _resolve(app, _event(), "acme")
        assert set(_data(body)) == {"tenantId", "apiKeysEnabled"}
        text = json.dumps(body)
        for private in ("somebody-secret", "max_users", "maxUsers", "status", "limits", "quota"):
            assert private not in text

    def test_a_row_holding_only_the_old_map_answers_the_default(self, env):
        app, table = env
        table.put_item(
            Item={
                "PK": "TENANT#acme",
                "SK": "CONFIG",
                "tenant_id": "acme",
                "name": "Acme",
                "feature_flags": {"api_keys": False},
            }
        )
        _, body = _resolve(app, _event(), "acme")
        assert _data(body)["apiKeysEnabled"] is True


class TestItAnswersForTheContextTenantOnly:
    def test_a_tenant_id_in_the_query_string_is_ignored(self, env):
        app, table = env
        _put_tenant(table, "acme", api_keys_enabled=True)
        _put_tenant(table, "other", api_keys_enabled=False)
        status, body = _resolve(
            app, _event(query={"tenantId": "other", "tenant_id": "other"}), "acme"
        )
        assert status == 200
        assert _data(body) == {"tenantId": "acme", "apiKeysEnabled": True}

    def test_a_tenant_header_is_ignored(self, env):
        app, table = env
        _put_tenant(table, "acme", api_keys_enabled=True)
        _put_tenant(table, "other", api_keys_enabled=False)
        status, body = _resolve(
            app, _event(headers={"X-Tenant-ID": "other", "x-tenant-id": "other"}), "acme"
        )
        assert status == 200
        assert _data(body) == {"tenantId": "acme", "apiKeysEnabled": True}

    def test_the_other_tenants_member_gets_the_other_answer(self, env):
        app, table = env
        _put_tenant(table, "acme", api_keys_enabled=True)
        _put_tenant(table, "other", api_keys_enabled=False)
        _, body = _resolve(app, _event(), "other")
        assert _data(body) == {"tenantId": "other", "apiKeysEnabled": False}


class TestItFailsClosedOnMissingTenants:
    @pytest.mark.parametrize("tenant_id", ["", "   "])
    def test_no_active_tenant_is_a_404(self, env, tenant_id):
        app, table = env
        _put_tenant(table, "acme", api_keys_enabled=True)
        status, _ = _resolve(app, _event(), tenant_id)
        assert status == 404

    def test_a_missing_tenant_row_is_a_404(self, env):
        app, _table = env
        status, _ = _resolve(app, _event(), "ghost")
        assert status == 404


class TestRouting:
    def test_the_static_route_is_not_swallowed_by_the_dynamic_tenant_route(self, env):
        app, table = env
        _put_tenant(table, "acme", api_keys_enabled=False)
        # ``GET /tenants/<tenant_id>`` would answer with a full tenant record (name, limits).
        status, body = _resolve(app, _event(), "acme")
        assert status == 200
        assert "name" not in _data(body)

    def test_the_dynamic_route_still_serves_a_real_tenant_id(self, env):
        app, table = env
        _put_tenant(table, "acme", api_keys_enabled=True)
        status, body = _resolve(app, _event("/tenants/acme"), "acme")
        assert status == 200
        assert _data(body).get("name") == "Acme"


class TestTheEdgeEntry:
    """The authorizer table: ``tenants/member-settings`` is its own ``None`` entry."""

    @pytest.fixture(autouse=True)
    def _authorizer_on_path(self):
        root = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
        sys.path.insert(0, root)
        try:
            yield
        finally:
            sys.path.remove(root)

    def test_it_resolves_to_its_own_permissionless_entry_not_the_tenant_wildcard(self):
        from route_permissions import ROUTE_PERMISSIONS, _match_route, get_required_permission

        assert get_required_permission("GET", "tenants/member-settings") is None
        assert _match_route("GET", "tenants/member-settings") == ("GET", "tenants/member-settings")
        assert ROUTE_PERMISSIONS[("GET", "tenants/*")] == "platform.tenants:read"

    def test_a_real_tenant_id_still_needs_the_platform_capability(self):
        from route_permissions import get_required_permission

        assert get_required_permission("GET", "tenants/acme") == "platform.tenants:read"

    def test_it_is_a_get_only_entry(self):
        from route_permissions import ROUTE_PERMISSIONS

        methods = {m for (m, p) in ROUTE_PERMISSIONS if p == "tenants/member-settings"}
        assert methods == {"GET"}
