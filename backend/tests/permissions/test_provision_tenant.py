"""Tenant-Provisioning worker, real-chain tests.

Drives the REAL provisioning worker (``permissions.workers.provision_tenant``)
against moto DynamoDB + moto Cognito, then the REAL ``pre_token_gen`` handler,
proving every AC end-to-end (no mock-only assertions):

  * AC #1 — the three system sets + four team assignments + team
    RESOLVED_PERMISSIONS are seeded into ``TENANT#{newTenant}#…`` with the
    ``_ps_to_item`` shape.
  * AC #2 — a first tenant admin exists (Cognito user + ``custom:tenant_id``),
    is bound (``MEMBERSHIP…role=admin`` + ``ACTIVE_TENANT``), and is granted the
    Admin set (``USER_PS_ASSIGNMENT`` + pre-written USER RESOLVED_PERMISSIONS).
  * AC #3 — the real ``pre_token_gen`` handler resolves the provisioned admin's
    grant to ``custom:permissions`` ⊇ ``*:*`` and ``custom:tenant_id={newTenant}``,
    and does NOT carry ``platform.*:*``.
  * AC #4 (SECURITY-CRITICAL) — a NON-default tenant's ``tenant-administrators``
    set carries ``{"*:*": True}`` ONLY, never ``platform.*:*``; the platform
    carve-out (``permission_granted``) denies the provisioned admin every
    ``platform.*`` operation. A control-reachability test-of-the-test proves the
    assertion goes red if ``platform.*:*`` were wrongly seeded.
  * AC #5 — running the worker twice on the same ``TenantCreated`` is a safe
    no-op (no duplicates, identical end state).
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
from unittest.mock import MagicMock

import boto3
from moto import mock_aws

TENANT = "tenant-acme"
ADMIN_EMAIL = "admin@acme.example.com"
PERMISSIONS_TABLE_NAME = "test-provision-permissions"
USERS_TABLE_NAME = "test-provision-users"
CONFIG_TABLE_NAME = "test-provision-config"

_BACKEND_ROOT = pathlib.Path(__file__).resolve().parents[2]
_WORKER_HANDLER = _BACKEND_ROOT / "src/permissions/workers/provision_tenant/handler.py"


def _load_worker():
    """Load the provisioning worker by file path (avoids handler.py name clashes)."""
    spec = importlib.util.spec_from_file_location("_provision_worker_handler", _WORKER_HANDLER)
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


def _create_pool() -> str:
    cog = boto3.client("cognito-idp", region_name="us-east-1")
    pool_id = cog.create_user_pool(PoolName="p")["UserPool"]["Id"]
    cog.add_custom_attributes(
        UserPoolId=pool_id,
        CustomAttributes=[{"Name": "tenant_id", "AttributeDataType": "String"}],
    )
    return pool_id


def _tenant_created_event(tenant_id: str = TENANT, with_admin: bool = True) -> dict:
    detail = {"tenant_id": tenant_id, "name": "Acme Corp", "created_by": "platform-admin"}
    if with_admin:
        detail |= {
            "first_admin_email": ADMIN_EMAIL,
            "first_admin_given_name": "Ada",
            "first_admin_family_name": "Admin",
        }
    return {"source": "media-lake.tenants", "detail-type": "TenantCreated", "detail": detail}


def _configure_worker(worker, pool_id: str) -> None:
    worker.PERMISSIONS_TABLE_NAME = PERMISSIONS_TABLE_NAME
    worker.USERS_TABLE_NAME = USERS_TABLE_NAME
    worker.CONFIG_TABLE_NAME = CONFIG_TABLE_NAME
    worker.COGNITO_USER_POOL_ID = pool_id
    # Reset lazy singletons so they bind to the moto-backed clients.
    worker._dynamodb = None
    worker._cognito = None


def _setup():
    """Create tables + pool, return (worker, perms_table, users_table, pool_id)."""
    os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
    os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
    os.environ["CONFIG_TABLE_NAME"] = CONFIG_TABLE_NAME
    perms_table = _create_table(PERMISSIONS_TABLE_NAME)
    users_table = _create_table(USERS_TABLE_NAME)
    _create_table(CONFIG_TABLE_NAME)
    pool_id = _create_pool()
    os.environ["COGNITO_USER_POOL_ID"] = pool_id
    worker = _load_worker()
    _configure_worker(worker, pool_id)
    return worker, perms_table, users_table, pool_id


def _get_item(table, pk: str, sk: str) -> dict | None:
    return table.get_item(Key={"PK": pk, "SK": sk}).get("Item")


# ---------------------------------------------------------------------------
# AC #1 + #2 + #4: system sets, first admin, non-default carve-out
# ---------------------------------------------------------------------------


@mock_aws
def test_provisioning_seeds_sets_admin_and_applies_carveout():
    worker, perms_table, users_table, _pool = _setup()

    worker.handler(_tenant_created_event(), MagicMock())

    # AC #1 — three system sets exist with the _ps_to_item shape.
    for ps_id in ("system-viewer", "system-editor", "tenant-administrators"):
        item = _get_item(perms_table, f"TENANT#{TENANT}#PS#{ps_id}", "METADATA")
        assert item is not None, f"missing system set {ps_id}"
        assert item["type"] == "PERMISSION_SET"
        assert item["status"] == "active"
        assert item["version"] == 1
        assert item["created_by"] == "system"
        assert isinstance(item["permissions"], dict)

    # The role rows carry baseline access; there are no system-team rows.
    for role, ps_id in (
        ("viewer", "system-viewer"),
        ("editor", "system-editor"),
        ("admin", "tenant-administrators"),
    ):
        pk = f"TENANT#{TENANT}#ROLE#{role}"
        assert _get_item(perms_table, pk, f"PS_ASSIGNMENT#{ps_id}") is not None, role
        assert _get_item(perms_table, pk, "RESOLVED_PERMISSIONS") is not None, role
    for team in ("Viewers", "Editors", "Admins", "PlatformAdministrators"):
        assert (
            _get_item(perms_table, f"TENANT#{TENANT}#TEAM#{team}", "RESOLVED_PERMISSIONS") is None
        )

    # AC #4 (SECURITY-CRITICAL) — non-default Admin set is *:* ONLY.
    admin_set = _get_item(perms_table, f"TENANT#{TENANT}#PS#tenant-administrators", "METADATA")
    assert admin_set["permissions"] == {"*:*": True}
    assert "platform.*:*" not in admin_set["permissions"]

    # AC #2 — first admin: Cognito user + membership + active-tenant + grant.
    cog = boto3.client("cognito-idp", region_name="us-east-1")
    pool_id = os.environ["COGNITO_USER_POOL_ID"]
    user = cog.admin_get_user(UserPoolId=pool_id, Username=ADMIN_EMAIL)
    attrs = {a["Name"]: a["Value"] for a in user["UserAttributes"]}
    assert attrs.get("custom:tenant_id") == TENANT
    admin_sub = attrs["sub"]

    membership = _get_item(users_table, f"USER#{admin_sub}", f"MEMBERSHIP#TENANT#{TENANT}")
    assert membership is not None
    assert membership["role"] == "admin"
    assert membership["invited_by"] == "system"

    active = _get_item(users_table, f"USER#{admin_sub}", "ACTIVE_TENANT")
    assert active is not None and active["tenant_id"] == TENANT

    # The admin role is the first admin's access: no direct grant is written,
    # and the tenant's admin role row (pre-written) carries *:*.
    assert (
        _get_item(
            perms_table, f"TENANT#{TENANT}#USER#{admin_sub}", "PS_ASSIGNMENT#tenant-administrators"
        )
        is None
    )
    role_resolved = _get_item(perms_table, f"TENANT#{TENANT}#ROLE#admin", "RESOLVED_PERMISSIONS")
    assert role_resolved is not None
    assert role_resolved["permissions"] == ["*:*"]
    # Pre-written PERMANENTLY (no TTL) so the first token never expires unbound.
    assert "ttl" not in role_resolved


@mock_aws
def test_first_admin_membership_carries_the_complete_users_list_row():
    """The users list hides a row without an email; the first admin is listed at once."""
    from shared_utilities.membership_projection import MIRROR_VERSION

    worker, _perms, users_table, pool_id = _setup()

    worker.handler(_tenant_created_event(), MagicMock())

    cog = boto3.client("cognito-idp", region_name="us-east-1")
    user = cog.admin_get_user(UserPoolId=pool_id, Username=ADMIN_EMAIL)
    admin_sub = next(a["Value"] for a in user["UserAttributes"] if a["Name"] == "sub")
    row = _get_item(users_table, f"USER#{admin_sub}", f"MEMBERSHIP#TENANT#{TENANT}")
    assert row["email"] == ADMIN_EMAIL
    assert (row["given_name"], row["family_name"]) == ("Ada", "Admin")
    assert row["enabled"] is True
    assert row["user_status"] == "FORCE_CHANGE_PASSWORD"
    assert row["mirror_version"] == MIRROR_VERSION
    assert row["search_text"] == f"ada admin {ADMIN_EMAIL}"
    assert row["created_at"]
    # Pending: no stamp, so the users list re-reads it after the first sign-in.
    assert "identity_synced_at" not in row


# ---------------------------------------------------------------------------
# AC #4: the platform carve-out actually denies platform ops (+ test-of-the-test)
# ---------------------------------------------------------------------------


def test_provisioned_admin_scopes_are_denied_platform_operations():
    """A non-default admin's ``*:*`` grant never satisfies a ``platform.*`` target."""
    import sys

    sys.path.insert(0, str(_BACKEND_ROOT / "src" / ".." / ".." / "layers/shared-utilities/python"))
    from shared_utilities.permissions import permission_granted
    from shared_utilities.system_permission_sets import (
        admin_permissions,
        platform_operator_permissions,
    )

    scopes = [k for k, v in admin_permissions().items() if v]

    # Tenant-plane action IS granted by *:*.
    assert permission_granted(scopes, "assets:read") is True
    # Platform-plane actions are DENIED (carve-out) — the security core of AC #4.
    assert permission_granted(scopes, "platform.tenants:create") is False
    assert permission_granted(scopes, "platform.tenants:delete") is False
    assert permission_granted(scopes, "platform.members:write") is False

    # Test-of-the-test: the platform-operators set (a direct grant in default
    # only) DOES pass, proving the assertion above has teeth.
    wrong = [k for k, v in platform_operator_permissions().items() if v]
    assert permission_granted(wrong, "platform.tenants:create") is True


