"""Active-tenant switch + membership-loss routing.

Covers the repository-level active-tenant pointer semantics that back the
switch flow: setting, reading, and — the AC #3 fix — CLEARING the pointer when
a user loses their active tenant (rather than forcing ``default``), so the
pre-token path can route to auto-bind / picker / lobby correctly.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

USERS_TABLE = "test-users-table-5-3"


def _create_users_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=USERS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _repo():
    from infra.repository import MemberRepository

    return MemberRepository(USERS_TABLE)


def _member_of(*tenants: str, user_id: str = "u-1"):
    """A repository where ``user_id`` belongs to ``tenants`` (pointers need a membership)."""
    repo = _repo()
    for tenant in tenants:
        repo.add_member(tenant, user_id)
    return repo


class TestActiveTenantPointer:
    @mock_aws
    def test_set_then_get_active_tenant(self):
        _create_users_table()
        repo = _member_of("tenant-a")
        repo.set_active_tenant("u-1", "tenant-a")
        assert repo.get_active_tenant("u-1") == "tenant-a"

    @mock_aws
    def test_switch_overwrites_active_tenant(self):
        _create_users_table()
        repo = _member_of("tenant-a", "tenant-b")
        repo.set_active_tenant("u-1", "tenant-a")
        repo.set_active_tenant("u-1", "tenant-b")
        assert repo.get_active_tenant("u-1") == "tenant-b"

    @mock_aws
    def test_clear_active_tenant_removes_pointer(self):
        # AC #3: clearing yields None (tenant-less) — NOT "default".
        _create_users_table()
        repo = _member_of("tenant-a")
        repo.set_active_tenant("u-1", "tenant-a")
        repo.clear_active_tenant_if("u-1", "tenant-a")
        assert repo.get_active_tenant("u-1") is None

    @mock_aws
    def test_clear_active_tenant_is_idempotent(self):
        _create_users_table()
        repo = _repo()
        # No pointer yet — clearing must not raise.
        assert repo.clear_active_tenant_if("u-nobody", "tenant-a") is False
        assert repo.get_active_tenant("u-nobody") is None

    @mock_aws
    def test_clear_does_not_fabricate_default(self):
        # The AC #3 regression guard: a cleared pointer must be genuinely absent,
        # so the pre-token path routes to auto-bind/picker/lobby rather than
        # granting access to a "default" tenant the user may not belong to.
        _create_users_table()
        repo = _member_of("tenant-a")
        repo.set_active_tenant("u-1", "tenant-a")
        repo.clear_active_tenant_if("u-1", "tenant-a")
        assert repo.get_active_tenant("u-1") != "default"
        assert repo.get_active_tenant("u-1") is None


class TestPointerWritesAreConditional:
    """Member add/remove and invitation accept change the pointer in ONE conditional call.

    The old read-then-write pairs lost updates: a ``get_active_tenant`` that
    failed returned ``None`` and the add overwrote the user's current tenant, and
    a switch between the removal read and delete was wiped out.
    """

    @mock_aws
    def test_set_if_absent_binds_a_tenantless_user(self):
        _create_users_table()
        repo = _member_of("tenant-a")
        assert repo.set_active_tenant_if_absent("u-1", "tenant-a") is True
        assert repo.get_active_tenant("u-1") == "tenant-a"

    @mock_aws
    def test_set_if_absent_keeps_the_current_tenant(self):
        _create_users_table()
        repo = _member_of("tenant-a", "tenant-b")
        repo.set_active_tenant("u-1", "tenant-a")
        assert repo.set_active_tenant_if_absent("u-1", "tenant-b") is False
        assert repo.get_active_tenant("u-1") == "tenant-a"

    @mock_aws
    def test_clear_if_only_clears_the_named_tenant(self):
        _create_users_table()
        repo = _member_of("tenant-a", "tenant-b")
        repo.set_active_tenant("u-1", "tenant-b")  # switched away before removal from a
        assert repo.clear_active_tenant_if("u-1", "tenant-a") is False
        assert repo.get_active_tenant("u-1") == "tenant-b"
        assert repo.clear_active_tenant_if("u-1", "tenant-b") is True
        assert repo.get_active_tenant("u-1") is None

    @mock_aws
    def test_get_active_tenant_propagates_read_errors(self):
        from unittest.mock import patch

        import pytest
        from botocore.exceptions import ClientError

        _create_users_table()
        repo = _repo()

        def boom(**_kwargs):
            raise ClientError({"Error": {"Code": "InternalServerError", "Message": "x"}}, "GetItem")

        with patch.object(repo._table, "get_item", side_effect=boom), pytest.raises(ClientError):
            repo.get_active_tenant("u-1")


class TestPointerRequiresActiveMembership:
    """The pointer is written in one transaction with an active-membership check."""

    @mock_aws
    def test_no_pointer_to_a_tenant_the_user_is_not_in(self):
        import pytest

        from shared_utilities.membership import MembershipNotFoundError

        _create_users_table()
        repo = _repo()
        with pytest.raises(MembershipNotFoundError):
            repo.set_active_tenant("u-1", "tenant-a")
        assert repo.get_active_tenant("u-1") is None

    @mock_aws
    def test_no_pointer_to_a_suspended_membership(self):
        import pytest
        from domain.models import MembershipStatus

        from shared_utilities.membership import MembershipNotActiveError

        _create_users_table()
        repo = _member_of("tenant-a")
        repo.set_member_status(
            "tenant-a", "u-1", MembershipStatus.SUSPENDED, expected={MembershipStatus.ACTIVE}
        )
        with pytest.raises(MembershipNotActiveError):
            repo.set_active_tenant("u-1", "tenant-a")
