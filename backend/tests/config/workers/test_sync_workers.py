"""Unit tests for Layer Sync Worker and Artifact Sync Worker.

Tests cover:
  - Layer ZIP copied from primary to satellite artifact bucket
  - Layer published as Lambda layer in satellite region
  - Connector/pipeline Lambdas updated to reference new layer version
  - layerSyncStatus set to ``current`` on success, ``failed`` on error
  - SatelliteLayerSyncFailed event emitted on failure
  - Connector artifacts copied from primary to satellite
  - Node packages copied from primary to satellite
  - artifactSyncStatus set to ``current`` on success, ``failed`` on error

"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

# Ensure config src is importable
_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CONFIG_TABLE = "test-config"
TENANT_ID = "tenant-sync-test"
SATELLITE_ID = "sat-sync-001"
SATELLITE_REGION = "eu-west-1"
ACCOUNT_ID = "123456789012"
PRIMARY_REGION = "us-east-1"
RESOURCE_PREFIX = "ml"
ENVIRONMENT = "dev"
PRIMARY_ARTIFACT_BUCKET = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-primary-artifacts"
SATELLITE_ARTIFACT_BUCKET = (
    f"{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-artifacts-{ACCOUNT_ID}-{SATELLITE_REGION}"
)
LAYER_NAME = "shared-utilities"
LAYER_S3_KEY = f"layers/{LAYER_NAME}/latest.zip"
LAYER_ZIP_CONTENT = b"PK\x03\x04fake-layer-zip-content"


# ---------------------------------------------------------------------------
# DynamoDB helpers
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
    layers: dict | None = None,
    artifact_bucket: str = SATELLITE_ARTIFACT_BUCKET,
) -> dict[str, Any]:
    """Insert a satellite record and return it (snake_case keys)."""
    dynamodb = boto3.resource("dynamodb", region_name=PRIMARY_REGION)
    table = dynamodb.Table(CONFIG_TABLE)
    item = {
        "PK": f"TENANT#{TENANT_ID}",
        "SK": f"SATELLITE#region#{SATELLITE_REGION}#account#{ACCOUNT_ID}",
        "entity_type": "SATELLITE",
        "satellite_id": SATELLITE_ID,
        "tenant_id": TENANT_ID,
        "region": SATELLITE_REGION,
        "account_id": ACCOUNT_ID,
        "status": status,
        "type": "same-account",
        "artifact_bucket": artifact_bucket,
        "layers": layers or {},
        "layer_sync_status": "stale",
        "artifact_sync_status": "stale",
        "active_connectors": 0,
        "active_pipelines": 0,
    }
    table.put_item(Item=item)
    return item


def _get_satellite() -> dict[str, Any] | None:
    """Read the satellite record back from DynamoDB."""
    dynamodb = boto3.resource("dynamodb", region_name=PRIMARY_REGION)
    table = dynamodb.Table(CONFIG_TABLE)
    resp = table.get_item(
        Key={
            "PK": f"TENANT#{TENANT_ID}",
            "SK": f"SATELLITE#region#{SATELLITE_REGION}#account#{ACCOUNT_ID}",
        }
    )
    return resp.get("Item")


# ---------------------------------------------------------------------------
# S3 + Lambda helpers
# ---------------------------------------------------------------------------


def _create_primary_bucket_with_layer():
    """Create the primary artifact bucket and upload a fake layer ZIP."""
    s3 = boto3.client("s3", region_name=PRIMARY_REGION)
    s3.create_bucket(Bucket=PRIMARY_ARTIFACT_BUCKET)
    s3.put_object(Bucket=PRIMARY_ARTIFACT_BUCKET, Key=LAYER_S3_KEY, Body=LAYER_ZIP_CONTENT)


def _create_satellite_bucket():
    """Create the satellite artifact bucket."""
    s3 = boto3.client("s3", region_name=SATELLITE_REGION)
    s3.create_bucket(
        Bucket=SATELLITE_ARTIFACT_BUCKET,
        CreateBucketConfiguration={"LocationConstraint": SATELLITE_REGION},
    )


def _create_satellite_lambda(fn_name: str, layer_arn: str):
    """Create a Lambda function in the satellite region with a layer reference."""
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
    role_name = "test-lambda-role"
    try:
        iam.create_role(
            RoleName=role_name,
            AssumeRolePolicyDocument=trust_policy,
            Path="/",
        )
    except iam.exceptions.EntityAlreadyExistsException:
        pass

    role_arn = f"arn:aws:iam::{ACCOUNT_ID}:role/{role_name}"

    lam = boto3.client("lambda", region_name=SATELLITE_REGION)
    lam.create_function(
        FunctionName=fn_name,
        Runtime="python3.13",
        Role=role_arn,
        Handler="handler.handler",
        Code={"ZipFile": b"PK\x03\x04fake"},
        Layers=[layer_arn],
    )


# ---------------------------------------------------------------------------
# Environment setup
# ---------------------------------------------------------------------------


def _set_env(monkeypatch):
    monkeypatch.setenv("CONFIG_TABLE_NAME", CONFIG_TABLE)
    monkeypatch.setenv("ENVIRONMENT", ENVIRONMENT)
    monkeypatch.setenv("RESOURCE_PREFIX", RESOURCE_PREFIX)
    monkeypatch.setenv("PRIMARY_REGION", PRIMARY_REGION)
    monkeypatch.setenv("PRIMARY_ARTIFACT_BUCKET", PRIMARY_ARTIFACT_BUCKET)
    monkeypatch.setenv("SATELLITE_LAMBDA_PREFIX", f"{RESOURCE_PREFIX}-{ENVIRONMENT}-")
    monkeypatch.setenv("AWS_DEFAULT_REGION", PRIMARY_REGION)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "config")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "ConfigService")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def aws_env(monkeypatch):
    """Set up moto mock + DynamoDB table + S3 buckets + env vars."""
    _set_env(monkeypatch)
    with mock_aws():
        _create_config_table()
        _create_primary_bucket_with_layer()
        _create_satellite_bucket()

        # Reload handler modules so they pick up env vars
        import workers.satellite_artifact_sync.handler as artifact_mod
        import workers.satellite_layer_sync.handler as layer_mod

        importlib.reload(layer_mod)
        importlib.reload(artifact_mod)

        yield


# ===========================================================================
# Layer Sync Worker Tests
# ===========================================================================


class TestLayerSyncCopiesZipToSatellite:
    """Layer ZIP is copied from primary to satellite artifact bucket."""

    def test_layer_zip_copied_to_satellite_bucket(self, aws_env):
        from workers.satellite_layer_sync.handler import _copy_layer_to_satellite

        _copy_layer_to_satellite(
            layer_name=LAYER_NAME,
            s3_key=LAYER_S3_KEY,
            artifact_bucket=SATELLITE_ARTIFACT_BUCKET,
            region=SATELLITE_REGION,
            credentials=None,
        )

        # Verify the object exists in the satellite bucket
        s3 = boto3.client("s3", region_name=SATELLITE_REGION)
        resp = s3.get_object(Bucket=SATELLITE_ARTIFACT_BUCKET, Key=LAYER_S3_KEY)
        body = resp["Body"].read()
        assert body == LAYER_ZIP_CONTENT


class TestLayerSyncPublishesLayer:
    """Layer is published as Lambda layer in satellite region."""

    def test_layer_published_in_satellite_region(self, aws_env):
        from workers.satellite_layer_sync.handler import _publish_layer_version

        # Upload layer ZIP to satellite bucket first (publish reads from S3)
        s3 = boto3.client("s3", region_name=SATELLITE_REGION)
        s3.put_object(Bucket=SATELLITE_ARTIFACT_BUCKET, Key=LAYER_S3_KEY, Body=LAYER_ZIP_CONTENT)

        layer_arn = _publish_layer_version(
            layer_name=LAYER_NAME,
            s3_key=LAYER_S3_KEY,
            artifact_bucket=SATELLITE_ARTIFACT_BUCKET,
            account_id=ACCOUNT_ID,
            region=SATELLITE_REGION,
            credentials=None,
        )

        assert ":layer:" in layer_arn
        assert SATELLITE_REGION in layer_arn


class TestLayerSyncUpdatesLambdas:
    """Connector/pipeline Lambdas updated to reference new layer version."""

    def test_satellite_lambdas_updated_with_new_layer(self, aws_env):
        from workers.satellite_layer_sync.handler import (
            _publish_layer_version,
            _update_lambda_layers,
        )

        # Publish an initial layer version
        s3 = boto3.client("s3", region_name=SATELLITE_REGION)
        s3.put_object(Bucket=SATELLITE_ARTIFACT_BUCKET, Key=LAYER_S3_KEY, Body=LAYER_ZIP_CONTENT)

        old_layer_arn = _publish_layer_version(
            LAYER_NAME,
            LAYER_S3_KEY,
            SATELLITE_ARTIFACT_BUCKET,
            ACCOUNT_ID,
            SATELLITE_REGION,
            None,
        )

        # Create a Lambda that uses this layer
        fn_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-ingest-test"
        _create_satellite_lambda(fn_name, old_layer_arn)

        # Publish a new layer version
        new_layer_arn = _publish_layer_version(
            LAYER_NAME,
            LAYER_S3_KEY,
            SATELLITE_ARTIFACT_BUCKET,
            ACCOUNT_ID,
            SATELLITE_REGION,
            None,
        )

        # Update Lambdas
        updated_count = _update_lambda_layers(
            LAYER_NAME,
            new_layer_arn,
            ACCOUNT_ID,
            SATELLITE_REGION,
            None,
        )

        assert updated_count >= 1

        # Verify the Lambda now references the new layer
        lam = boto3.client("lambda", region_name=SATELLITE_REGION)
        config = lam.get_function_configuration(FunctionName=fn_name)
        layer_arns = [layer_info["Arn"] for layer_info in config.get("Layers", [])]
        assert new_layer_arn in layer_arns
        assert old_layer_arn not in layer_arns


class TestLayerSyncStatusCurrent:
    """layerSyncStatus set to ``current`` on success."""

    def test_sync_sets_layer_status_current(self, aws_env):
        from workers.satellite_layer_sync.handler import sync_layer_to_satellite

        # Upload layer ZIP to satellite bucket
        s3 = boto3.client("s3", region_name=SATELLITE_REGION)
        s3.put_object(Bucket=SATELLITE_ARTIFACT_BUCKET, Key=LAYER_S3_KEY, Body=LAYER_ZIP_CONTENT)

        satellite = _insert_satellite()

        from infra.satellite_repository import SatelliteRepository

        repo = SatelliteRepository(CONFIG_TABLE)

        with patch("workers.satellite_layer_sync.handler.publish_event"):
            result = sync_layer_to_satellite(satellite, LAYER_NAME, LAYER_S3_KEY, repo)

        assert result["status"] == "success"
        assert result["layer_arn"] is not None

        # Verify DynamoDB record updated
        sat = _get_satellite()
        assert sat is not None
        assert sat["layer_sync_status"] == "current"
        assert LAYER_NAME in sat.get("layers", {})


class TestLayerSyncStatusFailed:
    """layerSyncStatus set to ``failed`` on error."""

    def test_sync_sets_layer_status_failed_on_error(self, aws_env):
        from workers.satellite_layer_sync.handler import sync_layer_to_satellite

        satellite = _insert_satellite(artifact_bucket="nonexistent-bucket")

        from infra.satellite_repository import SatelliteRepository

        repo = SatelliteRepository(CONFIG_TABLE)
        publish_mock = MagicMock()

        with patch("workers.satellite_layer_sync.handler.publish_event", publish_mock):
            result = sync_layer_to_satellite(satellite, LAYER_NAME, LAYER_S3_KEY, repo)

        assert result["status"] == "failed"
        assert "error" in result

        # Verify DynamoDB record updated to failed
        sat = _get_satellite()
        assert sat is not None
        assert sat["layer_sync_status"] == "failed"


class TestLayerSyncEmitsFailureEvent:
    """SatelliteLayerSyncFailed event emitted on failure."""

    def test_failure_emits_satellite_layer_sync_failed_event(self, aws_env):
        from workers.satellite_layer_sync.handler import sync_layer_to_satellite

        satellite = _insert_satellite(artifact_bucket="nonexistent-bucket")

        from infra.satellite_repository import SatelliteRepository

        repo = SatelliteRepository(CONFIG_TABLE)
        publish_mock = MagicMock()

        with patch("workers.satellite_layer_sync.handler.publish_event", publish_mock):
            sync_layer_to_satellite(satellite, LAYER_NAME, LAYER_S3_KEY, repo)

        # Verify SatelliteLayerSyncFailed event was published
        publish_mock.assert_called_once()
        event = publish_mock.call_args[0][0]
        assert event.detail_type == "SatelliteLayerSyncFailed"
        assert event.satellite_id == SATELLITE_ID
        assert event.tenant_id == TENANT_ID
        assert event.layer_name == LAYER_NAME
        assert event.error != ""


# ===========================================================================
# Artifact Sync Worker Tests
# ===========================================================================


class TestArtifactSyncCopiesConnectorArtifacts:
    """Connector artifacts copied from primary to satellite."""

    def test_connector_artifacts_synced(self, aws_env):
        from workers.satellite_artifact_sync.handler import _sync_prefix_to_satellite

        # Upload some connector artifacts to primary bucket
        s3 = boto3.client("s3", region_name=PRIMARY_REGION)
        s3.put_object(
            Bucket=PRIMARY_ARTIFACT_BUCKET,
            Key="connectors/s3-connector/1.0.0/handler.zip",
            Body=b"connector-zip-1",
        )
        s3.put_object(
            Bucket=PRIMARY_ARTIFACT_BUCKET,
            Key="connectors/s3-connector/2.0.0/handler.zip",
            Body=b"connector-zip-2",
        )

        copied = _sync_prefix_to_satellite(
            prefix="connectors/",
            artifact_bucket=SATELLITE_ARTIFACT_BUCKET,
            region=SATELLITE_REGION,
            credentials=None,
        )

        assert copied == 2

        # Verify objects exist in satellite bucket
        sat_s3 = boto3.client("s3", region_name=SATELLITE_REGION)
        resp = sat_s3.list_objects_v2(Bucket=SATELLITE_ARTIFACT_BUCKET, Prefix="connectors/")
        keys = [obj["Key"] for obj in resp.get("Contents", [])]
        assert "connectors/s3-connector/1.0.0/handler.zip" in keys
        assert "connectors/s3-connector/2.0.0/handler.zip" in keys


class TestArtifactSyncCopiesNodePackages:
    """Node packages copied from primary to satellite."""

    def test_node_packages_synced(self, aws_env):
        from workers.satellite_artifact_sync.handler import _sync_prefix_to_satellite

        # Upload some node packages to primary bucket
        s3 = boto3.client("s3", region_name=PRIMARY_REGION)
        s3.put_object(
            Bucket=PRIMARY_ARTIFACT_BUCKET,
            Key="nodes/text-splitter/v2.0.0/handler.zip",
            Body=b"node-zip-1",
        )

        copied = _sync_prefix_to_satellite(
            prefix="nodes/",
            artifact_bucket=SATELLITE_ARTIFACT_BUCKET,
            region=SATELLITE_REGION,
            credentials=None,
        )

        assert copied == 1

        sat_s3 = boto3.client("s3", region_name=SATELLITE_REGION)
        resp = sat_s3.get_object(
            Bucket=SATELLITE_ARTIFACT_BUCKET,
            Key="nodes/text-splitter/v2.0.0/handler.zip",
        )
        assert resp["Body"].read() == b"node-zip-1"


class TestArtifactSyncStatusCurrent:
    """artifactSyncStatus set to ``current`` on success."""

    def test_sync_sets_artifact_status_current(self, aws_env):
        from workers.satellite_artifact_sync.handler import sync_artifacts_to_satellite

        # Upload some artifacts to primary
        s3 = boto3.client("s3", region_name=PRIMARY_REGION)
        s3.put_object(
            Bucket=PRIMARY_ARTIFACT_BUCKET,
            Key="connectors/test/handler.zip",
            Body=b"test-zip",
        )

        satellite = _insert_satellite()

        from infra.satellite_repository import SatelliteRepository

        repo = SatelliteRepository(CONFIG_TABLE)

        with patch("workers.satellite_artifact_sync.handler.publish_event"):
            result = sync_artifacts_to_satellite(satellite, repo)

        assert result["status"] == "success"
        assert result["objects_copied"] >= 1

        # Verify DynamoDB record updated
        sat = _get_satellite()
        assert sat is not None
        assert sat["artifact_sync_status"] == "current"


class TestArtifactSyncStatusFailed:
    """artifactSyncStatus set to ``failed`` on error."""

    def test_sync_sets_artifact_status_failed_on_error(self, aws_env):
        from workers.satellite_artifact_sync.handler import sync_artifacts_to_satellite

        # Upload an artifact so there's something to copy
        s3 = boto3.client("s3", region_name=PRIMARY_REGION)
        s3.put_object(
            Bucket=PRIMARY_ARTIFACT_BUCKET,
            Key="connectors/fail-test/handler.zip",
            Body=b"fail-zip",
        )

        # Use a nonexistent satellite bucket so the PUT fails
        satellite = _insert_satellite(artifact_bucket="nonexistent-satellite-bucket")

        from infra.satellite_repository import SatelliteRepository

        repo = SatelliteRepository(CONFIG_TABLE)
        publish_mock = MagicMock()

        with patch("workers.satellite_artifact_sync.handler.publish_event", publish_mock):
            result = sync_artifacts_to_satellite(satellite, repo)

        assert result["status"] == "failed"
        assert "error" in result

        # Verify DynamoDB record updated to failed
        sat = _get_satellite()
        assert sat is not None
        assert sat["artifact_sync_status"] == "failed"

        # Verify SatelliteArtifactSyncFailed event was published
        publish_mock.assert_called_once()
        event = publish_mock.call_args[0][0]
        assert event.detail_type == "SatelliteArtifactSyncFailed"
        assert event.satellite_id == SATELLITE_ID


# ===========================================================================
# Trigger: CodeBuild's build state change for a satellite-synced layer
# ===========================================================================

PROJECT = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-layer-shared-utilities-py313-arm64"


def _codebuild_event(project: str) -> dict[str, Any]:
    return {
        "source": "aws.codebuild",
        "detail-type": "CodeBuild Build State Change",
        "detail": {"build-status": "SUCCEEDED", "project-name": project},
    }


class TestLayerSyncTrigger:
    @pytest.fixture
    def handler_mod(self, aws_env, monkeypatch):
        monkeypatch.setenv(
            "SATELLITE_LAYER_BUILD_PROJECTS", json.dumps({PROJECT: "shared-utilities"})
        )
        import workers.satellite_layer_sync.handler as layer_mod

        return layer_mod

    def _run(self, mod, event):
        with patch.object(mod, "sync_layer_to_satellite") as sync:
            sync.return_value = {"status": "success"}
            result = mod.handler.__wrapped__(event, None)
        return result, sync

    def test_a_mapped_codebuild_build_syncs_its_layer_to_every_active_satellite(self, handler_mod):
        _insert_satellite(status="active")
        result, sync = self._run(handler_mod, _codebuild_event(PROJECT))
        assert result["synced"] == 1
        satellite, layer_name, s3_key, _repo = sync.call_args.args
        assert satellite["satellite_id"] == SATELLITE_ID
        assert layer_name == "shared-utilities"
        assert s3_key == "layers/shared-utilities/latest.zip"

    def test_an_unmapped_project_is_ignored(self, handler_mod):
        _insert_satellite(status="active")
        result, sync = self._run(handler_mod, _codebuild_event("ml-dev-layer-other-py313-x86_64"))
        assert result == {"status": "ignored"}
        sync.assert_not_called()

    def test_the_direct_invoke_shape_still_works(self, handler_mod):
        _insert_satellite(status="active")
        result, sync = self._run(handler_mod, {"detail": {"layerName": "shared-utilities"}})
        assert result["synced"] == 1
        assert sync.call_args.args[2] == "layers/shared-utilities/latest.zip"

    def test_inactive_satellites_are_not_synced(self, handler_mod):
        _insert_satellite(status="decommissioned")
        result, sync = self._run(handler_mod, _codebuild_event(PROJECT))
        assert result == {"status": "ok", "synced": 0, "failed": 0}
        sync.assert_not_called()


# ===========================================================================
# Inventory read failure must FAIL the run, not report "nothing to sync"
# ===========================================================================


class TestInventoryReadFailureFailsClosed:
    """A DynamoDB failure listing satellites must not look like success."""

    def _failing_repo(self):
        from botocore.exceptions import ClientError

        repo = MagicMock()
        repo._table.scan.side_effect = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}},
            "Scan",
        )
        return repo

    def test_layer_sync_scan_error_raises(self, aws_env):
        from workers.satellite_layer_sync.handler import _scan_all_active_satellites

        with pytest.raises(Exception, match="ProvisionedThroughputExceededException"):
            _scan_all_active_satellites(self._failing_repo())

    def test_artifact_sync_scan_error_raises(self, aws_env):
        from workers.satellite_artifact_sync.handler import _scan_all_active_satellites

        with pytest.raises(Exception, match="ProvisionedThroughputExceededException"):
            _scan_all_active_satellites(self._failing_repo())

    def test_layer_sync_genuinely_empty_is_still_ok(self, aws_env):
        """Regression guard: a real empty scan still returns [] (no satellites)."""
        from infra.satellite_repository import SatelliteRepository
        from workers.satellite_layer_sync.handler import _scan_all_active_satellites

        assert _scan_all_active_satellites(SatelliteRepository(CONFIG_TABLE)) == []


# ===========================================================================
# The inventory scan finds what SatelliteRepository actually writes
# ===========================================================================


class TestScanFindsRegisteredSatellites:
    """Both sync workers must find a satellite registered through the repository.

    The artifact sync filtered on ``entityType``; the repository writes ``entity_type``,
    so the scan matched nothing and artifact sync never ran for any satellite.
    """

    def _register(self, status: str):
        from infra.satellite_repository import SatelliteRepository

        repo = SatelliteRepository(CONFIG_TABLE)
        repo.create_satellite(
            {
                "tenantId": TENANT_ID,
                "region": SATELLITE_REGION,
                "accountId": ACCOUNT_ID,
                "satelliteId": SATELLITE_ID,
                "type": "same-account",
                "status": status,
                "artifactBucket": SATELLITE_ARTIFACT_BUCKET,
            }
        )
        return repo

    @pytest.mark.parametrize(
        "module",
        ["workers.satellite_artifact_sync.handler", "workers.satellite_layer_sync.handler"],
    )
    def test_an_active_registered_satellite_is_returned(self, aws_env, module):
        repo = self._register("active")
        scan = importlib.import_module(module)._scan_all_active_satellites
        found = scan(repo)
        assert [s["satellite_id"] for s in found] == [SATELLITE_ID]

    @pytest.mark.parametrize(
        "module",
        ["workers.satellite_artifact_sync.handler", "workers.satellite_layer_sync.handler"],
    )
    def test_an_inactive_registered_satellite_is_not(self, aws_env, module):
        repo = self._register("decommissioned")
        scan = importlib.import_module(module)._scan_all_active_satellites
        assert scan(repo) == []
