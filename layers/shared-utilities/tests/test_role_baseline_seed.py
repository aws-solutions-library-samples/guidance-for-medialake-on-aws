"""Role baseline seeding: each role holds its system set in every tenant.

A member's role (viewer, editor, admin) is their baseline access. The seed
writes, per tenant, a ``ROLE`` principal assignment to the role's system set
and a pre-computed ``RESOLVED_PERMISSIONS`` row that pre-token reads on the
first token. Role ``none`` has neither.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws
from shared_utilities.system_permission_sets import (
    PLATFORM_WILDCARD_SCOPE,
    ROLE_PERMISSION_SETS,
    SYSTEM_EDITOR_ID,
    SYSTEM_VIEWER_ID,
    TENANT_ADMINISTRATORS_ID,
    TENANT_WILDCARD_SCOPE,
    build_system_permission_sets,
    definitions_hash,
    role_pk,
    seed_tenant_system_sets,
)


@pytest.fixture
def table():
    with mock_aws():
        yield boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="permissions",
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


def _get(table, pk: str, sk: str) -> dict | None:
    return table.get_item(Key={"PK": pk, "SK": sk}).get("Item")


def test_the_role_mapping():
    assert ROLE_PERMISSION_SETS == {
        "viewer": SYSTEM_VIEWER_ID,
        "editor": SYSTEM_EDITOR_ID,
        "admin": TENANT_ADMINISTRATORS_ID,
    }
    assert "none" not in ROLE_PERMISSION_SETS


@pytest.mark.parametrize("role", sorted(ROLE_PERMISSION_SETS))
def test_each_role_is_assigned_its_set(table, role):
    seed_tenant_system_sets(table, "t1", is_default=False)
    ps_id = ROLE_PERMISSION_SETS[role]
    item = _get(table, role_pk("t1", role), f"PS_ASSIGNMENT#{ps_id}")
    assert item is not None
    assert item["principal_type"] == "ROLE"
    assert item["principal_id"] == role
    assert item["type"] == "ROLE_PS_ASSIGNMENT"
    # The reverse index the resolution worker fans out on.
    assert item["GSI2PK"] == f"TENANT#t1#PS#{ps_id}"
    assert item["GSI2SK"] == f"ROLE#{role}"


@pytest.mark.parametrize("role", sorted(ROLE_PERMISSION_SETS))
def test_each_role_has_resolved_permissions_matching_its_set(table, role):
    seed_tenant_system_sets(table, "t1", is_default=False)
    item = _get(table, role_pk("t1", role), "RESOLVED_PERMISSIONS")
    assert item is not None
    assert "ttl" not in item  # durable: an expiring row silently strips permissions
    definition = build_system_permission_sets(is_default=False)[ROLE_PERMISSION_SETS[role]]
    assert item["permissions"] == sorted(k for k, v in definition["permissions"].items() if v)


def test_admin_role_has_no_platform_plane_outside_default(table):
    seed_tenant_system_sets(table, "t1", is_default=False)
    item = _get(table, role_pk("t1", "admin"), "RESOLVED_PERMISSIONS")
    assert item["permissions"] == [TENANT_WILDCARD_SCOPE]
    assert PLATFORM_WILDCARD_SCOPE not in item["permissions"]


def test_reseeding_does_not_overwrite_a_recomputed_row(table):
    seed_tenant_system_sets(table, "t1", is_default=False)
    table.update_item(
        Key={"PK": role_pk("t1", "viewer"), "SK": "RESOLVED_PERMISSIONS"},
        UpdateExpression="SET #p = :p",
        ExpressionAttributeNames={"#p": "permissions"},
        ExpressionAttributeValues={":p": ["recomputed:read"]},
    )
    seed_tenant_system_sets(table, "t1", is_default=False)
    assert _get(table, role_pk("t1", "viewer"), "RESOLVED_PERMISSIONS")["permissions"] == [
        "recomputed:read"
    ]


def test_tenants_are_seeded_independently(table):
    seed_tenant_system_sets(table, "t1", is_default=False)
    assert _get(table, role_pk("t2", "viewer"), "RESOLVED_PERMISSIONS") is None


def test_the_definitions_hash_covers_the_role_mapping(monkeypatch):
    import shared_utilities.system_permission_sets as sps

    before = definitions_hash()
    monkeypatch.setitem(sps.ROLE_PERMISSION_SETS, "viewer", SYSTEM_EDITOR_ID)
    assert definitions_hash() != before
