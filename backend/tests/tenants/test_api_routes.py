"""Tenants Service unit tests — TenantRepository and MemberRepository.

Tests exercise the repository layer behind the ``/tenants/*`` routes:

TenantRepository (11 tests):
  1. create_tenant persists with correct PK/SK
  2. get_tenant retrieves by tenant_id
  3. list_tenants returns all tenants
  4. list_tenants with status filter returns only matching
  5. update_tenant_name updates the name
  6. update_tenant_limits partial update
  7. update_tenant_settings partial update
  8. update_tenant_branding partial update
  9. set_tenant_status to inactive (deactivate)
 10. set_tenant_status to active (reactivate)
 11. delete_tenant removes the record

MemberRepository (4 tests):
 12. add_member creates membership record
 13. list_members returns members via GSI
 14. remove_member deletes membership
 15. update_member_role changes role

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import boto3
from moto import mock_aws

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

TENANTS_TABLE = "test-tenants-table"
USERS_TABLE = "test-users-table"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_tenants_table():
    """Create the mocked DynamoDB Tenants table."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=TENANTS_TABLE,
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


def _create_users_table():
    """Create the mocked DynamoDB Users table with GSI1 for member listing."""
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


def _tenant_repo():
    from infra.repository import TenantRepository

    return TenantRepository(TENANTS_TABLE)


def _member_repo():
    from infra.repository import MemberRepository

    return MemberRepository(USERS_TABLE)


def _scan(table) -> list[dict]:
    return table.scan().get("Items", [])


# =========================================================================
# 1. create_tenant — persists with correct PK/SK
# =========================================================================