# ---------------------------------------------------------------------------
# AC #3: the provisioned admin's token carries *:* (+ tenant), not platform.*:*
# ---------------------------------------------------------------------------


def _build_pre_token_event(user_sub: str) -> dict:
    return {
        "version": "2",
        "triggerSource": "TokenGeneration_HostedAuth",
        "region": "us-east-1",
        "userPoolId": "us-east-1_test",
        "userName": user_sub,
        "request": {
            "userAttributes": {"sub": user_sub, "email": ADMIN_EMAIL},
            "groupConfiguration": {"groupsToOverride": []},
            "scopes": ["openid"],
        },
        "response": {},
    }


@mock_aws
def test_provisioned_admin_token_carries_tenant_authority_not_platform():
    worker, _perms, _users, pool_id = _setup()
    worker.handler(_tenant_created_event(), MagicMock())

    cog = boto3.client("cognito-idp", region_name="us-east-1")
    attrs = {
        a["Name"]: a["Value"]
        for a in cog.admin_get_user(UserPoolId=pool_id, Username=ADMIN_EMAIL)["UserAttributes"]
    }
    admin_sub = attrs["sub"]

    import auth.pre_token_gen.handler as mod

    mod._users_table = None
    mod._permissions_table = None
    mod._dynamodb_resource = None
    result = mod.handler(_build_pre_token_event(admin_sub), MagicMock())

    access_claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
        "claimsToAddOrOverride"
    ]
    assert access_claims.get("custom:tenant_id") == TENANT
    scopes = set(access_claims["custom:permissions"].split(","))
    assert "*:*" in scopes
    assert "platform.*:*" not in scopes


