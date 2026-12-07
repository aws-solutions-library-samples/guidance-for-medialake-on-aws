"""Tests for satellite async job provisioning and decommissioning.

Tests cover:
  - EventBridge rules created on satellite default bus
  - Cross-region forwarding target configured
  - MediaConvert infrastructure created in satellite
  - Decommission removes rules and roles but retains media-assets bucket

"""

from __future__ import annotations

import json
import sys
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

# Ensure config src is importable
_config_src = str(Path(__file__).resolve().parents[4] / "src" / "config")
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

# Test constants
ENVIRONMENT = "dev"
RESOURCE_PREFIX = "ml"
PRIMARY_ACCOUNT_ID = "999999999999"
PRIMARY_REGION = "us-east-1"
PRIMARY_EVENT_BUS_NAME = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-events"
SATELLITE_REGION = "eu-west-1"
SATELLITE_ACCOUNT_ID = "123456789012"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def aws_env(monkeypatch):
    """Set up moto mock + env vars for async job provisioner."""
    monkeypatch.setenv("ENVIRONMENT", ENVIRONMENT)
    monkeypatch.setenv("RESOURCE_PREFIX", RESOURCE_PREFIX)
    monkeypatch.setenv("PRIMARY_ACCOUNT_ID", PRIMARY_ACCOUNT_ID)
    monkeypatch.setenv("PRIMARY_REGION", PRIMARY_REGION)
    monkeypatch.setenv("EVENT_BUS_NAME", PRIMARY_EVENT_BUS_NAME)
    monkeypatch.setenv("AWS_DEFAULT_REGION", PRIMARY_REGION)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "config")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "ConfigService")

    with mock_aws():
        # Create primary EventBridge bus
        events = boto3.client("events", region_name=PRIMARY_REGION)
        try:
            events.create_event_bus(Name=PRIMARY_EVENT_BUS_NAME)
        except Exception:
            pass

        # Reload module to pick up env vars
        import importlib

        import workers.satellite_manager.async_job_provisioner as provisioner_mod

        importlib.reload(provisioner_mod)

        yield


# ===========================================================================
# EventBridge Rules on Satellite Default Bus
# ===========================================================================


