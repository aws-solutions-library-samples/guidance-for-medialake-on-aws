"""Unit tests for SatelliteRepository.

Tests CRUD operations for SatelliteRecord and CrossAccountRegistration
against a moto-mocked DynamoDB table.

Under the snake_case backend refactor (Config domain), the repository stores
business attributes in snake_case while preserving PK/SK/GSI structural keys
as UPPERCASE. The repository accepts either snake_case or camelCase input
keys at write time (they are normalized to snake_case before storage) and
always returns snake_case dicts on read.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

TABLE_NAME = "test-config-table"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_table():
    """Create the mocked Config DynamoDB table."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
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


def _make_repo():
    """Create a SatelliteRepository instance."""
    from config.infra.satellite_repository import SatelliteRepository

    return SatelliteRepository(table_name=TABLE_NAME)


def _sample_satellite(
    tenant_id: str = "t-001",
    region: str = "eu-west-1",
    account_id: str = "222222222222",
    satellite_id: str = "sat-abc123",
    status: str = "provisioning",
    sat_type: str = "same-account",
) -> dict:
    # Use snake_case business keys (post-refactor storage shape).
    return {
        "tenant_id": tenant_id,
        "region": region,
        "account_id": account_id,
        "satellite_id": satellite_id,
        "type": sat_type,
        "status": status,
        "display_name": "EU Ireland",
        "managed_by": "app",
        "layer_sync_status": "current",
        "artifact_sync_status": "current",
        "active_connectors": 0,
        "active_pipelines": 0,
    }


def _sample_registration(
    tenant_id: str = "t-001",
    registration_id: str = "reg-001",
    target_account_id: str = "333333333333",
) -> dict:
    return {
        "tenant_id": tenant_id,
        "registration_id": registration_id,
        "target_account_id": target_account_id,
        "regions": ["us-east-1", "eu-west-1"],
        "enabled_services": ["connectors", "pipelines"],
        "external_id": "ext-abc-123",
        "template_version": "1.0.0",
        "status": "pending",
    }


# ===========================================================================
# Satellite CRUD
# ===========================================================================