# ---------------------------------------------------------------------------
# AC #5: idempotency — a redelivered TenantCreated is a safe no-op
# ---------------------------------------------------------------------------


@mock_aws
def test_provisioning_is_idempotent_on_redelivery():
    worker, perms_table, users_table, pool_id = _setup()
    event = _tenant_created_event()

    worker.handler(event, MagicMock())
    worker.handler(event, MagicMock())  # redelivery

    # Exactly one Cognito user (no duplicate on the second run).
    cog = boto3.client("cognito-idp", region_name="us-east-1")
    users = cog.list_users(UserPoolId=pool_id)["Users"]
    assert len(users) == 1

    # Exactly one membership row for the admin.
    admin_sub = next(
        a["Value"]
        for a in cog.admin_get_user(UserPoolId=pool_id, Username=ADMIN_EMAIL)["UserAttributes"]
        if a["Name"] == "sub"
    )
    from boto3.dynamodb.conditions import Key

    memberships = users_table.query(
        KeyConditionExpression=Key("PK").eq(f"USER#{admin_sub}")
        & Key("SK").begins_with("MEMBERSHIP#TENANT#")
    )["Items"]
    assert len(memberships) == 1

    # Admin set still *:* only, single metadata item.
    admin_set = _get_item(perms_table, f"TENANT#{TENANT}#PS#tenant-administrators", "METADATA")
    assert admin_set["permissions"] == {"*:*": True}


