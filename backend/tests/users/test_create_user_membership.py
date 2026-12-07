"""UsersService.create_user establishes the tenant membership.

Regression for the lockout bug where ``POST /users`` created the Cognito
principal but never wrote ``PK=USER#{sub}, SK=MEMBERSHIP#TENANT#{t}`` — the
row the pre-token-generation Lambda reads (sole-membership auto-bind) to mint
``custom:tenant_id`` / ``custom:permissions`` into the access token. Without
it every API-created user's token carried no tenant claim and the edge
authorizer fail-closed every request.

Contract under test:
- create_user writes the membership synchronously, with the creating admin as
  ``invited_by``.
- A membership-write failure fails the create AND compensates by deleting the
  just-created Cognito user (no tenant-less principal may exist).
- A failed Cognito rollback still propagates the original failure.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

# The users domain uses bare imports (bundled Lambda); add its src root.
_USERS_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "users")
if _USERS_ROOT not in sys.path:
    sys.path.insert(0, _USERS_ROOT)

from domain.services import UsersService  # noqa: E402


class _FakeCognito:
    def __init__(self, user_id: str = "u-new") -> None:
        self._user_id = user_id
        self.deleted: list[str] = []

    def create_user(self, email, tenant_id, given_name=None, family_name=None):
        return {
            "user_id": self._user_id,
            "email": email,
            "user_status": "FORCE_CHANGE_PASSWORD",
            "enabled": True,
            "created_at": "2026-01-01T00:00:00Z",
        }

    def delete_user(self, username):
        self.deleted.append(username)

    def add_user_to_group(self, email, team):  # pragma: no cover
        pass


class _RecordingRepo:
    def __init__(self) -> None:
        self.memberships: list[dict[str, Any]] = []
        self.profiles: list[dict[str, Any]] = []

    def add_tenant_membership(
        self,
        user_id,
        tenant_id,
        role="viewer",
        invited_by=None,
        email=None,
        given_name=None,
        family_name=None,
        enabled=None,
        user_status=None,
    ):
        self.memberships.append(
            {
                "user_id": user_id,
                "tenant_id": tenant_id,
                "role": role,
                "invited_by": invited_by,
                "email": email,
                "given_name": given_name,
                "family_name": family_name,
                "enabled": enabled,
                "user_status": user_status,
            }
        )

    def save_profile(self, user_id, display_name, email=None, tenant_id=None):
        self.profiles.append({"user_id": user_id})
        return {}


def test_create_user_writes_tenant_membership():
    repo = _RecordingRepo()
    cognito = _FakeCognito()
    UsersService(repository=repo, cognito_client=cognito).create_user(
        email="alice@example.com",
        tenant_id="acme",
        admin_user_id="admin-1",
    )
    assert repo.memberships == [
        {
            "user_id": "u-new",
            "tenant_id": "acme",
            "role": "viewer",
            "invited_by": "admin-1",
            "email": "alice@example.com",
            "given_name": None,
            "family_name": None,
            "enabled": True,
            "user_status": "FORCE_CHANGE_PASSWORD",
        }
    ]
    assert cognito.deleted == []


def test_create_user_mirrors_identity_onto_membership_for_the_list():
    """The membership row is what the tenant user list queries (GSI1).

    Identity attributes are written at create time so a new user is listable and
    status-filterable immediately, instead of waiting for the hydration backfill
    to notice a row with no ``email``.
    """
    repo = _RecordingRepo()
    UsersService(repository=repo, cognito_client=_FakeCognito()).create_user(
        email="alice@example.com",
        tenant_id="acme",
        admin_user_id="admin-1",
        given_name="Alice",
        family_name="Smith",
    )
    membership = repo.memberships[0]
    assert membership["email"] == "alice@example.com"
    assert membership["given_name"] == "Alice"
    assert membership["family_name"] == "Smith"
    assert membership["enabled"] is True
    # A freshly invited user has not signed in yet.
    assert membership["user_status"] == "FORCE_CHANGE_PASSWORD"


def test_membership_write_failure_fails_create_and_rolls_back_cognito():
    class _FailingRepo(_RecordingRepo):
        def add_tenant_membership(self, *a, **k):
            raise RuntimeError("ddb down")

    cognito = _FakeCognito()
    with pytest.raises(RuntimeError, match="ddb down"):
        UsersService(repository=_FailingRepo(), cognito_client=cognito).create_user(
            email="bob@example.com",
            tenant_id="acme",
            admin_user_id="admin-1",
        )
    # Fail closed: the tenant-less Cognito principal must not survive.
    assert cognito.deleted == ["bob@example.com"]


def test_membership_failure_propagates_even_when_rollback_fails():
    from botocore.exceptions import ClientError

    class _FailingRepo(_RecordingRepo):
        def add_tenant_membership(self, *a, **k):
            raise RuntimeError("ddb down")

    class _StubbornCognito(_FakeCognito):
        def delete_user(self, username):
            raise ClientError(
                {"Error": {"Code": "InternalErrorException", "Message": "boom"}},
                "AdminDeleteUser",
            )

    with pytest.raises(RuntimeError, match="ddb down"):
        UsersService(repository=_FailingRepo(), cognito_client=_StubbornCognito()).create_user(
            email="carol@example.com",
            tenant_id="acme",
            admin_user_id="admin-1",
        )


def test_membership_written_before_profile_and_teams():
    """Ordering: membership (access-critical) lands before best-effort extras."""
    order: list[str] = []

    class _OrderRepo(_RecordingRepo):
        def add_tenant_membership(self, *a, **k):
            order.append("membership")

        def save_profile(self, *a, **k):
            order.append("profile")
            return {}

    UsersService(repository=_OrderRepo(), cognito_client=_FakeCognito()).create_user(
        email="dave@example.com",
        tenant_id="acme",
        admin_user_id="admin-1",
    )
    assert order == ["membership", "profile"]


# ---------------------------------------------------------------------------
# Repository: add_tenant_membership row shape + idempotency (moto)
# ---------------------------------------------------------------------------

import os  # noqa: E402

import boto3  # noqa: E402
from moto import mock_aws  # noqa: E402

_SRC = str(Path(__file__).resolve().parents[2] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

_TABLE = "test-users-membership"


def _create_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=_TABLE,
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


@mock_aws
def test_add_tenant_membership_writes_pretoken_compatible_row():
    """The row must match what pre-token-gen + MemberRepository read/write."""
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    table = _create_table()
    from users.infra.repositories import UserRepository

    repo = UserRepository(table_name=_TABLE, tenant_id="acme")
    repo.add_tenant_membership(user_id="u-1", tenant_id="acme", invited_by="admin-1")

    item = table.get_item(Key={"PK": "USER#u-1", "SK": "MEMBERSHIP#TENANT#acme"}).get("Item")
    assert item is not None, "membership row missing at the pre-token-gen key"
    assert item["GSI1PK"] == "TENANT#acme"
    assert item["GSI1SK"] == "MEMBER#u-1"
    assert item["entity_type"] == "TENANT_MEMBERSHIP"
    assert item["role"] == "viewer"
    assert item["invited_by"] == "admin-1"
    assert item["tenant_id"] == "acme"
    assert item["user_id"] == "u-1"


@mock_aws
def test_add_tenant_membership_is_idempotent():
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    table = _create_table()
    from users.infra.repositories import UserRepository

    repo = UserRepository(table_name=_TABLE, tenant_id="acme")
    repo.add_tenant_membership(user_id="u-1", tenant_id="acme", invited_by="admin-1")
    original = table.get_item(Key={"PK": "USER#u-1", "SK": "MEMBERSHIP#TENANT#acme"})["Item"]
    # Replay must not raise and must not clobber the original row.
    repo.add_tenant_membership(user_id="u-1", tenant_id="acme", invited_by="admin-2")
    after = table.get_item(Key={"PK": "USER#u-1", "SK": "MEMBERSHIP#TENANT#acme"})["Item"]
    assert after == original


# ---------------------------------------------------------------------------
# Route helper: target-tenant resolution
# ---------------------------------------------------------------------------


class _Ctx:
    def __init__(self, tenant_id: str | None, perms: set[str] | None = None) -> None:
        self.tenant_id = tenant_id
        self._perms = perms or set()

    def has_permission(self, perm: str) -> bool:
        return perm in self._perms


def _resolve(ctx, requested):
    _API_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "users" / "api")
    if _API_ROOT not in sys.path:
        sys.path.insert(0, _API_ROOT)
    from routes.admin_users import _resolve_target_tenant

    return _resolve_target_tenant(ctx, requested)


def test_resolve_defaults_to_token_tenant():
    assert _resolve(_Ctx("acme"), None) == "acme"


def test_resolve_accepts_explicit_own_tenant():
    assert _resolve(_Ctx("acme"), "acme") == "acme"


def test_resolve_cross_tenant_denied_for_tenant_admin():
    from shared_utilities.exceptions import ForbiddenError

    with pytest.raises(ForbiddenError):
        _resolve(_Ctx("acme"), "globex")


def test_resolve_cross_tenant_allowed_with_platform_authority():
    assert _resolve(_Ctx("acme", {"platform.users:create"}), "globex") == "globex"


def test_resolve_no_tenant_anywhere_is_validation_error():
    from shared_utilities.exceptions import ValidationError

    with pytest.raises(ValidationError):
        _resolve(_Ctx(None), None)


# ---------------------------------------------------------------------------
# Delete cascade: identity rows (memberships + active tenant) must not survive
# ---------------------------------------------------------------------------


@mock_aws
def test_cascade_delete_user_erases_membership_and_active_tenant():
    """Global-identity delete leaves no USER#{u} rows behind."""
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    table = _create_table()
    from users.infra.repositories import UserRepository

    repo = UserRepository(table_name=_TABLE, tenant_id="acme")
    # Tenant-scoped rows (profile) + user-centric identity rows.
    repo.save_profile("u-1", display_name="U One", email="u1@example.com")
    repo.add_tenant_membership(user_id="u-1", tenant_id="acme", invited_by="admin-1")
    table.put_item(Item={"PK": "USER#u-1", "SK": "ACTIVE_TENANT", "tenant_id": "acme"})

    deleted = repo.cascade_delete_user("acme", "u-1")

    assert deleted == 3  # profile + membership + active-tenant pointer
    remaining = table.scan()["Items"]
    assert remaining == [], f"rows survived the cascade: {remaining}"
