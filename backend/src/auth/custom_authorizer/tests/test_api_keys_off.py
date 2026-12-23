"""Tenant setting ``api_keys_enabled``: API keys off, enforced by the authorizer only.

When a tenant turns API keys off:

1. a request that authenticates with an API key of that tenant is refused
   (``APIKeyStrategy.authenticate``);
2. a signed-in user of that tenant cannot create or rotate a key (``POST auth/api-keys`` and
   ``POST auth/api-keys/*/rotate`` are refused by the handler, after the permission check);
3. listing, reading and deleting keys still work, so an admin can clean up.

Every refusal has a test, and so does every allow. An unreadable or malformed setting refuses
(fail closed). A route outside the gate table is never touched by the setting. A user of
tenant A is not affected by tenant B's setting.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

_AUTHZ = Path(__file__).resolve().parents[1]
if str(_AUTHZ) not in sys.path:
    sys.path.insert(0, str(_AUTHZ))

import handler as handler_mod  # noqa: E402
import route_permissions  # noqa: E402
import tenant_setting_gates as gates  # noqa: E402
from models import (  # noqa: E402
    AuthStrategy,
    InvalidAPIKeyError,
    Principal,
    PrincipalType,
)
from strategies.api_key_strategy import APIKeyStrategy, hash_index_pk  # noqa: E402
from tenant_settings import TenantSettingsReader  # noqa: E402

TENANT_A = "tenant-a"
TENANT_B = "tenant-b"
GATE_ROUTES = (("POST", "auth/api-keys"), ("POST", "auth/api-keys/*/rotate"))


class FakeConfig:
    """Stands in for the boto3 resource: the config table, one ``settings`` map per tenant."""

    def __init__(self) -> None:
        #: tenant id -> the ``settings`` map (``None``: a row with no map).
        self.rows: dict[str, object] = {}
        self.fail = False
        self.reads = 0

    def Table(self, _name: str) -> FakeConfig:  # noqa: N802 - boto3's name
        return self

    def get_item(self, Key: dict, **_kwargs) -> dict:  # noqa: N803 - boto3's name
        self.reads += 1
        if self.fail:
            raise RuntimeError("config table unreachable")
        tenant = Key["PK"].removeprefix("TENANT#")
        if tenant not in self.rows:
            return {}
        item: dict = {}
        if self.rows[tenant] is not None:
            item["settings"] = self.rows[tenant]
        return {"Item": item}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def config(monkeypatch) -> FakeConfig:
    fake = FakeConfig()
    clock = Clock()
    fake.clock = clock  # type: ignore[attr-defined]
    monkeypatch.setattr(gates, "_reader", TenantSettingsReader(fake, "config", clock=clock))
    return fake


# ---------------------------------------------------------------------------
# 1. API key authentication
# ---------------------------------------------------------------------------


@pytest.fixture
def strategy():
    with patch.dict("os.environ", {"API_KEYS_TABLE_NAME": "api-keys"}, clear=False):
        with patch("strategies.api_key_strategy.boto3.resource"):
            return APIKeyStrategy()


def _key_item(tenant: str = TENANT_A, **overrides) -> dict:
    item = {
        "keyId": "key-123",
        "keyHash": "a" * 64,
        "keyPrefix": "ml_live_abc",
        "tenantId": tenant,
        "name": "ci-bot",
        "status": "active",
        "expiresAt": "2999-01-01T00:00:00Z",
        "rateLimit": {"requestsPerMinute": 100},
        "allowedActions": ["assets:read"],
        "createdBy": "user-admin",
        "createdAt": "2026-01-01T00:00:00Z",
        "GSI1PK": hash_index_pk("a" * 64),
        "GSI1SK": "APIKEY",
    }
    item.update(overrides)
    return item


def _authenticate(strategy: APIKeyStrategy, *items: dict) -> Principal:
    table = MagicMock()
    table.query.return_value = {"Items": list(items)}
    strategy.dynamodb.Table.return_value = table
    with patch("strategies.api_key_strategy._get_hmac_key", return_value=b"test-hmac-key"):
        return asyncio.run(strategy.authenticate({"Authorization": "ApiKey ml_live_abc123"}))


class TestApiKeyAuthentication:
    def test_a_key_is_admitted_when_the_tenant_has_api_keys_on(self, strategy, config):
        config.rows[TENANT_A] = {"api_keys_enabled": True}
        principal = _authenticate(strategy, _key_item())
        assert principal.principal_type == PrincipalType.API_KEY
        assert principal.tenant_id == TENANT_A

    def test_a_key_is_admitted_when_the_tenant_has_no_stored_value(self, strategy, config):
        config.rows[TENANT_A] = {}
        assert _authenticate(strategy, _key_item()).tenant_id == TENANT_A

    def test_a_key_is_admitted_when_the_tenant_row_has_no_settings_map(self, strategy, config):
        config.rows[TENANT_A] = None  # e.g. a row that only holds the old ``feature_flags``
        assert _authenticate(strategy, _key_item()).tenant_id == TENANT_A

    def test_a_key_is_refused_when_the_tenant_has_api_keys_off(self, strategy, config):
        config.rows[TENANT_A] = {"api_keys_enabled": False}
        with pytest.raises(InvalidAPIKeyError):
            _authenticate(strategy, _key_item())

    def test_a_key_is_refused_when_the_setting_cannot_be_read(self, strategy, config):
        config.fail = True
        with pytest.raises(InvalidAPIKeyError):
            _authenticate(strategy, _key_item())

    @pytest.mark.parametrize("stored", ["true", "yes", 1, 0, ["x"]])
    def test_a_key_is_refused_when_the_stored_value_is_not_a_boolean(
        self, strategy, config, stored
    ):
        config.rows[TENANT_A] = {"api_keys_enabled": stored}
        with pytest.raises(InvalidAPIKeyError):
            _authenticate(strategy, _key_item())

    def test_another_tenants_setting_does_not_affect_this_tenants_key(self, strategy, config):
        config.rows[TENANT_A] = {"api_keys_enabled": True}
        config.rows[TENANT_B] = {"api_keys_enabled": False}
        assert _authenticate(strategy, _key_item(TENANT_A)).tenant_id == TENANT_A
        with pytest.raises(InvalidAPIKeyError):
            _authenticate(strategy, _key_item(TENANT_B))

    def test_the_tenant_read_is_the_tenant_on_the_key_record(self, strategy, config):
        config.rows[TENANT_B] = {"api_keys_enabled": False}
        # A caller that names another tenant cannot change which row is read.
        table = MagicMock()
        table.query.return_value = {"Items": [_key_item(TENANT_A)]}
        strategy.dynamodb.Table.return_value = table
        with patch("strategies.api_key_strategy._get_hmac_key", return_value=b"k"):
            principal = asyncio.run(
                strategy.authenticate(
                    {"Authorization": "ApiKey ml_live_abc123", "x-tenant-id": TENANT_B}
                )
            )
        assert principal.tenant_id == TENANT_A

    def test_the_setting_is_not_read_for_a_key_that_does_not_authenticate(self, strategy, config):
        config.rows[TENANT_A] = {"api_keys_enabled": True}
        expired = _key_item(expiresAt="2000-01-01T00:00:00Z")
        for items in ([], [_key_item(status="revoked")], [expired]):
            with pytest.raises(InvalidAPIKeyError):
                _authenticate(strategy, *items)
        assert config.reads == 0

    def test_a_switch_off_bites_within_the_cache_window(self, strategy, config):
        config.rows[TENANT_A] = {"api_keys_enabled": True}
        assert _authenticate(strategy, _key_item()).tenant_id == TENANT_A
        config.rows[TENANT_A] = {"api_keys_enabled": False}
        config.clock.now += 59  # still inside the 60 s cache
        assert _authenticate(strategy, _key_item()).tenant_id == TENANT_A
        config.clock.now += 2  # past it: the switch-off is seen
        with pytest.raises(InvalidAPIKeyError):
            _authenticate(strategy, _key_item())

    def test_a_switch_on_is_seen_after_the_cache_window(self, strategy, config):
        config.rows[TENANT_A] = {"api_keys_enabled": False}
        with pytest.raises(InvalidAPIKeyError):
            _authenticate(strategy, _key_item())
        config.rows[TENANT_A] = {"api_keys_enabled": True}
        config.clock.now += 61
        assert _authenticate(strategy, _key_item()).tenant_id == TENANT_A


# ---------------------------------------------------------------------------
# The gate table and the setting lookup
# ---------------------------------------------------------------------------


class TestGateTable:
    @pytest.mark.parametrize(
        "method,path",
        [("POST", "auth/api-keys"), ("POST", "auth/api-keys/key-1/rotate")],
    )
    def test_create_and_rotate_need_api_keys_on(self, method, path):
        assert route_permissions.get_required_tenant_setting(method, path) == "api_keys_enabled"

    @pytest.mark.parametrize(
        "method,path",
        [
            ("GET", "auth/api-keys"),
            ("GET", "auth/api-keys/key-1"),
            ("DELETE", "auth/api-keys/key-1"),
            ("GET", "assets/a-1"),
            ("POST", "assets"),
            ("POST", "auth/api-keys/key-1"),  # not a route at all
            ("GET", "tenants/member-settings"),
            ("PATCH", "tenants/acme/settings"),
        ],
    )
    def test_nothing_else_is_gated(self, method, path):
        assert route_permissions.get_required_tenant_setting(method, path) is None

    def test_every_gated_route_is_a_real_route_with_a_permission(self):
        assert route_permissions.ROUTE_TENANT_SETTING_GATES
        for key in route_permissions.ROUTE_TENANT_SETTING_GATES:
            assert key in route_permissions.ROUTE_PERMISSIONS, key
            assert route_permissions.ROUTE_PERMISSIONS[key] is not None, (
                f"{key} is permission-less: the gate runs only after a permission check"
            )

    def test_the_table_is_exactly_create_and_rotate(self):
        assert set(route_permissions.ROUTE_TENANT_SETTING_GATES) == set(GATE_ROUTES)

    def test_every_gated_setting_is_one_the_lookup_knows(self):
        for setting in route_permissions.ROUTE_TENANT_SETTING_GATES.values():
            assert setting in gates.KNOWN_SETTINGS

    def test_an_unknown_setting_is_refused(self, config):
        assert gates.tenant_setting_enabled("something_else", TENANT_A) is False
        assert config.reads == 0

    def test_a_reader_that_cannot_be_built_refuses(self, monkeypatch):
        monkeypatch.setattr(gates, "_reader", None)
        monkeypatch.setattr(gates, "_build_reader", MagicMock(side_effect=RuntimeError("no boto")))
        assert gates.tenant_setting_enabled("api_keys_enabled", TENANT_A) is False


# ---------------------------------------------------------------------------
# 2 + 3. Create and rotate (the gate in the handler), list / get / delete (not gated)
# ---------------------------------------------------------------------------

_ARN = "arn:aws:execute-api:us-east-1:123456789012:api123/prod"
CREATE_ARN = f"{_ARN}/POST/auth/api-keys"
ROTATE_ARN = f"{_ARN}/POST/auth/api-keys/key-1/rotate"
LIST_ARN = f"{_ARN}/GET/auth/api-keys"
GET_ARN = f"{_ARN}/GET/auth/api-keys/key-1"
DELETE_ARN = f"{_ARN}/DELETE/auth/api-keys/key-1"
ASSET_ARN = f"{_ARN}/GET/assets/a-1"

ALL_KEY_PERMISSIONS = [
    "auth.apikeys:create",
    "auth.apikeys:list",
    "auth.apikeys:read",
    "auth.apikeys:update",
    "auth.apikeys:delete",
    "assets:read",
]


class _FakeJwtStrategy:
    strategy_type = AuthStrategy.JWT

    def __init__(self, principal: Principal):
        self._principal = principal

    def can_handle(self, headers):
        return True

    async def authenticate(self, headers, **kwargs):
        return self._principal


class _FakeLambdaContext:
    function_name = "custom-authorizer"
    function_version = "$LATEST"
    memory_limit_in_mb = 512
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:custom-authorizer:live"
    aws_request_id = "req-1"
    log_group_name = "/aws/lambda/custom-authorizer"
    log_stream_name = "stream-1"

    def get_remaining_time_in_millis(self) -> int:
        return 5_000


def _user(tenant: str = TENANT_A, permissions: list[str] | None = None) -> Principal:
    return Principal(
        principal_type=PrincipalType.USER,
        principal_id="user-1",
        tenant_id=tenant,
        groups=[],
        permissions=ALL_KEY_PERMISSIONS if permissions is None else permissions,
        auth_strategy=AuthStrategy.JWT,
    )


def _invoke(principal: Principal, method_arn: str) -> str:
    event = {
        "type": "REQUEST",
        "methodArn": method_arn,
        "headers": {"Authorization": "Bearer a.b.c"},
        "requestContext": {"identity": {"sourceIp": "203.0.113.7"}},
    }
    with (
        patch.object(handler_mod, "STRATEGIES", [_FakeJwtStrategy(principal)]),
        patch.object(handler_mod, "_log_audit_event", lambda **_kwargs: None),
        patch("grants_resolver.resolve_grants_context_field", lambda **_kwargs: "[]"),
        patch("grants_resolver.resolve_member_role", lambda *_a, **_k: None),
    ):
        response = handler_mod.handler(event, _FakeLambdaContext())
    statements = response["policyDocument"]["Statement"]
    assert len(statements) == 1, statements
    return statements[0]["Effect"]


GATED = pytest.mark.parametrize("arn", [CREATE_ARN, ROTATE_ARN], ids=["create", "rotate"])
UNGATED = pytest.mark.parametrize(
    "arn", [LIST_ARN, GET_ARN, DELETE_ARN], ids=["list", "get", "delete"]
)


class TestCreateAndRotate:
    @GATED
    def test_allowed_when_api_keys_are_on(self, config, arn):
        config.rows[TENANT_A] = {"api_keys_enabled": True}
        assert _invoke(_user(), arn) == "Allow"

    @GATED
    def test_allowed_when_the_tenant_has_no_stored_value(self, config, arn):
        config.rows[TENANT_A] = {}
        assert _invoke(_user(), arn) == "Allow"

    @GATED
    def test_refused_when_api_keys_are_off(self, config, arn):
        config.rows[TENANT_A] = {"api_keys_enabled": False}
        assert _invoke(_user(), arn) == "Deny"

    @GATED
    def test_refused_when_the_setting_cannot_be_read(self, config, arn):
        config.fail = True
        assert _invoke(_user(), arn) == "Deny"

    @GATED
    @pytest.mark.parametrize("stored", ["true", 1, ["x"]])
    def test_refused_when_the_stored_value_is_not_a_boolean(self, config, arn, stored):
        config.rows[TENANT_A] = {"api_keys_enabled": stored}
        assert _invoke(_user(), arn) == "Deny"

    @GATED
    def test_refused_when_the_user_has_no_tenant(self, config, arn):
        assert _invoke(_user(tenant=""), arn) == "Deny"

    @GATED
    def test_a_user_of_tenant_a_is_not_affected_by_tenant_bs_setting(self, config, arn):
        config.rows[TENANT_A] = {"api_keys_enabled": True}
        config.rows[TENANT_B] = {"api_keys_enabled": False}
        assert _invoke(_user(TENANT_A), arn) == "Allow"
        assert _invoke(_user(TENANT_B), arn) == "Deny"

    @GATED
    def test_a_user_without_the_permission_is_refused_and_the_setting_is_not_read(
        self, config, arn
    ):
        config.rows[TENANT_A] = {"api_keys_enabled": True}
        assert _invoke(_user(permissions=["assets:read"]), arn) == "Deny"
        assert config.reads == 0

    @GATED
    def test_the_permission_check_still_decides_when_the_setting_is_on(self, config, arn):
        config.rows[TENANT_A] = {"api_keys_enabled": True}
        # Holds the other key permissions but not the one this route needs.
        needed = ("auth.apikeys:create", "auth.apikeys:update")
        others = [p for p in ALL_KEY_PERMISSIONS if p not in needed]
        assert _invoke(_user(permissions=others), arn) == "Deny"

    @GATED
    def test_a_switch_off_bites_within_the_cache_window(self, config, arn):
        config.rows[TENANT_A] = {"api_keys_enabled": True}
        assert _invoke(_user(), arn) == "Allow"
        config.rows[TENANT_A] = {"api_keys_enabled": False}
        config.clock.now += 59
        assert _invoke(_user(), arn) == "Allow"  # inside the 60 s cache
        config.clock.now += 2
        assert _invoke(_user(), arn) == "Deny"


class TestListGetDeleteAreNotGated:
    @UNGATED
    def test_still_allowed_when_api_keys_are_off(self, config, arn):
        config.rows[TENANT_A] = {"api_keys_enabled": False}
        assert _invoke(_user(), arn) == "Allow"

    @UNGATED
    def test_still_allowed_when_the_setting_cannot_be_read(self, config, arn):
        config.fail = True
        assert _invoke(_user(), arn) == "Allow"

    @UNGATED
    def test_the_setting_is_not_read_at_all(self, config, arn):
        assert _invoke(_user(), arn) == "Allow"
        assert config.reads == 0

    @UNGATED
    def test_the_permission_check_still_decides(self, config, arn):
        assert _invoke(_user(permissions=[]), arn) == "Deny"


class TestOtherRoutesAreUntouched:
    @pytest.mark.parametrize(
        "setting", [{"api_keys_enabled": False}, "unreadable"], ids=["off", "unreadable"]
    )
    def test_a_route_outside_the_gate_table_ignores_the_setting(self, config, setting):
        if setting == "unreadable":
            config.fail = True
        else:
            config.rows[TENANT_A] = setting
        assert _invoke(_user(), ASSET_ARN) == "Allow"
        assert config.reads == 0

    def test_a_route_outside_the_gate_table_still_needs_its_permission(self, config):
        assert _invoke(_user(permissions=[]), ASSET_ARN) == "Deny"
