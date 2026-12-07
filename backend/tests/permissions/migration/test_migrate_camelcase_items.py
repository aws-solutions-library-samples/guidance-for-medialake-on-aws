"""Unit tests for the camelCase -> snake_case permissions migration.

Same root cause as teams/tenant: legacy seed handlers wrote camelCase items that
the snake_case models/repo cannot read. Affected item types in `<prefix>-dev-permissions`:
- PERMISSION_SET METADATA (`id`/`tenantId`...) -> GET /v1/permission-sets 400.
- RESOLVED_PERMISSIONS (`teamName`...) -> batch_get_resolved_permissions maps to "".
- TEAM_PS_ASSIGNMENT (`permissionSetId`...) -> consistency only (read via keys).

Covers attribute renames per type, structural-key/`permissions`-map preservation,
PERMISSION_SET validating against the real model, idempotency, and migrate().
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from permissions.domain.models import PermissionSet
from permissions.migration.migrate_camelcase_items import (
    _needs_migration,
    migrate,
    to_snake_case_item,
)

TABLE_NAME = "test-permissions-table"

LEGACY_PS = {
    "PK": "TENANT#default#PS#system-viewer",
    "SK": "METADATA",
    "GSI1PK": "TENANT#default#PERMISSION_SETS",
    "GSI1SK": "PS#system-viewer",
    "type": "PERMISSION_SET",
    "id": "system-viewer",
    "tenantId": "default",
    "name": "Viewers",
    "description": "Read-only",
    "permissions": {"assets:read": True, "assets:list": True},
    "status": "active",
    "version": 1,
    "createdBy": "system",
    "updatedBy": "system",
    "createdAt": "2026-06-10T16:52:57Z",
    "updatedAt": "2026-06-10T16:52:57Z",
}

LEGACY_ASSIGNMENT = {
    "PK": "TENANT#default#TEAM#Viewers",
    "SK": "PS_ASSIGNMENT#system-viewer",
    "GSI2PK": "TENANT#default#PS#system-viewer",
    "GSI2SK": "TEAM#Viewers",
    "type": "TEAM_PS_ASSIGNMENT",
    "tenantId": "default",
    "teamName": "Viewers",
    "permissionSetId": "system-viewer",
}

LEGACY_RESOLVED = {
    "PK": "TENANT#default#TEAM#Viewers",
    "SK": "RESOLVED_PERMISSIONS",
    "type": "RESOLVED_PERMISSIONS",
    "tenantId": "default",
    "teamName": "Viewers",
    "permissions": ["assets:read", "assets:list"],
    "sourcePermissionSets": ["system-viewer"],
    "resolvedAt": "2026-06-10T16:52:57Z",
}


def test_permission_set_item_validates_after_conversion():
    result = to_snake_case_item(LEGACY_PS)
    ps = PermissionSet.model_validate(result)
    assert ps.permission_set_id == "system-viewer"
    assert ps.tenant_id == "default"
    assert ps.permissions == {"assets:read": True, "assets:list": True}
    assert ps.created_by == "system"
    for camel in ("id", "tenantId", "createdBy", "updatedAt"):
        assert camel not in result
    # structural keys + permissions map preserved
    assert result["PK"] == LEGACY_PS["PK"]
    assert result["GSI1SK"] == "PS#system-viewer"


def test_assignment_item_converted_keys_and_structural_preserved():
    result = to_snake_case_item(LEGACY_ASSIGNMENT)
    assert result["team_name"] == "Viewers"
    assert result["permission_set_id"] == "system-viewer"
    assert result["tenant_id"] == "default"
    assert result["GSI2PK"] == "TENANT#default#PS#system-viewer"
    assert "teamName" not in result and "permissionSetId" not in result


def test_resolved_item_converted_keys_and_permissions_list_preserved():
    result = to_snake_case_item(LEGACY_RESOLVED)
    assert result["team_name"] == "Viewers"
    assert result["source_permission_sets"] == ["system-viewer"]
    assert result["resolved_at"] == "2026-06-10T16:52:57Z"
    assert result["permissions"] == ["assets:read", "assets:list"]
    assert "teamName" not in result and "sourcePermissionSets" not in result


def test_idempotent_and_needs_migration():
    once = to_snake_case_item(LEGACY_PS)
    assert to_snake_case_item(once) == once
    assert _needs_migration(LEGACY_PS) is True
    assert _needs_migration(LEGACY_ASSIGNMENT) is True
    assert _needs_migration(LEGACY_RESOLVED) is True
    assert _needs_migration(once) is False


@pytest.fixture
def dynamodb_table():
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        table = dynamodb.create_table(
            TableName=TABLE_NAME,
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
        table.meta.client.get_waiter("table_exists").wait(TableName=TABLE_NAME)
        for item in (LEGACY_PS, LEGACY_ASSIGNMENT, LEGACY_RESOLVED):
            table.put_item(Item=item)
        yield table


def test_migrate_rewrites_all_types_in_place_and_is_idempotent(dynamodb_table):
    report = migrate(dynamodb_table)
    assert report["migrated"] == 3

    ps_item = dynamodb_table.get_item(Key={"PK": LEGACY_PS["PK"], "SK": "METADATA"})["Item"]
    PermissionSet.model_validate(ps_item)  # must not raise
    assert "id" not in ps_item and ps_item["permission_set_id"] == "system-viewer"

    resolved = dynamodb_table.get_item(
        Key={"PK": LEGACY_RESOLVED["PK"], "SK": "RESOLVED_PERMISSIONS"}
    )["Item"]
    assert resolved["team_name"] == "Viewers"

    report2 = migrate(dynamodb_table)
    assert report2["migrated"] == 0
    assert report2["skipped"] == 3