class TestAsyncJobForwardingRules:
    """Test that EventBridge rules are created on the satellite default bus."""

    def test_creates_forwarding_rules_on_default_bus(self, aws_env):
        """Provision async job forwarding and verify rules exist on default bus."""
        from workers.satellite_manager.async_job_provisioner import (
            provision_async_job_forwarding,
        )

        result = provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        assert "forwarding_role_arn" in result
        assert "rule_arns" in result
        assert len(result["rule_arns"]) == 4  # MC, Transcribe, Rekognition, Bedrock

        # Verify rules exist on default bus
        events = boto3.client("events", region_name=SATELLITE_REGION)
        rules = events.list_rules(EventBusName="default")["Rules"]
        rule_names = [r["Name"] for r in rules]

        expected_suffixes = [
            "mediaconvert-completion",
            "transcribe-completion",
            "rekognition-completion",
            "bedrock-completion",
        ]
        for suffix in expected_suffixes:
            expected_name = (
                f"{RESOURCE_PREFIX}-{ENVIRONMENT}-async-{suffix}"
                f"-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
            )
            assert expected_name in rule_names, f"Rule {expected_name} not found"

    def test_mediaconvert_rule_event_pattern(self, aws_env):
        """Verify MediaConvert rule has correct event pattern."""
        from workers.satellite_manager.async_job_provisioner import (
            provision_async_job_forwarding,
        )

        provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        events = boto3.client("events", region_name=SATELLITE_REGION)
        rule_name = (
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-async-mediaconvert-completion"
            f"-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
        )
        rule = events.describe_rule(Name=rule_name, EventBusName="default")
        pattern = json.loads(rule["EventPattern"])

        assert pattern["source"] == ["aws.mediaconvert"]
        assert pattern["detail-type"] == ["MediaConvert Job State Change"]
        assert pattern["detail"]["status"] == ["COMPLETE", "ERROR", "CANCELED"]

    def test_transcribe_rule_event_pattern(self, aws_env):
        """Verify Transcribe rule has correct event pattern."""
        from workers.satellite_manager.async_job_provisioner import (
            provision_async_job_forwarding,
        )

        provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        events = boto3.client("events", region_name=SATELLITE_REGION)
        rule_name = (
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-async-transcribe-completion"
            f"-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
        )
        rule = events.describe_rule(Name=rule_name, EventBusName="default")
        pattern = json.loads(rule["EventPattern"])

        assert pattern["source"] == ["aws.transcribe"]
        assert pattern["detail-type"] == ["Transcribe Job State Change"]
        assert pattern["detail"]["TranscriptionJobStatus"] == ["COMPLETED", "FAILED"]

    def test_rekognition_rule_event_pattern(self, aws_env):
        """Verify Rekognition rule has correct event pattern (no detail filter)."""
        from workers.satellite_manager.async_job_provisioner import (
            provision_async_job_forwarding,
        )

        provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        events = boto3.client("events", region_name=SATELLITE_REGION)
        rule_name = (
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-async-rekognition-completion"
            f"-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
        )
        rule = events.describe_rule(Name=rule_name, EventBusName="default")
        pattern = json.loads(rule["EventPattern"])

        assert pattern["source"] == ["aws.rekognition"]
        assert pattern["detail-type"] == ["Rekognition Video Analysis Complete"]
        assert "detail" not in pattern

    def test_bedrock_rule_event_pattern(self, aws_env):
        """Verify Bedrock rule has correct event pattern (no detail filter)."""
        from workers.satellite_manager.async_job_provisioner import (
            provision_async_job_forwarding,
        )

        provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        events = boto3.client("events", region_name=SATELLITE_REGION)
        rule_name = (
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-async-bedrock-completion"
            f"-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
        )
        rule = events.describe_rule(Name=rule_name, EventBusName="default")
        pattern = json.loads(rule["EventPattern"])

        assert pattern["source"] == ["aws.bedrock"]
        assert pattern["detail-type"] == ["Batch Inference Job State Change"]
        assert "detail" not in pattern


# ===========================================================================
# Cross-Region Forwarding Target
# ===========================================================================


class TestCrossRegionForwardingTarget:
    """Test that cross-region forwarding targets are configured correctly."""

    def test_forwarding_role_created(self, aws_env):
        """Verify IAM role for cross-region forwarding is created."""
        from workers.satellite_manager.async_job_provisioner import (
            provision_async_job_forwarding,
        )

        result = provision_async_job_forwarding(  # noqa: F841
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        # Verify role exists
        iam = boto3.client("iam", region_name=SATELLITE_REGION)
        role_name = (
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-async-fwd-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
        )
        role = iam.get_role(RoleName=role_name)["Role"]

        # Verify trust policy allows events.amazonaws.com
        # moto returns AssumeRolePolicyDocument as dict, not JSON string
        trust_policy = role["AssumeRolePolicyDocument"]
        if isinstance(trust_policy, str):
            trust_policy = json.loads(trust_policy)
        assert any(
            stmt.get("Principal", {}).get("Service") == "events.amazonaws.com"
            for stmt in trust_policy["Statement"]
        )

    def test_forwarding_role_has_put_events_permission(self, aws_env):
        """Verify forwarding role has PutEvents permission on primary bus."""
        from workers.satellite_manager.async_job_provisioner import (
            provision_async_job_forwarding,
        )

        provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        iam = boto3.client("iam", region_name=SATELLITE_REGION)
        role_name = (
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-async-fwd-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
        )
        policy = iam.get_role_policy(RoleName=role_name, PolicyName="async-job-forwarding")
        # moto returns PolicyDocument as dict, not JSON string
        policy_doc = policy["PolicyDocument"]
        if isinstance(policy_doc, str):
            policy_doc = json.loads(policy_doc)

        # Verify PutEvents action on primary bus
        primary_bus_arn = (
            f"arn:aws:events:{PRIMARY_REGION}:{PRIMARY_ACCOUNT_ID}"
            f":event-bus/{PRIMARY_EVENT_BUS_NAME}"
        )
        assert any(
            "events:PutEvents" in stmt.get("Action", [])
            and primary_bus_arn in stmt.get("Resource", "")
            for stmt in policy_doc["Statement"]
        )

    def test_rules_have_cross_region_target(self, aws_env):
        """Verify each rule has a target pointing to the primary bus."""
        from workers.satellite_manager.async_job_provisioner import (
            provision_async_job_forwarding,
        )

        provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        events = boto3.client("events", region_name=SATELLITE_REGION)
        primary_bus_arn = (
            f"arn:aws:events:{PRIMARY_REGION}:{PRIMARY_ACCOUNT_ID}"
            f":event-bus/{PRIMARY_EVENT_BUS_NAME}"
        )

        suffixes = [
            "mediaconvert-completion",
            "transcribe-completion",
            "rekognition-completion",
            "bedrock-completion",
        ]
        for suffix in suffixes:
            rule_name = (
                f"{RESOURCE_PREFIX}-{ENVIRONMENT}-async-{suffix}"
                f"-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
            )
            targets = events.list_targets_by_rule(Rule=rule_name, EventBusName="default")["Targets"]
            assert len(targets) >= 1, f"No targets for rule {rule_name}"
            assert targets[0]["Arn"] == primary_bus_arn

    def test_provisioning_is_idempotent(self, aws_env):
        """Running provisioning twice should not error or create duplicates."""
        from workers.satellite_manager.async_job_provisioner import (
            provision_async_job_forwarding,
        )

        result1 = provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )
        result2 = provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        assert result1["forwarding_role_arn"] == result2["forwarding_role_arn"]
        assert len(result2["rule_arns"]) == 4