class TestSatelliteCreate:
    """Test satellite record creation."""

    @mock_aws
    def test_create_satellite_succeeds(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        item = repo.create_satellite(_sample_satellite())
        assert item["PK"] == "TENANT#t-001"
        assert item["SK"] == "SATELLITE#region#eu-west-1#account#222222222222"
        assert item["entity_type"] == "SATELLITE"
        assert item["satellite_id"] == "sat-abc123"
        assert "created_at" in item
        assert "updated_at" in item

    @mock_aws
    def test_create_satellite_accepts_camel_case_input(self):
        """Legacy camelCase input payloads are normalized to snake_case."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        camel_payload = {
            "tenantId": "t-camel",
            "region": "us-west-2",
            "accountId": "444444444444",
            "satelliteId": "sat-camel-1",
            "type": "same-account",
            "status": "pending",
            "displayName": "Camel Region",
            "managedBy": "app",
            "layerSyncStatus": "current",
            "artifactSyncStatus": "current",
            "activeConnectors": 0,
            "activePipelines": 0,
        }
        item = repo.create_satellite(camel_payload)
        # Storage uses snake_case
        assert item["tenant_id"] == "t-camel"
        assert item["account_id"] == "444444444444"
        assert item["satellite_id"] == "sat-camel-1"
        assert item["display_name"] == "Camel Region"
        # No camelCase keys leaked into storage
        assert "tenantId" not in item
        assert "accountId" not in item

    @mock_aws
    def test_a_decommissioned_record_can_be_registered_again(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        repo = _make_repo()
        first = repo.create_satellite(_sample_satellite())
        table.update_item(
            Key={"PK": first["PK"], "SK": first["SK"]},
            UpdateExpression="SET #s = :d",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":d": "decommissioned"},
        )
        again = repo.create_satellite({**_sample_satellite(), "satellite_id": "sat-new"})
        assert again["satellite_id"] == "sat-new"

    @mock_aws
    def test_a_record_that_still_hosts_a_location_is_never_replaced(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        repo = _make_repo()
        first = repo.create_satellite(_sample_satellite())
        table.update_item(
            Key={"PK": first["PK"], "SK": first["SK"]},
            UpdateExpression="SET #s = :d, model_runtime = :m",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":d": "failed", ":m": {"location_id": "loc-x"}},
        )
        with pytest.raises(ClientError):
            repo.create_satellite({**_sample_satellite(), "satellite_id": "sat-new"})

    @mock_aws
    def test_create_duplicate_raises(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(_sample_satellite())
        with pytest.raises(ClientError):
            repo.create_satellite(_sample_satellite())

    @pytest.mark.parametrize("old_status", ["decommissioned", "failed"])
    @mock_aws
    def test_a_decommissioned_or_failed_record_is_replaced(self, old_status):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        old = {**_sample_satellite(satellite_id="sat-old", status=old_status), "layers": ["x"]}
        repo.create_satellite(old)

        repo.create_satellite(_sample_satellite(satellite_id="sat-new", status="provisioning"))

        stored = repo.get_satellite("t-001", "eu-west-1", "222222222222")
        assert stored["satellite_id"] == "sat-new"
        assert stored["status"] == "provisioning"
        # The put replaces the whole item: nothing from the old record survives.
        assert "layers" not in stored

    @pytest.mark.parametrize("old_status", ["active", "provisioning"])
    @mock_aws
    def test_a_live_record_still_blocks_registration(self, old_status):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(_sample_satellite(satellite_id="sat-old", status=old_status))
        with pytest.raises(ClientError) as exc:
            repo.create_satellite(_sample_satellite(satellite_id="sat-new"))
        assert exc.value.response["Error"]["Code"] == "ConditionalCheckFailedException"


class TestSatelliteGet:
    """Test satellite record retrieval."""

    @mock_aws
    def test_get_satellite_returns_item(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(_sample_satellite())
        item = repo.get_satellite("t-001", "eu-west-1", "222222222222")
        assert item is not None
        assert item["satellite_id"] == "sat-abc123"

    @mock_aws
    def test_get_satellite_returns_none_for_missing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        item = repo.get_satellite("t-001", "us-west-2", "111111111111")
        assert item is None

    @mock_aws
    def test_get_satellite_by_id_returns_item(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(_sample_satellite())
        item = repo.get_satellite_by_id("t-001", "sat-abc123")
        assert item is not None
        assert item["region"] == "eu-west-1"

    @mock_aws
    def test_get_satellite_by_id_returns_none_for_missing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        item = repo.get_satellite_by_id("t-001", "sat-nonexistent")
        assert item is None

    @mock_aws
    def test_get_satellite_by_id_finds_every_region_not_just_the_first(self):
        """With 2+ satellites, every id must resolve — not only the one whose
        SK (SATELLITE#region#...) happens to sort first."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        # ap-southeast-2 < eu-west-1 < us-west-2 in SK order.
        repo.create_satellite(_sample_satellite(region="ap-southeast-2", satellite_id="sat-ap"))
        repo.create_satellite(_sample_satellite(region="eu-west-1", satellite_id="sat-eu"))
        repo.create_satellite(_sample_satellite(region="us-west-2", satellite_id="sat-us"))

        for sat_id, region in (
            ("sat-ap", "ap-southeast-2"),
            ("sat-eu", "eu-west-1"),
            ("sat-us", "us-west-2"),
        ):
            item = repo.get_satellite_by_id("t-001", sat_id)
            assert item is not None, f"{sat_id} not found"
            assert item["region"] == region


class TestSatelliteList:
    """Test satellite listing and tenant isolation."""

    @mock_aws
    def test_list_returns_all_satellites_for_tenant(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(_sample_satellite(satellite_id="sat-1", region="eu-west-1"))
        repo.create_satellite(_sample_satellite(satellite_id="sat-2", region="ap-southeast-1"))
        items = repo.list_satellites_by_tenant("t-001")
        assert len(items) == 2

    @mock_aws
    def test_list_returns_empty_for_no_satellites(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        items = repo.list_satellites_by_tenant("t-empty")
        assert items == []

    @mock_aws
    def test_list_does_not_include_other_tenants(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(_sample_satellite(tenant_id="t-001"))
        repo.create_satellite(_sample_satellite(tenant_id="t-002", satellite_id="sat-other"))
        items = repo.list_satellites_by_tenant("t-001")
        assert len(items) == 1
        assert items[0]["tenant_id"] == "t-001"


class TestSatelliteUpdate:
    """Test satellite status and partial updates."""

    @mock_aws
    def test_update_status(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(_sample_satellite())
        updated = repo.update_satellite_status("t-001", "eu-west-1", "222222222222", "active")
        assert updated is not None
        assert updated["status"] == "active"

    @mock_aws
    def test_update_status_returns_none_for_missing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        result = repo.update_satellite_status("t-001", "us-west-2", "111111111111", "active")
        assert result is None

    @mock_aws
    def test_update_satellite_partial(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(_sample_satellite())
        updated = repo.update_satellite(
            "t-001",
            "eu-west-1",
            "222222222222",
            {"display_name": "Updated Name", "active_connectors": 5},
        )
        assert updated is not None
        assert updated["display_name"] == "Updated Name"
        assert updated["active_connectors"] == 5

    @mock_aws
    def test_update_satellite_accepts_camel_case_updates(self):
        """Legacy camelCase update keys are normalized to snake_case attrs."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(_sample_satellite())
        updated = repo.update_satellite(
            "t-001",
            "eu-west-1",
            "222222222222",
            {"displayName": "Legacy Name", "activeConnectors": 7},
        )
        assert updated is not None
        assert updated["display_name"] == "Legacy Name"
        assert updated["active_connectors"] == 7
        # Storage must not contain camelCase keys
        assert "displayName" not in updated
        assert "activeConnectors" not in updated

    @mock_aws
    def test_update_satellite_with_reserved_word(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(_sample_satellite())
        updated = repo.update_satellite(
            "t-001",
            "eu-west-1",
            "222222222222",
            {"status": "active", "type": "cross-account-same-region"},
        )
        assert updated is not None
        assert updated["status"] == "active"
        assert updated["type"] == "cross-account-same-region"

    @mock_aws
    def test_update_satellite_empty_updates_returns_current(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(_sample_satellite())
        result = repo.update_satellite("t-001", "eu-west-1", "222222222222", {})
        assert result is not None
        assert result["satellite_id"] == "sat-abc123"

    @mock_aws
    def test_update_satellite_returns_none_for_missing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        result = repo.update_satellite("t-001", "us-west-2", "111111111111", {"status": "active"})
        assert result is None


class TestSatelliteDelete:
    """Test satellite deletion."""

    @mock_aws
    def test_delete_existing_satellite(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(_sample_satellite())
        assert repo.delete_satellite("t-001", "eu-west-1", "222222222222") is True
        assert repo.get_satellite("t-001", "eu-west-1", "222222222222") is None

    @mock_aws
    def test_delete_nonexistent_returns_false(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        assert repo.delete_satellite("t-001", "us-west-2", "111111111111") is False


class TestQueryByStatus:
    """Test status-based satellite queries."""

    @mock_aws
    def test_query_by_status_filters_correctly(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(
            _sample_satellite(satellite_id="sat-1", region="eu-west-1", status="active")
        )
        repo.create_satellite(
            _sample_satellite(satellite_id="sat-2", region="ap-southeast-1", status="provisioning")
        )
        repo.create_satellite(
            _sample_satellite(satellite_id="sat-3", region="us-west-2", status="active")
        )
        active = repo.query_by_status("t-001", "active")
        assert len(active) == 2
        assert all(item["status"] == "active" for item in active)

        provisioning = repo.query_by_status("t-001", "provisioning")
        assert len(provisioning) == 1

    @mock_aws
    def test_query_by_status_returns_empty_for_no_match(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_satellite(_sample_satellite(status="active"))
        result = repo.query_by_status("t-001", "failed")
        assert result == []


# ===========================================================================
# CrossAccountRegistration CRUD
# ===========================================================================


class TestRegistrationCreate:
    """Test cross-account registration creation."""

    @mock_aws
    def test_create_registration_succeeds(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        item = repo.create_registration(_sample_registration())
        assert item["PK"] == "TENANT#t-001"
        assert item["SK"] == "REGISTRATION#reg-001"
        assert item["entity_type"] == "CROSS_ACCOUNT_REGISTRATION"
        assert item["target_account_id"] == "333333333333"

    @mock_aws
    def test_create_duplicate_registration_raises(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_registration(_sample_registration())
        with pytest.raises(ClientError):
            repo.create_registration(_sample_registration())


class TestRegistrationGet:
    """Test cross-account registration retrieval."""

    @mock_aws
    def test_get_registration_returns_item(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_registration(_sample_registration())
        item = repo.get_registration("t-001", "reg-001")
        assert item is not None
        assert item["external_id"] == "ext-abc-123"

    @mock_aws
    def test_get_registration_returns_none_for_missing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        item = repo.get_registration("t-001", "reg-nonexistent")
        assert item is None

    @mock_aws
    def test_get_registration_by_account(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_registration(_sample_registration())
        item = repo.get_registration_by_account("t-001", "333333333333")
        assert item is not None
        assert item["registration_id"] == "reg-001"

    @mock_aws
    def test_get_registration_by_account_returns_none_for_missing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        item = repo.get_registration_by_account("t-001", "999999999999")
        assert item is None

    @mock_aws
    def test_get_registration_by_account_finds_non_first_registration(self):
        """The duplicate-registration guard must see every registration,
        not only the one whose REGISTRATION#{id} SK sorts first."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_registration(
            _sample_registration(registration_id="reg-001", target_account_id="111111111111")
        )
        repo.create_registration(
            _sample_registration(registration_id="reg-002", target_account_id="222222222222")
        )
        repo.create_registration(
            _sample_registration(registration_id="reg-003", target_account_id="333333333333")
        )
        item = repo.get_registration_by_account("t-001", "333333333333")
        assert item is not None
        assert item["registration_id"] == "reg-003"


class TestRegistrationUpdate:
    """Test cross-account registration updates."""

    @mock_aws
    def test_update_registration(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_registration(_sample_registration())
        updated = repo.update_registration(
            "t-001",
            "reg-001",
            {"status": "validating", "trust_role_arn": "arn:aws:iam::333333333333:role/trust"},
        )
        assert updated is not None
        assert updated["status"] == "validating"
        assert updated["trust_role_arn"] == "arn:aws:iam::333333333333:role/trust"

    @mock_aws
    def test_update_registration_accepts_camel_case(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_registration(_sample_registration())
        updated = repo.update_registration(
            "t-001",
            "reg-001",
            {
                "status": "validating",
                "trustRoleArn": "arn:aws:iam::333333333333:role/trust",
                "executionRoleArn": "arn:aws:iam::333333333333:role/exec",
            },
        )
        assert updated is not None
        assert updated["trust_role_arn"] == "arn:aws:iam::333333333333:role/trust"
        assert updated["execution_role_arn"] == "arn:aws:iam::333333333333:role/exec"
        assert "trustRoleArn" not in updated

    @mock_aws
    def test_update_registration_empty_returns_current(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.create_registration(_sample_registration())
        result = repo.update_registration("t-001", "reg-001", {})
        assert result is not None
        assert result["registration_id"] == "reg-001"

    @mock_aws
    def test_update_registration_returns_none_for_missing(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        result = repo.update_registration("t-001", "reg-nonexistent", {"status": "active"})
        assert result is None