class TestCreateTenant:
    """Create_tenant persists correctly."""

    @mock_aws
    def test_create_tenant_persists_with_correct_pk_sk(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_tenants_table()
        repo = _tenant_repo()

        result = repo.create_tenant({"tenant_id": "t-acme", "name": "Acme Corp"})

        # Repository now returns a Tenant domain model
        assert result.tenant_id == "t-acme"
        assert result.name == "Acme Corp"
        # Provisioning until the content indexes are reconciled (activate_tenant).
        assert result.status == "provisioning"
        assert result.is_default is False

        # Verify the raw DynamoDB item has correct keys
        items = _scan(table)
        assert len(items) == 1
        assert items[0]["PK"] == "TENANT#t-acme"
        assert items[0]["SK"] == "CONFIG"
        assert items[0]["entity_type"] == "TENANT"
        # Business attributes are stored as snake_case
        assert items[0]["tenant_id"] == "t-acme"
        assert items[0]["is_default"] is False


# =========================================================================
# 2. get_tenant — retrieves by tenant_id
# =========================================================================


class TestGetTenant:
    """Get_tenant retrieves by tenant_id."""

    @mock_aws
    def test_get_tenant_returns_existing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        repo.create_tenant({"tenant_id": "t-beta", "name": "Beta Inc"})
        tenant = repo.get_tenant("t-beta")

        assert tenant is not None
        assert tenant.tenant_id == "t-beta"
        assert tenant.name == "Beta Inc"

    @mock_aws
    def test_get_tenant_returns_none_when_not_found(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        assert repo.get_tenant("nonexistent") is None


# =========================================================================
# 3. list_tenants — returns all tenants
# =========================================================================


class TestListTenants:
    """List_tenants returns all tenants."""

    @mock_aws
    def test_list_tenants_returns_all(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        repo.create_tenant({"tenant_id": "t-one", "name": "One"})
        repo.create_tenant({"tenant_id": "t-two", "name": "Two"})
        repo.create_tenant({"tenant_id": "t-three", "name": "Three"})

        tenants = repo.list_tenants()
        ids = {t.tenant_id for t in tenants}

        assert ids == {"t-one", "t-two", "t-three"}


# =========================================================================
# 4. list_tenants with status filter
# =========================================================================


class TestListTenantsStatusFilter:
    """Status filtering on list endpoint."""

    @mock_aws
    def test_list_tenants_filters_by_active(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        repo.create_tenant({"tenant_id": "t-active", "name": "Active"})
        repo.set_tenant_status("t-active", "active")
        repo.create_tenant({"tenant_id": "t-inactive", "name": "Inactive"})
        repo.set_tenant_status("t-inactive", "inactive")

        active = repo.list_tenants(status_filter="active")
        assert len(active) == 1
        assert active[0].tenant_id == "t-active"

    @mock_aws
    def test_list_tenants_filters_by_inactive(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        repo.create_tenant({"tenant_id": "t-active", "name": "Active"})
        repo.create_tenant({"tenant_id": "t-inactive", "name": "Inactive"})
        repo.set_tenant_status("t-inactive", "inactive")

        inactive = repo.list_tenants(status_filter="inactive")
        assert len(inactive) == 1
        assert inactive[0].tenant_id == "t-inactive"


# =========================================================================
# 5. update_tenant_name
# =========================================================================


class TestUpdateTenantName:
    """Update_tenant_name updates the name."""

    @mock_aws
    def test_update_tenant_name(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        repo.create_tenant({"tenant_id": "t-rename", "name": "Old Name"})
        updated = repo.update_tenant_name("t-rename", "New Name")

        assert updated is not None
        assert updated.name == "New Name"

        tenant = repo.get_tenant("t-rename")
        assert tenant.name == "New Name"

    @mock_aws
    def test_update_tenant_name_returns_none_for_missing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        assert repo.update_tenant_name("nonexistent", "Name") is None


# =========================================================================
# 6. update_tenant_limits — partial update
# =========================================================================


class TestUpdateTenantLimits:
    """Update_tenant_limits partial update."""

    @mock_aws
    def test_update_tenant_limits(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        repo.create_tenant(
            {
                "tenant_id": "t-limits",
                "name": "Limits Test",
                "limits": {"max_users": 10, "max_storage_gb": 50},
            }
        )

        updated = repo.update_tenant_limits("t-limits", {"max_users": 200})

        assert updated is not None
        assert updated.limits.max_users == 200


# =========================================================================
# 7. update_tenant_settings — partial update
# =========================================================================


class TestUpdateTenantSettings:
    """Update_tenant_features partial update."""

    @mock_aws
    def test_update_tenant_settings(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        repo.create_tenant(
            {
                "tenant_id": "t-features",
                "name": "Features Test",
                "settings": {
                    "api_keys_enabled": True,
                    "collections_tenant_wide_grants_enabled": False,
                },
            }
        )

        updated = repo.update_tenant_settings(
            "t-features", {"collections_tenant_wide_grants_enabled": True}
        )

        assert updated is not None
        assert updated.settings.collections_tenant_wide_grants_enabled is True
        assert updated.settings.api_keys_enabled is True

    @mock_aws
    def test_a_row_holding_only_the_old_map_gets_a_settings_map_and_ignores_the_old_one(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_tenants_table()
        repo = _tenant_repo()
        table.put_item(
            Item={
                "PK": "TENANT#t-old",
                "SK": "CONFIG",
                "entity_type": "TENANT",
                "tenant_id": "t-old",
                "name": "Old Row",
                "feature_flags": {"api_keys": False},
            }
        )

        before = repo.get_tenant("t-old")
        assert before is not None
        assert before.settings.api_keys_enabled is True  # the old map is not read

        updated = repo.update_tenant_settings("t-old", {"apiKeysEnabled": False})

        assert updated is not None
        assert updated.settings.api_keys_enabled is False
        stored = table.get_item(Key={"PK": "TENANT#t-old", "SK": "CONFIG"})["Item"]
        assert stored["settings"] == {"api_keys_enabled": False}
        assert stored["feature_flags"] == {"api_keys": False}  # left in place, never read

    @mock_aws
    def test_an_unknown_tenant_is_not_created_by_a_settings_update(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_tenants_table()
        repo = _tenant_repo()

        assert repo.update_tenant_settings("nobody", {"apiKeysEnabled": False}) is None
        assert "Item" not in table.get_item(Key={"PK": "TENANT#nobody", "SK": "CONFIG"})


class TestCollectionsTenantWideGrantsSettingRoundTrip:
    """What the Tenants API stores is what Auth and Collections read."""

    @mock_aws
    def test_the_patched_value_is_the_one_the_shared_reader_returns(self):
        import boto3

        from shared_utilities.tenant_settings import TenantSettingsReader

        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()
        repo.create_tenant(
            {"tenant_id": "t-wide", "name": "Wide Test", "settings": {"api_keys_enabled": True}}
        )
        table_name = TENANTS_TABLE
        resource = boto3.resource("dynamodb", region_name="us-east-1")

        assert TenantSettingsReader(resource, table_name).tenant_wide_grants_enabled("t-wide")
        repo.update_tenant_settings("t-wide", {"collectionsTenantWideGrantsEnabled": False})
        assert not TenantSettingsReader(resource, table_name).tenant_wide_grants_enabled("t-wide")
        repo.update_tenant_settings("t-wide", {"collectionsTenantWideGrantsEnabled": True})
        assert TenantSettingsReader(resource, table_name).tenant_wide_grants_enabled("t-wide")


# =========================================================================
# 8. update_tenant_branding — partial update
# =========================================================================


class TestUpdateTenantBranding:
    """Update_tenant_branding partial update."""

    @mock_aws
    def test_update_tenant_branding(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        repo.create_tenant(
            {
                "tenant_id": "t-brand",
                "name": "Branding Test",
                "branding": {"primary_color": "#000", "app_name": "OldApp"},
            }
        )

        updated = repo.update_tenant_branding("t-brand", {"app_name": "NewApp"})

        assert updated is not None
        assert updated.branding.app_name == "NewApp"
        assert updated.branding.primary_color == "#000"


# =========================================================================
# 9. set_tenant_status to inactive (deactivate)
# =========================================================================


class TestDeactivateTenant:
    """Deactivate sets status to inactive."""

    @mock_aws
    def test_deactivate_tenant(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        repo.create_tenant({"tenant_id": "t-deact", "name": "Deactivate Me"})
        result = repo.set_tenant_status("t-deact", "inactive")

        assert result is not None
        assert result.status == "inactive"

        tenant = repo.get_tenant("t-deact")
        assert tenant.status == "inactive"


# =========================================================================
# 10. set_tenant_status to active (reactivate)
# =========================================================================


class TestReactivateTenant:
    """Reactivate sets status back to active."""

    @mock_aws
    def test_reactivate_tenant(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        repo.create_tenant({"tenant_id": "t-react", "name": "Reactivate Me"})
        repo.set_tenant_status("t-react", "inactive")
        result = repo.set_tenant_status("t-react", "active")

        assert result is not None
        assert result.status == "active"

        tenant = repo.get_tenant("t-react")
        assert tenant.status == "active"


# =========================================================================
# 11. delete_tenant — removes the record
# =========================================================================


class TestDeleteTenant:
    """Delete_tenant removes the record."""

    @mock_aws
    def test_delete_tenant_removes_record(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        repo.create_tenant({"tenant_id": "t-delete", "name": "Delete Me"})
        assert repo.get_tenant("t-delete") is not None

        deleted = repo.delete_tenant("t-delete")
        assert deleted is True
        assert repo.get_tenant("t-delete") is None

    @mock_aws
    def test_delete_tenant_returns_false_for_missing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_tenants_table()
        repo = _tenant_repo()

        assert repo.delete_tenant("nonexistent") is False


# =========================================================================
# 12. add_member — creates membership record
# =========================================================================


class TestAddMember:
    """Add_member creates membership record."""

    @mock_aws
    def test_add_member_creates_record(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_users_table()
        repo = _member_repo()

        result = repo.add_member("t-acme", "user-001", role="editor", invited_by="admin-001")

        # Repository now returns a TenantMember domain model
        assert result.user_id == "user-001"
        assert result.tenant_id == "t-acme"
        assert result.role == "editor"
        assert result.invited_by == "admin-001"

        # Verify the raw DynamoDB item has correct keys
        resp = table.get_item(Key={"PK": "USER#user-001", "SK": "MEMBERSHIP#TENANT#t-acme"})
        item = resp.get("Item")
        assert item is not None
        assert item["GSI1PK"] == "TENANT#t-acme"
        assert item["entity_type"] == "TENANT_MEMBERSHIP"


# =========================================================================
# 13. list_members — returns members via GSI
# =========================================================================


class TestListMembers:
    """List_members returns members via GSI."""

    @mock_aws
    def test_list_members_returns_tenant_members(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_users_table()
        repo = _member_repo()

        repo.add_member("t-acme", "user-001", role="admin")
        repo.add_member("t-acme", "user-002", role="viewer")
        repo.add_member("t-other", "user-003", role="editor")

        members, cursor = repo.list_members("t-acme")
        user_ids = {m.user_id for m in members}

        assert user_ids == {"user-001", "user-002"}
        # user-003 belongs to t-other, should not appear

    @mock_aws
    def test_list_members_empty_tenant(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_users_table()
        repo = _member_repo()

        members, cursor = repo.list_members("t-empty")
        assert members == []


# =========================================================================
# 14. remove_member — deletes membership
# =========================================================================


class TestRemoveMember:
    """Remove_member deletes membership."""

    @mock_aws
    def test_remove_member_deletes_record(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_users_table()
        repo = _member_repo()

        repo.add_member("t-acme", "user-001", role="viewer")
        assert repo.get_member("t-acme", "user-001") is not None

        removed = repo.remove_member("t-acme", "user-001")
        assert removed is True
        assert repo.get_member("t-acme", "user-001") is None

    @mock_aws
    def test_remove_member_returns_false_for_missing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_users_table()
        repo = _member_repo()

        assert repo.remove_member("t-acme", "nonexistent") is False


# =========================================================================
# 15. update_member_role — changes role
# =========================================================================


class TestUpdateMemberRole:
    """Update_member_role changes role."""

    @mock_aws
    def test_update_member_role(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_users_table()
        repo = _member_repo()

        repo.add_member("t-acme", "user-001", role="viewer")
        updated = repo.update_member_role("t-acme", "user-001", "admin")

        assert updated is not None
        assert updated.role == "admin"

        member = repo.get_member("t-acme", "user-001")
        assert member.role == "admin"

    @mock_aws
    def test_update_member_role_returns_none_for_missing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_users_table()
        repo = _member_repo()

        assert repo.update_member_role("t-acme", "nonexistent", "admin") is None
