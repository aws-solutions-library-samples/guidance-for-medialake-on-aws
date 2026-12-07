"""Unit tests for satellite health checks and graceful decommissioning.

Tests:
  - Degraded status on health check failure
  - Grace period behavior and force option
  - Per-connector/pipeline deletion before foundation

"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from unittest.mock import patch

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

CONFIG_TABLE = "test-config"
TENANT_ID = "tenant-test"
SATELLITE_ID = "sat-hc-001"
REGION = "eu-west-1"
ACCOUNT_ID = "123456789012"
PRIMARY_REGION = "us-east-1"
PRIMARY_ACCOUNT_ID = "999999999999"
RESOURCE_PREFIX = "ml"
ENVIRONMENT = "dev"


# ---------------------------------------------------------------------------
# DynamoDB table setup
# ---------------------------------------------------------------------------


def _create_config_table():
    dynamodb = boto3.resource("dynamodb", region_name=PRIMARY_REGION)
    dynamodb.create_table(
        TableName=CONFIG_TABLE,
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


def _insert_satellite(
    status: str = "active",
    active_connectors: int = 0,
    active_pipelines: int = 0,
    event_bus_arn: str = "",
    artifact_bucket: str = "",
    decommission_started_at: str | None = None,
):
    dynamodb = boto3.resource("dynamodb", region_name=PRIMARY_REGION)
    table = dynamodb.Table(CONFIG_TABLE)
    item = {
        "PK": f"TENANT#{TENANT_ID}",
        "SK": f"SATELLITE#region#{REGION}#account#{ACCOUNT_ID}",
        "entity_type": "SATELLITE",
        "satellite_id": SATELLITE_ID,
        "tenant_id": TENANT_ID,
        "region": REGION,
        "account_id": ACCOUNT_ID,
        "status": status,
        "type": "same-account",
        "active_connectors": active_connectors,
        "active_pipelines": active_pipelines,
        "event_bus_arn": event_bus_arn,
        "artifact_bucket": artifact_bucket,
        "layers": {},
    }
    if decommission_started_at:
        item["decommission_started_at"] = decommission_started_at
    table.put_item(Item=item)


def _set_env(monkeypatch):
    monkeypatch.setenv("CONFIG_TABLE_NAME", CONFIG_TABLE)
    monkeypatch.setenv("ENVIRONMENT", ENVIRONMENT)
    monkeypatch.setenv("RESOURCE_PREFIX", RESOURCE_PREFIX)
    monkeypatch.setenv("PRIMARY_ACCOUNT_ID", PRIMARY_ACCOUNT_ID)
    monkeypatch.setenv("PRIMARY_REGION", PRIMARY_REGION)
    monkeypatch.setenv("EVENT_BUS_NAME", f"{RESOURCE_PREFIX}-{ENVIRONMENT}-events")
    monkeypatch.setenv(
        "PRIMARY_ARTIFACT_BUCKET", f"{RESOURCE_PREFIX}-{ENVIRONMENT}-primary-artifacts"
    )
    monkeypatch.setenv("AWS_DEFAULT_REGION", PRIMARY_REGION)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "config")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "ConfigService")


def _provision_foundation_resources():
    """Create foundation resources that decommission expects to find."""
    s3 = boto3.client("s3", region_name=REGION)
    for purpose in ("connector-artifacts", "pipeline-io"):
        bucket_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-{purpose}-{ACCOUNT_ID}-{REGION}"
        try:
            s3.create_bucket(
                Bucket=bucket_name,
                CreateBucketConfiguration={"LocationConstraint": REGION},
            )
        except s3.exceptions.BucketAlreadyOwnedByYou:
            pass

    events = boto3.client("events", region_name=REGION)
    bus_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}"
    try:
        events.create_event_bus(Name=bus_name)
    except events.exceptions.ResourceAlreadyExistsException:
        pass

    sqs = boto3.client("sqs", region_name=REGION)
    queue_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-fwd-dlq-{ACCOUNT_ID}-{REGION}"
    sqs.create_queue(QueueName=queue_name)


@pytest.fixture
def aws_env(monkeypatch):
    _set_env(monkeypatch)
    with mock_aws():
        _create_config_table()
        s3 = boto3.client("s3", region_name=PRIMARY_REGION)
        s3.create_bucket(Bucket=f"{RESOURCE_PREFIX}-{ENVIRONMENT}-primary-artifacts")
        events = boto3.client("events", region_name=PRIMARY_REGION)
        try:
            events.create_event_bus(Name=f"{RESOURCE_PREFIX}-{ENVIRONMENT}-events")
        except Exception:
            pass

        iam = boto3.client("iam", region_name=PRIMARY_REGION)
        trust_policy = json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": {"Service": "lambda.amazonaws.com"},
                        "Action": "sts:AssumeRole",
                    }
                ],
            }
        )
        role_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-redrive-role"
        try:
            iam.create_role(
                RoleName=role_name,
                AssumeRolePolicyDocument=trust_policy,
                Path="/",
            )
        except iam.exceptions.EntityAlreadyExistsException:
            pass

        import importlib

        import workers.satellite_health_check.handler as hc_mod
        import workers.satellite_manager.decommission as decom_mod

        importlib.reload(decom_mod)
        importlib.reload(hc_mod)

        yield


# ===========================================================================
# Health Check Tests
# ===========================================================================


class TestHealthCheckDegradedStatus:
    """Test that health check failures set satellite status to degraded."""

    def test_health_check_sets_degraded_on_failure(self, aws_env):
        """When a health check fails (no resources exist), satellite status
        should be set to degraded and SatelliteDegraded event emitted."""
        # Insert an active satellite with no actual resources provisioned
        _insert_satellite(
            status="active",
            artifact_bucket=f"{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-artifacts-{ACCOUNT_ID}-{REGION}",
            event_bus_arn=f"arn:aws:events:{REGION}:{ACCOUNT_ID}:event-bus/{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}",
        )

        from workers.satellite_health_check.handler import check_all_satellites

        with patch("workers.satellite_health_check.handler.publish_event") as mock_publish:
            results = check_all_satellites(TENANT_ID)

        assert len(results) == 1
        assert results[0]["healthy"] is False

        # Verify status updated to degraded
        from infra.satellite_repository import SatelliteRepository

        repo = SatelliteRepository(CONFIG_TABLE)
        sat = repo.get_satellite(TENANT_ID, REGION, ACCOUNT_ID)
        assert sat["status"] == "degraded"

        # Verify SatelliteDegraded event was emitted
        mock_publish.assert_called_once()
        event = mock_publish.call_args[0][0]
        assert event.detail_type == "SatelliteDegraded"
        assert event.satellite_id == SATELLITE_ID

    def test_health_check_recovers_degraded_to_active(self, aws_env):
        """When all checks pass on a degraded satellite, status should
        be restored to active."""
        artifact_bucket = (
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-artifacts-{ACCOUNT_ID}-{REGION}"
        )
        bus_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}"
        bus_arn = f"arn:aws:events:{REGION}:{ACCOUNT_ID}:event-bus/{bus_name}"

        _insert_satellite(
            status="degraded",
            artifact_bucket=artifact_bucket,
            event_bus_arn=bus_arn,
        )

        # Create the resources so health checks pass
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(
            Bucket=artifact_bucket,
            CreateBucketConfiguration={"LocationConstraint": REGION},
        )
        events = boto3.client("events", region_name=REGION)
        events.create_event_bus(Name=bus_name)

        # Create redrive Lambda
        redrive_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-redrive-{ACCOUNT_ID}-{REGION}"
        lam = boto3.client("lambda", region_name=REGION)
        role_arn = (
            f"arn:aws:iam::{ACCOUNT_ID}:role/{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-redrive-role"
        )
        import zipfile
        from io import BytesIO

        buf = BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("handler.py", "def handler(e,c): pass")
        lam.create_function(
            FunctionName=redrive_name,
            Runtime="python3.13",
            Role=role_arn,
            Handler="handler.handler",
            Code={"ZipFile": buf.getvalue()},
        )

        from workers.satellite_health_check.handler import check_all_satellites

        with patch("workers.satellite_health_check.handler.publish_event"):
            results = check_all_satellites(TENANT_ID)

        assert len(results) == 1
        assert results[0]["healthy"] is True

        from infra.satellite_repository import SatelliteRepository

        repo = SatelliteRepository(CONFIG_TABLE)
        sat = repo.get_satellite(TENANT_ID, REGION, ACCOUNT_ID)
        assert sat["status"] == "active"

    def test_health_check_skips_non_active_satellites(self, aws_env):
        """Satellites in provisioning/decommissioned status should not be checked."""
        _insert_satellite(status="provisioning")

        from workers.satellite_health_check.handler import check_all_satellites

        with patch("workers.satellite_health_check.handler.publish_event"):
            results = check_all_satellites(TENANT_ID)

        assert len(results) == 0


# ===========================================================================
# Graceful Decommissioning Tests
# ===========================================================================


class TestGracefulDecommissioning:
    """Test grace period behavior and force option."""

    def test_decommission_sets_decommissioning_and_returns_on_first_call(self, aws_env):
        """First call without force should set status to decommissioning
        and return without deleting resources (grace period starts)."""
        bus_arn = f"arn:aws:events:{REGION}:{ACCOUNT_ID}:event-bus/{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}"
        _insert_satellite(status="active", event_bus_arn=bus_arn)
        _provision_foundation_resources()

        from workers.satellite_manager.decommission import decommission_satellite

        result = decommission_satellite(
            satellite_id=SATELLITE_ID,
            region=REGION,
            account_id=ACCOUNT_ID,
            tenant_id=TENANT_ID,
            force=False,
            grace_period_seconds=3600,
        )

        assert result["status"] == "decommissioning"
        assert result.get("grace_period_seconds") == 3600

        # Verify status is decommissioning but resources still exist
        from infra.satellite_repository import SatelliteRepository

        repo = SatelliteRepository(CONFIG_TABLE)
        sat = repo.get_satellite(TENANT_ID, REGION, ACCOUNT_ID)
        assert sat["status"] == "decommissioning"
        assert "decommission_started_at" in sat

        # Verify S3 buckets still exist
        s3 = boto3.client("s3", region_name=REGION)
        bucket_names = [b["Name"] for b in s3.list_buckets()["Buckets"]]
        artifact_bucket = (
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-artifacts-{ACCOUNT_ID}-{REGION}"
        )
        assert artifact_bucket in bucket_names

    def test_decommission_waits_during_grace_period(self, aws_env):
        """Second call during grace period should return waiting=True."""
        bus_arn = f"arn:aws:events:{REGION}:{ACCOUNT_ID}:event-bus/{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}"
        _insert_satellite(
            status="decommissioning",
            event_bus_arn=bus_arn,
            decommission_started_at=str(time.time()),  # just started
        )
        _provision_foundation_resources()

        from workers.satellite_manager.decommission import decommission_satellite

        result = decommission_satellite(
            satellite_id=SATELLITE_ID,
            region=REGION,
            account_id=ACCOUNT_ID,
            tenant_id=TENANT_ID,
            force=False,
            grace_period_seconds=3600,
        )

        assert result["status"] == "decommissioning"
        assert result.get("waiting") is True

    def test_decommission_proceeds_after_grace_period(self, aws_env):
        """After grace period elapsed, decommission should proceed to delete."""
        bus_arn = f"arn:aws:events:{REGION}:{ACCOUNT_ID}:event-bus/{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}"
        # Set started_at to 2 hours ago, grace period is 1 hour
        started_at = str(time.time() - 7200)
        _insert_satellite(
            status="decommissioning",
            event_bus_arn=bus_arn,
            decommission_started_at=started_at,
        )
        _provision_foundation_resources()

        from workers.satellite_manager.decommission import decommission_satellite

        with patch("workers.satellite_manager.decommission.publish_event"):
            result = decommission_satellite(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
                force=False,
                grace_period_seconds=3600,
            )

        assert result["status"] == "decommissioned"

        # Verify resources deleted
        s3 = boto3.client("s3", region_name=REGION)
        bucket_names = [b["Name"] for b in s3.list_buckets()["Buckets"]]
        artifact_bucket = (
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-artifacts-{ACCOUNT_ID}-{REGION}"
        )
        assert artifact_bucket not in bucket_names

    def test_force_decommission_skips_grace_period(self, aws_env):
        """With force=True, decommission should skip grace period and delete immediately."""
        bus_arn = f"arn:aws:events:{REGION}:{ACCOUNT_ID}:event-bus/{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}"
        _insert_satellite(status="active", event_bus_arn=bus_arn)
        _provision_foundation_resources()

        from workers.satellite_manager.decommission import decommission_satellite

        with patch("workers.satellite_manager.decommission.publish_event"):
            result = decommission_satellite(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
                force=True,
                grace_period_seconds=86400,
            )

        assert result["status"] == "decommissioned"

        from infra.satellite_repository import SatelliteRepository

        repo = SatelliteRepository(CONFIG_TABLE)
        sat = repo.get_satellite(TENANT_ID, REGION, ACCOUNT_ID)
        assert sat["status"] == "decommissioned"

    def test_force_decommission_with_active_resources(self, aws_env):
        """Force=True should skip both guard and grace period."""
        bus_arn = f"arn:aws:events:{REGION}:{ACCOUNT_ID}:event-bus/{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}"
        _insert_satellite(
            status="active",
            active_connectors=5,
            active_pipelines=3,
            event_bus_arn=bus_arn,
        )
        _provision_foundation_resources()

        from workers.satellite_manager.decommission import decommission_satellite

        with patch("workers.satellite_manager.decommission.publish_event"):
            result = decommission_satellite(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
                force=True,
                grace_period_seconds=86400,
            )

        assert result["status"] == "decommissioned"