# ===========================================================================
# MediaConvert Infrastructure in Satellite
# ===========================================================================


class TestMediaConvertInfrastructure:
    """Test that MediaConvert infrastructure is created in the satellite region."""

    def test_creates_media_assets_bucket(self, aws_env):
        """Verify media-assets bucket is created with correct name."""
        from workers.satellite_manager.async_job_provisioner import (
            create_media_assets_bucket,
        )

        bucket_name = create_media_assets_bucket(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        expected_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-media-assets-{SATELLITE_REGION}-{SATELLITE_ACCOUNT_ID[:6]}"
        assert bucket_name == expected_name

        # Verify bucket exists
        s3 = boto3.client("s3", region_name=SATELLITE_REGION)
        s3.head_bucket(Bucket=bucket_name)

    def test_media_assets_bucket_blocks_public_access(self, aws_env):
        """Verify media-assets bucket has public access blocked."""
        from workers.satellite_manager.async_job_provisioner import (
            create_media_assets_bucket,
        )

        bucket_name = create_media_assets_bucket(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        s3 = boto3.client("s3", region_name=SATELLITE_REGION)
        public_access = s3.get_public_access_block(Bucket=bucket_name)[
            "PublicAccessBlockConfiguration"
        ]
        assert public_access["BlockPublicAcls"] is True
        assert public_access["IgnorePublicAcls"] is True
        assert public_access["BlockPublicPolicy"] is True
        assert public_access["RestrictPublicBuckets"] is True

    def test_creates_mediaconvert_execution_role(self, aws_env):
        """Verify MediaConvert execution role is created with correct trust policy."""
        from workers.satellite_manager.async_job_provisioner import (
            create_mediaconvert_execution_role,
        )

        bucket_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-media-assets-{SATELLITE_REGION}-{SATELLITE_ACCOUNT_ID[:6]}"
        role_arn = create_mediaconvert_execution_role(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            output_bucket_name=bucket_name,
            credentials=None,
        )

        assert role_arn is not None

        # Verify role exists and has correct trust policy
        iam = boto3.client("iam", region_name=SATELLITE_REGION)
        role_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-mediaconvert-exec-{SATELLITE_REGION}"
        role = iam.get_role(RoleName=role_name)["Role"]
        # moto returns AssumeRolePolicyDocument as dict, not JSON string
        trust_policy = role["AssumeRolePolicyDocument"]
        if isinstance(trust_policy, str):
            trust_policy = json.loads(trust_policy)

        assert any(
            stmt.get("Principal", {}).get("Service") == "mediaconvert.amazonaws.com"
            for stmt in trust_policy["Statement"]
        )

    def test_mediaconvert_role_has_s3_permissions(self, aws_env):
        """Verify MediaConvert execution role has S3 read/write permissions."""
        from workers.satellite_manager.async_job_provisioner import (
            create_mediaconvert_execution_role,
        )

        bucket_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-media-assets-{SATELLITE_REGION}-{SATELLITE_ACCOUNT_ID[:6]}"
        create_mediaconvert_execution_role(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            output_bucket_name=bucket_name,
            credentials=None,
        )

        iam = boto3.client("iam", region_name=SATELLITE_REGION)
        role_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-mediaconvert-exec-{SATELLITE_REGION}"
        policy = iam.get_role_policy(RoleName=role_name, PolicyName="mediaconvert-execution")
        # moto returns PolicyDocument as dict, not JSON string
        policy_doc = policy["PolicyDocument"]
        if isinstance(policy_doc, str):
            policy_doc = json.loads(policy_doc)

        # Check S3 read statement
        s3_read_stmt = next(
            (s for s in policy_doc["Statement"] if s.get("Sid") == "S3ReadSourceBuckets"),
            None,
        )
        assert s3_read_stmt is not None
        assert "s3:GetObject" in s3_read_stmt["Action"]

        # Check S3 write statement
        s3_write_stmt = next(
            (s for s in policy_doc["Statement"] if s.get("Sid") == "S3WriteOutputBucket"),
            None,
        )
        assert s3_write_stmt is not None
        assert "s3:PutObject" in s3_write_stmt["Action"]
        assert f"arn:aws:s3:::{bucket_name}/*" in s3_write_stmt["Resource"]

    def test_stores_ssm_parameters(self, aws_env):
        """Verify SSM parameters are stored in the satellite region."""
        from workers.satellite_manager.async_job_provisioner import (
            store_satellite_ssm_parameters,
        )

        store_satellite_ssm_parameters(
            region=SATELLITE_REGION,
            execution_role_arn="arn:aws:iam::123456789012:role/test-role",
            output_bucket_name="test-bucket",
            endpoint_url="https://mediaconvert.eu-west-1.amazonaws.com",
            credentials=None,
        )

        ssm = boto3.client("ssm", region_name=SATELLITE_REGION)

        # Verify execution role ARN
        param = ssm.get_parameter(
            Name=f"/{RESOURCE_PREFIX}/{ENVIRONMENT}/mediaconvert/execution-role-arn"
        )
        assert param["Parameter"]["Value"] == "arn:aws:iam::123456789012:role/test-role"

        # Verify output bucket name
        param = ssm.get_parameter(
            Name=f"/{RESOURCE_PREFIX}/{ENVIRONMENT}/mediaconvert/output-bucket-name"
        )
        assert param["Parameter"]["Value"] == "test-bucket"

        # Verify endpoint URL
        param = ssm.get_parameter(
            Name=f"/{RESOURCE_PREFIX}/{ENVIRONMENT}/mediaconvert/endpoint-url"
        )
        assert param["Parameter"]["Value"] == "https://mediaconvert.eu-west-1.amazonaws.com"

    def test_provision_mediaconvert_infrastructure_full(self, aws_env):
        """Test the full MediaConvert infrastructure provisioning flow."""
        from workers.satellite_manager.async_job_provisioner import (
            provision_mediaconvert_infrastructure,
        )

        # Mock describe_endpoints since moto may not support MediaConvert
        with patch(
            "workers.satellite_manager.async_job_provisioner.discover_mediaconvert_endpoint",
            return_value="https://abc123.mediaconvert.eu-west-1.amazonaws.com",
        ):
            result = provision_mediaconvert_infrastructure(
                region=SATELLITE_REGION,
                account_id=SATELLITE_ACCOUNT_ID,
                credentials=None,
            )

        assert "execution_role_arn" in result
        assert "output_bucket_name" in result
        assert "endpoint_url" in result
        assert result["endpoint_url"] == "https://abc123.mediaconvert.eu-west-1.amazonaws.com"

        expected_bucket = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-media-assets-{SATELLITE_REGION}-{SATELLITE_ACCOUNT_ID[:6]}"
        assert result["output_bucket_name"] == expected_bucket


# ===========================================================================
# Decommission Removes Rules
# ===========================================================================


class TestDecommissionAsyncJobResources:
    """Test that decommission removes rules and roles but retains bucket."""

    def test_decommission_removes_forwarding_rules(self, aws_env):
        """Provision then decommission — verify rules are removed from default bus."""
        from workers.satellite_manager.async_job_provisioner import (
            decommission_async_job_forwarding,
            provision_async_job_forwarding,
        )

        # First provision
        provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        # Verify rules exist
        events = boto3.client("events", region_name=SATELLITE_REGION)
        rules_before = events.list_rules(EventBusName="default")["Rules"]
        assert len(rules_before) == 4

        # Decommission
        result = decommission_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        assert result["removed_rules"] == 4
        assert result["role_removed"] is True

        # Verify rules are gone
        rules_after = events.list_rules(EventBusName="default")["Rules"]
        async_rules = [
            r for r in rules_after if "async" in r["Name"] and SATELLITE_ACCOUNT_ID in r["Name"]
        ]
        assert len(async_rules) == 0

    def test_decommission_removes_forwarding_role(self, aws_env):
        """Verify forwarding IAM role is deleted on decommission."""
        from workers.satellite_manager.async_job_provisioner import (
            decommission_async_job_forwarding,
            provision_async_job_forwarding,
        )

        provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        decommission_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        # Verify role is gone
        iam = boto3.client("iam", region_name=SATELLITE_REGION)
        role_name = (
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-async-fwd-{SATELLITE_ACCOUNT_ID}-{SATELLITE_REGION}"
        )
        with pytest.raises(iam.exceptions.NoSuchEntityException):
            iam.get_role(RoleName=role_name)

    def test_decommission_removes_mediaconvert_role(self, aws_env):
        """Verify MediaConvert execution role is deleted on decommission."""
        from workers.satellite_manager.async_job_provisioner import (
            create_mediaconvert_execution_role,
            decommission_mediaconvert_role,
        )

        bucket_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-media-assets-{SATELLITE_REGION}-{SATELLITE_ACCOUNT_ID[:6]}"
        create_mediaconvert_execution_role(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            output_bucket_name=bucket_name,
            credentials=None,
        )

        # Decommission
        removed = decommission_mediaconvert_role(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )
        assert removed is True

        # Verify role is gone
        iam = boto3.client("iam", region_name=SATELLITE_REGION)
        role_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-mediaconvert-exec-{SATELLITE_REGION}"
        with pytest.raises(iam.exceptions.NoSuchEntityException):
            iam.get_role(RoleName=role_name)

    def test_decommission_retains_media_assets_bucket(self, aws_env):
        """Verify media-assets bucket is NOT deleted on decommission (data retention)."""
        from workers.satellite_manager.async_job_provisioner import (
            create_media_assets_bucket,
            decommission_async_job_infrastructure,
        )

        # Create bucket
        bucket_name = create_media_assets_bucket(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        # Also provision forwarding so decommission has something to remove
        from workers.satellite_manager.async_job_provisioner import (
            provision_async_job_forwarding,
        )

        provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        # Full decommission
        result = decommission_async_job_infrastructure(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        assert result["media_assets_bucket_retained"] is True

        # Verify bucket still exists
        s3 = boto3.client("s3", region_name=SATELLITE_REGION)
        s3.head_bucket(Bucket=bucket_name)  # Should not raise

    def test_decommission_is_idempotent(self, aws_env):
        """Running decommission twice should not error."""
        from workers.satellite_manager.async_job_provisioner import (
            decommission_async_job_forwarding,
            provision_async_job_forwarding,
        )

        provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        # First decommission
        result1 = decommission_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )
        assert result1["removed_rules"] == 4
        assert result1["role_removed"] is True

        # Second decommission should not raise any errors
        result2 = decommission_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )
        # Role should still report as removed (idempotent)
        assert result2["role_removed"] is True


class TestDecommissionRemovesSatelliteSsmParameters:
    """The satellite SSM parameters are written at RUNTIME, in the satellite

    region, so they are not CloudFormation resources and `cdk destroy` cannot
    remove them. Nothing deleted them either, so they outlived the deployment
    that created them — still publishing a MediaConvert execution-role ARN that
    decommission had already deleted.
    """

    def _store(self):
        from workers.satellite_manager.async_job_provisioner import (
            store_satellite_ssm_parameters,
        )

        store_satellite_ssm_parameters(
            region=SATELLITE_REGION,
            execution_role_arn="arn:aws:iam::123456789012:role/test-role",
            output_bucket_name="test-bucket",
            endpoint_url="https://mediaconvert.eu-west-1.amazonaws.com",
            credentials=None,
        )

    def test_parameters_are_deleted(self, aws_env):
        from workers.satellite_manager.async_job_provisioner import (
            delete_satellite_ssm_parameters,
        )

        self._store()
        ssm = boto3.client("ssm", region_name=SATELLITE_REGION)
        assert len(ssm.describe_parameters()["Parameters"]) == 3

        deleted, failed = delete_satellite_ssm_parameters(region=SATELLITE_REGION, credentials=None)

        assert len(deleted) == 3
        assert failed == []
        assert ssm.describe_parameters()["Parameters"] == []

    def test_deletion_is_idempotent(self, aws_env):
        """A second decommission, or a partial one, must not raise."""
        from workers.satellite_manager.async_job_provisioner import (
            delete_satellite_ssm_parameters,
        )

        self._store()
        delete_satellite_ssm_parameters(region=SATELLITE_REGION, credentials=None)

        # Already gone: ParameterNotFound is expected, not an error.
        assert delete_satellite_ssm_parameters(region=SATELLITE_REGION, credentials=None) == (
            [],
            [],
        )

    def test_a_failed_deletion_is_reported_not_swallowed(self, aws_env, monkeypatch):
        """A parameter that could not be deleted must not read as decommissioned.

        It is still publishing a dangling reference, so reporting success would
        tell an operator the region is clean when it is not.
        """
        from botocore.exceptions import ClientError
        from workers.satellite_manager import async_job_provisioner as mod

        real_client = mod._boto_client

        def _client(service, region, credentials):
            client = real_client(service, region, credentials)
            if service != "ssm":
                return client
            calls = {"n": 0}
            original_delete = client.delete_parameter

            def delete_parameter(**kwargs):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise ClientError(
                        {"Error": {"Code": "AccessDeniedException", "Message": "denied"}},
                        "DeleteParameter",
                    )
                return original_delete(**kwargs)

            client.delete_parameter = delete_parameter
            return client

        monkeypatch.setattr(mod, "_boto_client", _client)

        self._store()
        deleted, failed = mod.delete_satellite_ssm_parameters(
            region=SATELLITE_REGION, credentials=None
        )

        # Every parameter is still attempted — one failure does not abort the rest.
        assert len(deleted) == 2
        assert len(failed) == 1

    def test_full_decommission_reports_incomplete_when_ssm_fails(self, aws_env, monkeypatch):
        from workers.satellite_manager import async_job_provisioner as mod

        monkeypatch.setattr(
            mod,
            "delete_satellite_ssm_parameters",
            lambda region, credentials=None: ([], ["/x/y/z"]),
        )
        mod.provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        result = mod.decommission_async_job_infrastructure(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        assert result["decommissioned"] is False
        assert result["ssm_parameters_failed"] == ["/x/y/z"]

    def test_full_decommission_removes_them(self, aws_env):
        """The parameters go with the rest of the teardown, not separately."""
        from workers.satellite_manager.async_job_provisioner import (
            decommission_async_job_infrastructure,
            provision_async_job_forwarding,
        )

        provision_async_job_forwarding(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )
        self._store()

        result = decommission_async_job_infrastructure(
            region=SATELLITE_REGION,
            account_id=SATELLITE_ACCOUNT_ID,
            credentials=None,
        )

        assert len(result["ssm_parameters_removed"]) == 3
        ssm = boto3.client("ssm", region_name=SATELLITE_REGION)
        assert ssm.describe_parameters()["Parameters"] == []
        # The bucket is still deliberately retained — this change does not widen
        # what decommission destroys beyond the pointers.
        assert result["media_assets_bucket_retained"] is True