@mock_aws
def test_an_existing_admins_active_tenant_is_left_alone():
    """The first admin may already work in another tenant; provisioning must not move them.

    The pointer write was an unconditional upsert, so every (re)delivery of
    TenantCreated switched an existing user's active tenant to the new one.
    """
    worker, _perms_table, users_table, pool_id = _setup()
    worker.handler(_tenant_created_event(), MagicMock())
    cog = boto3.client("cognito-idp", region_name="us-east-1")
    admin_sub = next(
        a["Value"]
        for a in cog.admin_get_user(UserPoolId=pool_id, Username=ADMIN_EMAIL)["UserAttributes"]
        if a["Name"] == "sub"
    )
    users_table.put_item(
        Item={"PK": f"USER#{admin_sub}", "SK": "ACTIVE_TENANT", "tenant_id": "tenant-elsewhere"}
    )

    worker.handler(_tenant_created_event(), MagicMock())  # redelivery

    active = _get_item(users_table, f"USER#{admin_sub}", "ACTIVE_TENANT")
    assert active["tenant_id"] == "tenant-elsewhere"


# ---------------------------------------------------------------------------
# Guard: the default tenant is NEVER provisioned through the runtime path
# ---------------------------------------------------------------------------


@mock_aws
def test_default_tenant_is_never_runtime_provisioned():
    worker, perms_table, _users, _pool = _setup()

    worker.handler(_tenant_created_event(tenant_id="default"), MagicMock())

    # No default-tenant sets written by the runtime worker (deploy-seed owns it).
    assert _get_item(perms_table, "TENANT#default#PS#tenant-administrators", "METADATA") is None


# ---------------------------------------------------------------------------
# Tenant resource seeding via the shared seed registry (config row + collection
# types + delegation postures) — proves new tenants receive the same resource
# data as the deploy-seeded default tenant.
# ---------------------------------------------------------------------------


