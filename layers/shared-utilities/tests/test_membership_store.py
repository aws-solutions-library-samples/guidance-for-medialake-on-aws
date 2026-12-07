"""MembershipStore: the one writer of membership and active-tenant rows."""

from __future__ import annotations

import os

import boto3
import pytest
from moto import mock_aws
from shared_utilities.membership import (
    MemberRole,
    MembershipExistsError,
    MembershipNotActiveError,
    MembershipNotFoundError,
    MembershipStatus,
    MembershipStore,
    is_active,
    membership_key,
)

TABLE = "test-membership-store"


@pytest.fixture
def store():
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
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
        yield MembershipStore(table)


def _raw(store, user_id, tenant_id):
    return store._table.get_item(Key=membership_key(user_id, tenant_id)).get("Item")


class TestAdd:
    def test_writes_the_canonical_row(self, store):
        item = store.add("u-1", "acme", role="editor", invited_by="admin-1")
        assert item["status"] == "active"
        assert item["role"] == "editor"
        assert item["GSI1PK"] == "TENANT#acme" and item["GSI1SK"] == "MEMBER#u-1"
        assert _raw(store, "u-1", "acme")["invited_by"] == "admin-1"

    def test_role_none_is_allowed_and_unknown_roles_are_not(self, store):
        assert store.add("u-1", "acme", role=MemberRole.NONE)["role"] == "none"
        with pytest.raises(ValueError):
            store.add("u-2", "acme", role="member")

    def test_duplicate_raises_and_ensure_does_not(self, store):
        store.add("u-1", "acme")
        with pytest.raises(MembershipExistsError):
            store.add("u-1", "acme")
        assert store.ensure("u-1", "acme") is False
        assert store.ensure("u-2", "acme") is True

    def test_projection_fields_only(self, store):
        store.add("u-1", "acme", projection={"email": "a@x.com"})
        with pytest.raises(ValueError):
            store.add("u-2", "acme", projection={"role": "admin"})


class TestRoleAndStatus:
    def test_set_role_requires_a_membership(self, store):
        with pytest.raises(MembershipNotFoundError):
            store.set_role("u-1", "acme", "admin")
        store.add("u-1", "acme")
        assert store.set_role("u-1", "acme", "admin")["role"] == "admin"

    def test_suspend_and_reactivate_with_expected_states(self, store):
        store.add("u-1", "acme")
        store.set_status(
            "u-1", "acme", MembershipStatus.SUSPENDED, expected={MembershipStatus.ACTIVE}
        )
        assert not is_active(store.get("u-1", "acme"))
        with pytest.raises(MembershipNotActiveError):
            # Already suspended: suspending again from "active" is refused.
            store.set_status(
                "u-1", "acme", MembershipStatus.SUSPENDED, expected={MembershipStatus.ACTIVE}
            )
        store.set_status(
            "u-1", "acme", MembershipStatus.ACTIVE, expected={MembershipStatus.SUSPENDED}
        )
        assert is_active(store.get("u-1", "acme"))

    def test_a_row_without_status_counts_as_active(self, store):
        store._table.put_item(Item={**membership_key("u-1", "acme"), "tenant_id": "acme"})
        assert is_active(store.get("u-1", "acme"))
        store.set_status(
            "u-1", "acme", MembershipStatus.SUSPENDED, expected={MembershipStatus.ACTIVE}
        )
        assert store.get("u-1", "acme")["status"] == "suspended"

    def test_set_status_on_missing_row(self, store):
        with pytest.raises(MembershipNotFoundError):
            store.set_status("u-1", "acme", "suspended", expected={MembershipStatus.ACTIVE})


class TestProjection:
    def test_never_creates_a_membership(self, store):
        assert store.update_projection("u-1", "acme", {"email": "a@x.com"}) is False
        assert _raw(store, "u-1", "acme") is None

    def test_cannot_set_authority_fields(self, store):
        store.add("u-1", "acme")
        for field in ("role", "status", "tenant_id", "PK"):
            with pytest.raises(ValueError):
                store.update_projection("u-1", "acme", {field: "x"})

    def test_if_absent_keeps_an_existing_value(self, store):
        store.add("u-1", "acme", projection={"enabled": False})
        assert store.update_projection(
            "u-1", "acme", {"enabled": True, "email": "a@x.com"}, if_absent={"enabled"}
        )
        row = _raw(store, "u-1", "acme")
        assert row["enabled"] is False
        assert row["email"] == "a@x.com"

    def test_if_absent_sets_a_missing_value(self, store):
        store.add("u-1", "acme")
        store.update_projection("u-1", "acme", {"enabled": True}, if_absent={"enabled"})
        assert _raw(store, "u-1", "acme")["enabled"] is True

    def test_if_absent_must_name_a_written_field(self, store):
        store.add("u-1", "acme")
        with pytest.raises(ValueError):
            store.update_projection("u-1", "acme", {"email": "a@x.com"}, if_absent={"enabled"})


class TestActivePointer:
    def test_requires_an_active_membership(self, store):
        with pytest.raises(MembershipNotFoundError):
            store.set_active_tenant("u-1", "acme")
        store.add("u-1", "acme")
        store.set_status("u-1", "acme", "suspended")
        with pytest.raises(MembershipNotActiveError):
            store.set_active_tenant("u-1", "acme")
        assert store.get_active_tenant("u-1") is None

    def test_set_and_if_absent(self, store):
        store.add("u-1", "acme")
        store.add("u-1", "globex")
        assert store.set_active_tenant_if_absent("u-1", "acme") is True
        assert store.set_active_tenant_if_absent("u-1", "globex") is False
        assert store.get_active_tenant("u-1") == "acme"
        store.set_active_tenant("u-1", "globex")
        assert store.get_active_tenant("u-1") == "globex"

    def test_remove_clears_only_a_pointer_to_that_tenant(self, store):
        store.add("u-1", "acme")
        store.add("u-1", "globex")
        store.set_active_tenant("u-1", "globex")
        assert store.remove("u-1", "acme") is True
        assert store.get_active_tenant("u-1") == "globex"
        assert store.remove("u-1", "globex") is True
        assert store.get_active_tenant("u-1") is None
        assert store.remove("u-1", "globex") is False


class TestUserWide:
    def test_tenant_ids_and_purge(self, store):
        store.add("u-1", "acme")
        store.add("u-1", "globex")
        store.set_active_tenant("u-1", "acme")
        store._table.put_item(Item={"PK": "USER#u-1", "SK": "OTHER", "x": 1})
        assert sorted(store.tenant_ids_for_user("u-1")) == ["acme", "globex"]
        assert store.purge_user("u-1") == 3
        remaining = store._table.scan()["Items"]
        assert [(i["PK"], i["SK"]) for i in remaining] == [("USER#u-1", "OTHER")]
