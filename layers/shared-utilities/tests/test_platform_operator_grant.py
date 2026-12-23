"""The platform plane is a direct grant, separate from tenant admin.

``tenant-administrators`` (what the ``admin`` role maps to) carries ``*:*`` in
every tenant, ``default`` included. Only ``platform-operators`` carries
``platform.*:*``; it exists only in ``default`` and is granted directly to a
user, so making someone admin of ``default`` does not make them a platform
operator.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws
from shared_utilities.permissions import permission_granted
from shared_utilities.system_permission_sets import (
    PLATFORM_OPERATORS_ID,
    ROLE_PERMISSION_SETS,
    TENANT_ADMINISTRATORS_ID,
    grant_platform_operator,
    role_pk,
    seed_tenant_system_sets,
    user_pk,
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


def _get(table, pk, sk):
    return table.get_item(Key={"PK": pk, "SK": sk}).get("Item")


def test_admin_of_default_is_not_a_platform_operator(table):
    seed_tenant_system_sets(table, "default", is_default=True)
    assert ROLE_PERMISSION_SETS["admin"] == TENANT_ADMINISTRATORS_ID
    admin_scopes = _get(table, role_pk("default", "admin"), "RESOLVED_PERMISSIONS")["permissions"]
    assert admin_scopes == ["*:*"]
    assert permission_granted(admin_scopes, "platform.tenants:create") is False


def test_platform_operators_is_seeded_only_in_default(table):
    seed_tenant_system_sets(table, "default", is_default=True)
    seed_tenant_system_sets(table, "t1", is_default=False)
    assert _get(table, f"TENANT#default#PS#{PLATFORM_OPERATORS_ID}", "METADATA") is not None
    assert _get(table, f"TENANT#t1#PS#{PLATFORM_OPERATORS_ID}", "METADATA") is None


def test_the_grant_writes_an_assignment_and_a_first_token_row(table):
    grant_platform_operator(table, "u-1")

    assignment = _get(table, user_pk("default", "u-1"), f"PS_ASSIGNMENT#{PLATFORM_OPERATORS_ID}")
    assert assignment["principal_type"] == "USER"
    assert assignment["GSI2PK"] == f"TENANT#default#PS#{PLATFORM_OPERATORS_ID}"
    assert assignment["GSI2SK"] == "USER#u-1"

    resolved = _get(table, user_pk("default", "u-1"), "RESOLVED_PERMISSIONS")
    # The platform plane, and Console's entry permission by name: the platform wildcard matches
    # no ``spaces.<id>:open``.
    assert resolved["permissions"] == ["platform.*:*", "spaces.console:open"]
    assert "ttl" not in resolved
    assert permission_granted(resolved["permissions"], "platform.tenants:create") is True
    assert permission_granted(resolved["permissions"], "spaces.console:open") is True
    assert permission_granted(resolved["permissions"], "spaces.agents:open") is False


def test_the_grant_is_idempotent_and_keeps_an_existing_resolved_row(table):
    table.put_item(
        Item={
            "PK": user_pk("default", "u-1"),
            "SK": "RESOLVED_PERMISSIONS",
            "permissions": ["reviews:create"],
        }
    )
    grant_platform_operator(table, "u-1")
    grant_platform_operator(table, "u-1")
    # The worker recomputes the row on the next permission event; the seed never
    # overwrites what is there.
    assert _get(table, user_pk("default", "u-1"), "RESOLVED_PERMISSIONS")["permissions"] == [
        "reviews:create"
    ]
    assert _get(table, user_pk("default", "u-1"), f"PS_ASSIGNMENT#{PLATFORM_OPERATORS_ID}")
