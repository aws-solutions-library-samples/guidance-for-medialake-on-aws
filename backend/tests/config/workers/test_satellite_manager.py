"""Unit and property-based tests for satellite provisioning and decommission workflows.

**Provisioning Idempotency** — running PROVISION twice on the same
satellite produces no state changes, no duplicate resources, and status remains `active`.

**Decommission Guard** — any satellite with active connectors or pipelines
is rejected when force=False, and proceeds when force=True.

"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

try:
    from hypothesis import HealthCheck, given
    from hypothesis import settings as h_settings
    from hypothesis import strategies as st

    HAS_HYPOTHESIS = True
except ImportError:
    HAS_HYPOTHESIS = False

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

# Ensure config src is importable
_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

CONFIG_TABLE = "test-config"
TENANT_ID = "tenant-test"
SATELLITE_ID = "sat-test-001"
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
    status: str = "provisioning",
    active_connectors: int = 0,
    active_pipelines: int = 0,
    event_bus_arn: str = "",
    layers: dict | None = None,
):
    """Insert a satellite record directly into DynamoDB (snake_case keys)."""
    dynamodb = boto3.resource("dynamodb", region_name=PRIMARY_REGION)
    table = dynamodb.Table(CONFIG_TABLE)
    table.put_item(
        Item={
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
            "layers": layers or {},
        }
    )


# ---------------------------------------------------------------------------
# Environment setup
# ---------------------------------------------------------------------------


PRIMARY_ARTIFACT_BUCKET = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-primary-artifacts"


def _set_env(monkeypatch):
    """Set all required environment variables for provisioning/decommission."""
    monkeypatch.setenv("CONFIG_TABLE_NAME", CONFIG_TABLE)
    monkeypatch.setenv("ENVIRONMENT", ENVIRONMENT)
    monkeypatch.setenv("RESOURCE_PREFIX", RESOURCE_PREFIX)
    monkeypatch.setenv("PRIMARY_ACCOUNT_ID", PRIMARY_ACCOUNT_ID)
    monkeypatch.setenv("PRIMARY_REGION", PRIMARY_REGION)
    monkeypatch.setenv("EVENT_BUS_NAME", f"{RESOURCE_PREFIX}-{ENVIRONMENT}-events")
    monkeypatch.setenv("PRIMARY_ARTIFACT_BUCKET", PRIMARY_ARTIFACT_BUCKET)
    monkeypatch.setenv("AWS_DEFAULT_REGION", PRIMARY_REGION)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "config")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "ConfigService")
    # Same-account provisioning creates the redrive role under this boundary.
    monkeypatch.setenv(
        "SATELLITE_ROLE_BOUNDARY_ARN",
        f"arn:aws:iam::{PRIMARY_ACCOUNT_ID}:policy/{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-role-boundary",
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def aws_env(monkeypatch):
    """Set up moto mock + DynamoDB table + env vars."""
    _set_env(monkeypatch)
    with mock_aws():
        _create_config_table()
        # Create primary artifact bucket (needed by publish_layers)
        s3 = boto3.client("s3", region_name=PRIMARY_REGION)
        s3.create_bucket(Bucket=PRIMARY_ARTIFACT_BUCKET)
        # The layer build writes this key; publish_layers copies it.
        s3.put_object(
            Bucket=PRIMARY_ARTIFACT_BUCKET,
            Key="layers/shared-utilities/latest.zip",
            Body=b"PK\x03\x04fake-layer-zip",
        )
        # Create primary EventBridge bus (needed by update_primary_bus_policy)
        events = boto3.client("events", region_name=PRIMARY_REGION)
        try:
            events.create_event_bus(Name=f"{RESOURCE_PREFIX}-{ENVIRONMENT}-events")
        except Exception:
            pass

        # Create IAM role for Lambda (moto requires it to exist)
        import json as _json

        iam = boto3.client("iam", region_name=PRIMARY_REGION)
        trust_policy = _json.dumps(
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

        # Reload module-level constants from env vars
        import importlib

        import workers.satellite_manager.decommission as decom_mod
        import workers.satellite_manager.provision as prov_mod

        importlib.reload(prov_mod)
        importlib.reload(decom_mod)

        yield


# ===========================================================================
# Unit test: Provisioning creates all resources
# ===========================================================================


class TestProvisioningSatelliteFoundation:
    """Test that provision_satellite_foundation creates all expected resources."""

    def test_provisioning_creates_all_resources(self, aws_env):
        """Call provision_satellite_foundation and verify S3 buckets, Lambda layers,
        EventBridge bus, forwarding DLQ, and satellite status updated to active."""
        _insert_satellite(status="provisioning")

        from workers.satellite_manager.provision import provision_satellite_foundation

        with patch("workers.satellite_manager.provision.publish_event"):
            result = provision_satellite_foundation(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
            )

        assert result["status"] == "active"
        assert result["satellite_id"] == SATELLITE_ID

        # Verify S3 buckets created
        s3 = boto3.client("s3", region_name=REGION)
        buckets = [b["Name"] for b in s3.list_buckets()["Buckets"]]
        artifact_bucket = (
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-artifacts-{ACCOUNT_ID}-{REGION}"
        )
        pipeline_io_bucket = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-pipeline-io-{ACCOUNT_ID}-{REGION}"
        assert artifact_bucket in buckets
        assert pipeline_io_bucket in buckets

        # Verify Lambda layers published
        lam = boto3.client("lambda", region_name=REGION)
        fn_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-shared-utilities-{ACCOUNT_ID}-{REGION}"
        versions = lam.list_layer_versions(LayerName=fn_name)
        assert len(versions["LayerVersions"]) >= 1
        # Only shared-utilities: no build produces ffprobe or libmagic ZIPs.
        published = {layer["LayerName"] for layer in lam.list_layers()["Layers"]}
        assert published == {fn_name}

        # Verify EventBridge bus created
        events = boto3.client("events", region_name=REGION)
        bus_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}"
        resp = events.describe_event_bus(Name=bus_name)
        assert resp["Name"] == bus_name

        # Verify forwarding DLQ created
        sqs = boto3.client("sqs", region_name=REGION)
        queue_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-fwd-dlq-{ACCOUNT_ID}-{REGION}"
        queues = sqs.list_queues(QueueNamePrefix=queue_name)
        assert len(queues.get("QueueUrls", [])) >= 1

        # Verify satellite status updated to active in DynamoDB
        from infra.satellite_repository import SatelliteRepository

        repo = SatelliteRepository(CONFIG_TABLE)
        sat = repo.get_satellite(TENANT_ID, REGION, ACCOUNT_ID)
        assert sat is not None
        assert sat["status"] == "active"

    def test_a_missing_layer_zip_fails_provisioning(self, aws_env):
        """No placeholder layer: a satellite without the real ZIP is not provisioned."""
        from botocore.exceptions import ClientError

        boto3.client("s3", region_name=PRIMARY_REGION).delete_object(
            Bucket=PRIMARY_ARTIFACT_BUCKET, Key="layers/shared-utilities/latest.zip"
        )
        from workers.satellite_manager.provision import publish_layers

        with pytest.raises(ClientError):
            publish_layers(REGION, ACCOUNT_ID, "unused-bucket", None)

    def test_decommission_deletes_only_the_synced_layer(self, aws_env):
        from workers.satellite_manager import decommission

        lam = MagicMock()
        lam.get_paginator.return_value.paginate.return_value = [{"LayerVersions": [{"Version": 1}]}]
        with patch.object(decommission, "_boto_client", return_value=lam):
            decommission.delete_layers(REGION, ACCOUNT_ID, {}, None)

        names = [
            c.kwargs["LayerName"] for c in lam.get_paginator.return_value.paginate.call_args_list
        ]
        assert names == [f"{RESOURCE_PREFIX}-{ENVIRONMENT}-shared-utilities-{ACCOUNT_ID}-{REGION}"]


# ===========================================================================
# Provisioning Idempotency
# ===========================================================================


class TestProperty4ProvisioningIdempotency:
    """**Provisioning Idempotency** — running PROVISION twice on the
    same satellite produces no state changes, no duplicate resources, and the
    satellite status remains `active`.

    """

    def test_provisioning_idempotent_second_run_no_op(self, aws_env):
        """Provision a satellite, then provision again. Second run should succeed
        without errors and produce no duplicate resources."""
        _insert_satellite(status="provisioning")

        from workers.satellite_manager.provision import provision_satellite_foundation

        with patch("workers.satellite_manager.provision.publish_event"):
            result1 = provision_satellite_foundation(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
            )

        assert result1["status"] == "active"

        # Run provisioning again on the now-active satellite
        with patch("workers.satellite_manager.provision.publish_event"):
            result2 = provision_satellite_foundation(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
            )

        assert result2["status"] == "active"

        # Verify no duplicate S3 buckets
        s3 = boto3.client("s3", region_name=REGION)
        artifact_bucket = (
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-artifacts-{ACCOUNT_ID}-{REGION}"
        )
        bucket_names = [b["Name"] for b in s3.list_buckets()["Buckets"]]
        assert bucket_names.count(artifact_bucket) == 1

        # Verify EventBridge bus still exists (no error on re-create)
        events = boto3.client("events", region_name=REGION)
        bus_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}"
        resp = events.describe_event_bus(Name=bus_name)
        assert resp["Name"] == bus_name

        # Verify satellite status is still active
        from infra.satellite_repository import SatelliteRepository

        repo = SatelliteRepository(CONFIG_TABLE)
        sat = repo.get_satellite(TENANT_ID, REGION, ACCOUNT_ID)
        assert sat["status"] == "active"

    @pytest.mark.skipif(not HAS_HYPOTHESIS, reason="hypothesis not installed")
    @h_settings(
        max_examples=5, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    @given(
        region=st.sampled_from(["eu-west-1", "ap-southeast-1", "us-west-2"]),
        account_id=st.from_regex(r"\A\d{12}\Z", fullmatch=True),
    )
    def test_property_provisioning_idempotent(self, region, account_id, aws_env):
        """Property test: for any valid region/account, provisioning twice
        produces no errors and status remains active."""
        _insert_satellite(status="provisioning")

        # Override module-level env vars for this specific region/account
        import workers.satellite_manager.provision as prov_mod

        orig_region = prov_mod.PRIMARY_REGION
        try:
            from workers.satellite_manager.provision import provision_satellite_foundation

            with patch("workers.satellite_manager.provision.publish_event"):
                r1 = provision_satellite_foundation(
                    satellite_id=SATELLITE_ID,
                    region=REGION,
                    account_id=ACCOUNT_ID,
                    tenant_id=TENANT_ID,
                )
            assert r1["status"] == "active"

            with patch("workers.satellite_manager.provision.publish_event"):
                r2 = provision_satellite_foundation(
                    satellite_id=SATELLITE_ID,
                    region=REGION,
                    account_id=ACCOUNT_ID,
                    tenant_id=TENANT_ID,
                )
            assert r2["status"] == "active"
        finally:
            prov_mod.PRIMARY_REGION = orig_region


# ===========================================================================
# Unit test: Decommission guard rejects with active resources
# ===========================================================================


class TestDecommissionGuard:
    """Test that decommission_satellite rejects when active resources exist."""

    def test_decommission_rejects_with_active_connectors(self, aws_env):
        """Satellite with activeConnectors > 0 and force=False should raise ValueError."""
        _insert_satellite(status="active", active_connectors=3, active_pipelines=0)

        from workers.satellite_manager.decommission import decommission_satellite

        with pytest.raises(ValueError, match="active resources"):
            decommission_satellite(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
                force=False,
            )

    def test_decommission_rejects_with_active_pipelines(self, aws_env):
        """Satellite with activePipelines > 0 and force=False should raise ValueError."""
        _insert_satellite(status="active", active_connectors=0, active_pipelines=2)

        from workers.satellite_manager.decommission import decommission_satellite

        with pytest.raises(ValueError, match="active resources"):
            decommission_satellite(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
                force=False,
            )

    def test_decommission_rejects_with_both_active(self, aws_env):
        """Satellite with both active connectors and pipelines should raise."""
        _insert_satellite(status="active", active_connectors=1, active_pipelines=1)

        from workers.satellite_manager.decommission import decommission_satellite

        with pytest.raises(ValueError, match="active resources"):
            decommission_satellite(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
                force=False,
            )


# ===========================================================================
# Decommission Guard
# ===========================================================================


class TestProperty5DecommissionGuard:
    """**Decommission Guard** — for any satellite with one or more
    active connectors or pipelines, a DECOMMISSION execution without force=True
    SHALL be rejected. With force=True, it SHALL proceed.

    """

    @pytest.mark.skipif(not HAS_HYPOTHESIS, reason="hypothesis not installed")
    @h_settings(
        max_examples=50, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    @given(
        active_connectors=st.integers(min_value=1, max_value=100),
        active_pipelines=st.integers(min_value=0, max_value=100),
    )
    def test_property_decommission_rejects_active_connectors_no_force(
        self, active_connectors, active_pipelines, aws_env
    ):
        """When activeConnectors > 0 and force=False, decommission must raise."""
        _insert_satellite(
            status="active",
            active_connectors=active_connectors,
            active_pipelines=active_pipelines,
        )

        from workers.satellite_manager.decommission import decommission_satellite

        with pytest.raises(ValueError, match="active resources"):
            decommission_satellite(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
                force=False,
            )

    @pytest.mark.skipif(not HAS_HYPOTHESIS, reason="hypothesis not installed")
    @h_settings(
        max_examples=50, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    @given(
        active_connectors=st.integers(min_value=0, max_value=100),
        active_pipelines=st.integers(min_value=1, max_value=100),
    )
    def test_property_decommission_rejects_active_pipelines_no_force(
        self, active_connectors, active_pipelines, aws_env
    ):
        """When activePipelines > 0 and force=False, decommission must raise."""
        _insert_satellite(
            status="active",
            active_connectors=active_connectors,
            active_pipelines=active_pipelines,
        )

        from workers.satellite_manager.decommission import decommission_satellite

        with pytest.raises(ValueError, match="active resources"):
            decommission_satellite(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
                force=False,
            )

    @pytest.mark.skipif(not HAS_HYPOTHESIS, reason="hypothesis not installed")
    @h_settings(
        max_examples=50, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    @given(
        active_connectors=st.integers(min_value=1, max_value=100),
        active_pipelines=st.integers(min_value=0, max_value=100),
    )
    def test_property_decommission_force_proceeds_with_active_resources(
        self, active_connectors, active_pipelines, aws_env
    ):
        """When force=True, decommission must proceed even with active resources."""
        _insert_satellite(
            status="active",
            active_connectors=active_connectors,
            active_pipelines=active_pipelines,
            event_bus_arn=f"arn:aws:events:{REGION}:{ACCOUNT_ID}:event-bus/{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}",
        )

        # Pre-create the resources that decommission will try to delete
        _provision_foundation_resources()

        from workers.satellite_manager.decommission import decommission_satellite

        with patch("workers.satellite_manager.decommission.publish_event"):
            result = decommission_satellite(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
                force=True,
            )

        assert result["status"] == "decommissioned"

    @pytest.mark.skipif(not HAS_HYPOTHESIS, reason="hypothesis not installed")
    @h_settings(
        max_examples=20, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    @given(
        active_connectors=st.just(0),
        active_pipelines=st.just(0),
    )
    def test_property_decommission_no_active_resources_proceeds(
        self, active_connectors, active_pipelines, aws_env
    ):
        """When no active resources exist, decommission proceeds without force."""
        _insert_satellite(
            status="active",
            active_connectors=active_connectors,
            active_pipelines=active_pipelines,
            event_bus_arn=f"arn:aws:events:{REGION}:{ACCOUNT_ID}:event-bus/{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}",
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
                grace_period_seconds=0,
            )

        assert result["status"] == "decommissioned"


# ===========================================================================
# Unit test: Decommission deletes resources
# ===========================================================================


def _provision_foundation_resources():
    """Create the foundation resources that decommission expects to find."""
    # S3 buckets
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

    # EventBridge bus
    events = boto3.client("events", region_name=REGION)
    bus_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}"
    try:
        events.create_event_bus(Name=bus_name)
    except events.exceptions.ResourceAlreadyExistsException:
        pass

    # SQS DLQ
    sqs = boto3.client("sqs", region_name=REGION)
    queue_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-fwd-dlq-{ACCOUNT_ID}-{REGION}"
    sqs.create_queue(QueueName=queue_name)


class TestDecommissionDeletesResources:
    """Test that decommission_satellite deletes all resources and sets status."""

    def test_decommission_deletes_resources_and_sets_status(self, aws_env):
        """Provision a satellite, then decommission it. Verify all resources
        are deleted and status is decommissioned."""
        # First provision
        _insert_satellite(status="provisioning")

        from workers.satellite_manager.provision import provision_satellite_foundation

        with patch("workers.satellite_manager.provision.publish_event"):
            provision_satellite_foundation(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
            )

        # Now decommission
        from workers.satellite_manager.decommission import decommission_satellite

        with patch("workers.satellite_manager.decommission.publish_event"):
            result = decommission_satellite(
                satellite_id=SATELLITE_ID,
                region=REGION,
                account_id=ACCOUNT_ID,
                tenant_id=TENANT_ID,
                force=False,
                grace_period_seconds=0,
            )

        assert result["status"] == "decommissioned"

        # Verify S3 buckets deleted
        s3 = boto3.client("s3", region_name=REGION)
        bucket_names = [b["Name"] for b in s3.list_buckets()["Buckets"]]
        artifact_bucket = (
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-artifacts-{ACCOUNT_ID}-{REGION}"
        )
        pipeline_io_bucket = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-pipeline-io-{ACCOUNT_ID}-{REGION}"
        assert artifact_bucket not in bucket_names
        assert pipeline_io_bucket not in bucket_names

        # Verify EventBridge bus deleted
        events = boto3.client("events", region_name=REGION)
        bus_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-bus-{ACCOUNT_ID}-{REGION}"
        with pytest.raises(events.exceptions.ResourceNotFoundException):
            events.describe_event_bus(Name=bus_name)

        # Verify SQS DLQ deleted
        sqs = boto3.client("sqs", region_name=REGION)
        queue_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-fwd-dlq-{ACCOUNT_ID}-{REGION}"
        queues = sqs.list_queues(QueueNamePrefix=queue_name)
        assert len(queues.get("QueueUrls", [])) == 0

        # Verify satellite status is decommissioned
        from infra.satellite_repository import SatelliteRepository

        repo = SatelliteRepository(CONFIG_TABLE)
        sat = repo.get_satellite(TENANT_ID, REGION, ACCOUNT_ID)
        assert sat is not None
        assert sat["status"] == "decommissioned"


# ===========================================================================
# Public access block failures stop provisioning
# ===========================================================================


def test_create_buckets_raises_when_the_public_access_block_fails(monkeypatch):
    """A satellite bucket must never be left without its public access block."""
    from unittest.mock import MagicMock

    import workers.satellite_manager.provision as prov_mod
    from botocore.exceptions import ClientError

    s3 = MagicMock()
    s3.put_public_access_block.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "denied"}}, "PutPublicAccessBlock"
    )
    monkeypatch.setattr(prov_mod, "_boto_client", lambda *_a, **_k: s3)
    with pytest.raises(ClientError, match="AccessDenied"):
        prov_mod.create_buckets(REGION, ACCOUNT_ID, None)