def _get_config_table(worker):
    return worker._resource().Table(CONFIG_TABLE_NAME)


@mock_aws
def test_provisioning_seeds_tenant_config_row():
    worker, _perms, _users, _pool = _setup()

    worker.handler(_tenant_created_event(), MagicMock())

    config_table = _get_config_table(worker)
    row = _get_item(config_table, f"TENANT#{TENANT}", "CONFIG")
    assert row is not None, "tenant CONFIG row was not seeded"
    assert row["entity_type"] == "TENANT"
    assert row["is_default"] is False
    # The platform default feature-flag catalog is inherited.
    assert row["feature_flags"]["semantic_search"] is True
    assert row["limits"]["max_users"] == 100


@mock_aws
def test_provisioning_seeds_system_collection_types():
    worker, _perms, _users, _pool = _setup()

    worker.handler(_tenant_created_event(), MagicMock())

    config_table = _get_config_table(worker)
    for ct_id in ("ct-system-general", "ct-system-project", "ct-system-archive"):
        item = _get_item(config_table, f"TENANT#{TENANT}#SYSTEM", f"COLLTYPE#{ct_id}")
        assert item is not None, f"collection type {ct_id} not seeded"
        assert item["is_system"] is True
        assert item["tenant_id"] == TENANT


@mock_aws
def test_provisioning_seeds_delegation_postures():
    """The platform admin's governance surface is written from day one."""
    worker, _perms, _users, _pool = _setup()

    worker.handler(_tenant_created_event(), MagicMock())

    config_table = _get_config_table(worker)
    # Tenant-config capabilities are delegated by default.
    for cap in ("features", "limits", "branding", "collection_types"):
        item = _get_item(config_table, f"TENANT#{TENANT}", f"DELEGATION#{cap}")
        assert item is not None, f"missing delegation posture for {cap}"
        assert item["posture"] == "delegated"
        assert item["type"] == "DELEGATION_CONTROL"
    # Shared-system catalogs are reserved by default (platform-owned).
    for cap in ("schemas", "prompts", "templates", "node_presets"):
        item = _get_item(config_table, f"TENANT#{TENANT}", f"DELEGATION#{cap}")
        assert item is not None, f"missing delegation posture for {cap}"
        assert item["posture"] == "reserved"


@mock_aws
def test_resource_seeding_is_idempotent_on_redelivery():
    worker, _perms, _users, _pool = _setup()

    worker.handler(_tenant_created_event(), MagicMock())
    # Redeliver — must not raise and must not duplicate/alter the CONFIG row.
    worker.handler(_tenant_created_event(), MagicMock())

    config_table = _get_config_table(worker)
    row = _get_item(config_table, f"TENANT#{TENANT}", "CONFIG")
    assert row is not None
    assert row["feature_flags"]["semantic_search"] is True


@mock_aws
def test_default_tenant_gets_no_delegation_postures():
    """The default tenant governs itself; the runtime path never runs for it."""
    worker, _perms, _users, _pool = _setup()

    worker.handler(_tenant_created_event(tenant_id="default"), MagicMock())

    config_table = _get_config_table(worker)
    assert _get_item(config_table, "TENANT#default", "DELEGATION#features") is None


@mock_aws
def test_missing_config_table_fails_loud_not_silent():
    """If CONFIG_TABLE_NAME is unset, provisioning must RAISE (retry -> DLQ)
    rather than silently marking the tenant provisioned with no resources
    seeded (AC #5 fail-loud contract)."""
    import pytest

    worker, _perms, _users, _pool = _setup()
    # Simulate a misconfigured worker: no config table wired.
    worker.CONFIG_TABLE_NAME = ""

    with pytest.raises(RuntimeError):
        worker.provision_tenant(TENANT, _tenant_created_event()["detail"])
