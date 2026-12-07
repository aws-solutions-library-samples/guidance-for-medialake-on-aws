"""Tests for CrossAccountConnectorProvisioner."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from connectors.infra.cross_account_connector import (
    CrossAccountConnectorProvisioner,
    assume_role,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CUSTOMER_ACCOUNT = "222222222222"
CUSTOMER_REGION = "eu-west-1"
ML_ACCOUNT = "111111111111"
ML_REGION = "us-east-1"
TRUST_ROLE_ARN = f"arn:aws:iam::{CUSTOMER_ACCOUNT}:role/ml-dev-MediaLakeTrustRole"
EXECUTION_ROLE_ARN = f"arn:aws:iam::{CUSTOMER_ACCOUNT}:role/ml-dev-MediaLakeExecutionRole"
EXTERNAL_ID = "ml-ext-tenant123-abc123"
CONNECTOR_ID = "abcd1234-5678-9012-3456-789012345678"
SHORT_ID = CONNECTOR_ID[:8]  # "abcd1234"
BUCKET_NAME = "partner-media-eu"
SQS_QUEUE_ARN = f"arn:aws:sqs:{ML_REGION}:{ML_ACCOUNT}:ml-dev-connector-{SHORT_ID}-ingestion"
SQS_QUEUE_URL = (
    f"https://sqs.{ML_REGION}.amazonaws.com/{ML_ACCOUNT}/ml-dev-connector-{SHORT_ID}-ingestion"
)
RULE_ARN = (
    f"arn:aws:events:{CUSTOMER_REGION}:{CUSTOMER_ACCOUNT}:rule/ml-dev-connector-{SHORT_ID}-rule"
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _pin_resource_naming(monkeypatch):
    """Pin RESOURCE_PREFIX/ENVIRONMENT so the customer-account rule name resolves
    deterministically to <prefix>-<env>-connector-*."""
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")


@pytest.fixture()
def mock_sts():
    """Mock STS client for AssumeRole calls."""
    with patch("connectors.infra.cross_account_connector.boto3") as mock_boto3:
        sts_client = MagicMock()
        sts_client.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "AKIAIOSFODNN7EXAMPLE",
                "SecretAccessKey": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
                "SessionToken": "FwoGZXIvYXdzEBYaDH...",
                "Expiration": "2025-01-01T00:00:00Z",
            }
        }
        mock_boto3.client.return_value = sts_client
        yield sts_client


@pytest.fixture()
def provisioner():
    """Create a CrossAccountConnectorProvisioner with mocked clients."""
    p = CrossAccountConnectorProvisioner(
        customer_account_id=CUSTOMER_ACCOUNT,
        customer_region=CUSTOMER_REGION,
        media_lake_account_id=ML_ACCOUNT,
        media_lake_region=ML_REGION,
        trust_role_arn=TRUST_ROLE_ARN,
        external_id=EXTERNAL_ID,
        execution_role_arn=EXECUTION_ROLE_ARN,
    )
    # Inject mock clients directly to avoid real AWS calls
    p._customer_events = MagicMock()
    p._ml_sqs = MagicMock()
    p._customer_credentials = {
        "aws_access_key_id": "AKIAIOSFODNN7EXAMPLE",
        "aws_secret_access_key": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "aws_session_token": "FwoGZXIvYXdzEBYaDH...",
    }
    return p


# =========================================================================
# EventBridge rule creation in customer account
# =========================================================================


class TestCreateCustomerEventBridgeRule:
    """Test EventBridge rule creation in the customer account."""

    def test_creates_rule_on_default_bus(self, provisioner):
        """Rule is created on the customer account default bus."""
        provisioner._customer_events.put_rule.return_value = {"RuleArn": RULE_ARN}

        result = provisioner.create_customer_eventbridge_rule(
            connector_id=CONNECTOR_ID,
            bucket_name=BUCKET_NAME,
            sqs_queue_arn=SQS_QUEUE_ARN,
        )

        call_kwargs = provisioner._customer_events.put_rule.call_args[1]
        assert call_kwargs["EventBusName"] == "default"
        assert call_kwargs["State"] == "ENABLED"
        assert result["rule_name"] == f"ml-dev-connector-{SHORT_ID}-rule"
        assert result["rule_arn"] == RULE_ARN

    def test_rule_matches_s3_created_and_deleted_events(self, provisioner):
        """Event pattern matches S3 Object Created and Object Deleted."""
        provisioner._customer_events.put_rule.return_value = {"RuleArn": RULE_ARN}

        provisioner.create_customer_eventbridge_rule(
            connector_id=CONNECTOR_ID,
            bucket_name=BUCKET_NAME,
            sqs_queue_arn=SQS_QUEUE_ARN,
        )

        call_kwargs = provisioner._customer_events.put_rule.call_args[1]
        pattern = json.loads(call_kwargs["EventPattern"])
        assert pattern["source"] == ["aws.s3"]
        assert "Object Created" in pattern["detail-type"]
        assert "Object Deleted" in pattern["detail-type"]
        assert pattern["detail"]["bucket"]["name"] == [BUCKET_NAME]

    def test_rule_with_prefix_filter(self, provisioner):
        """Event pattern includes prefix filter when specified."""
        provisioner._customer_events.put_rule.return_value = {"RuleArn": RULE_ARN}

        provisioner.create_customer_eventbridge_rule(
            connector_id=CONNECTOR_ID,
            bucket_name=BUCKET_NAME,
            sqs_queue_arn=SQS_QUEUE_ARN,
            prefix="uploads/",
        )

        call_kwargs = provisioner._customer_events.put_rule.call_args[1]
        pattern = json.loads(call_kwargs["EventPattern"])
        assert pattern["detail"]["object"]["key"] == [{"prefix": "uploads/"}]

    def test_target_is_cross_account_sqs_with_delivery_role(self, provisioner):
        """Target is the cross-account SQS queue using MediaLakeEventDeliveryRole."""
        provisioner._customer_events.put_rule.return_value = {"RuleArn": RULE_ARN}

        provisioner.create_customer_eventbridge_rule(
            connector_id=CONNECTOR_ID,
            bucket_name=BUCKET_NAME,
            sqs_queue_arn=SQS_QUEUE_ARN,
        )

        targets_call = provisioner._customer_events.put_targets.call_args[1]
        assert targets_call["EventBusName"] == "default"
        targets = targets_call["Targets"]
        assert len(targets) == 1
        target = targets[0]
        assert target["Arn"] == SQS_QUEUE_ARN
        assert "MediaLakeEventDeliveryRole" in target["RoleArn"]
        assert CUSTOMER_ACCOUNT in target["RoleArn"]


# =========================================================================
# SQS resource policy
# =========================================================================


class TestCrossAccountSqsPolicy:
    """Test SQS resource policy for cross-account EventBridge delivery."""

    def test_sets_policy_allowing_eventbridge_send(self, provisioner):
        """Policy allows sqs:SendMessage from EventBridge service principal."""
        provisioner.set_cross_account_sqs_policy(
            queue_url=SQS_QUEUE_URL,
            queue_arn=SQS_QUEUE_ARN,
            connector_id=CONNECTOR_ID,
            customer_event_rule_arn=RULE_ARN,
        )

        call_kwargs = provisioner._ml_sqs.set_queue_attributes.call_args[1]
        policy = json.loads(call_kwargs["Attributes"]["Policy"])
        stmt = policy["Statement"][0]
        assert stmt["Effect"] == "Allow"
        assert stmt["Action"] == "sqs:SendMessage"
        assert stmt["Principal"] == {"Service": "events.amazonaws.com"}
        assert stmt["Resource"] == SQS_QUEUE_ARN

    def test_policy_scoped_by_rule_arn(self, provisioner):
        """Policy condition scopes access to the specific EventBridge rule ARN."""
        provisioner.set_cross_account_sqs_policy(
            queue_url=SQS_QUEUE_URL,
            queue_arn=SQS_QUEUE_ARN,
            connector_id=CONNECTOR_ID,
            customer_event_rule_arn=RULE_ARN,
        )

        call_kwargs = provisioner._ml_sqs.set_queue_attributes.call_args[1]
        policy = json.loads(call_kwargs["Attributes"]["Policy"])
        condition = policy["Statement"][0]["Condition"]
        assert condition["ArnEquals"]["aws:SourceArn"] == RULE_ARN

    def test_generate_sqs_resource_policy_pure_function(self):
        """generate_sqs_resource_policy returns correct policy without AWS calls."""
        policy = CrossAccountConnectorProvisioner.generate_sqs_resource_policy(
            queue_arn=SQS_QUEUE_ARN,
            customer_event_rule_arn=RULE_ARN,
            connector_id=CONNECTOR_ID,
        )

        assert policy["Version"] == "2012-10-17"
        stmt = policy["Statement"][0]
        assert stmt["Action"] == "sqs:SendMessage"
        assert stmt["Resource"] == SQS_QUEUE_ARN
        assert stmt["Condition"]["ArnEquals"]["aws:SourceArn"] == RULE_ARN


# =========================================================================
# Cross-account S3 read via AssumeRole
# =========================================================================


class TestCrossAccountS3Read:
    """Test cross-account S3 object reading via AssumeRole."""

    @patch("connectors.infra.cross_account_connector.assume_role")
    @patch("connectors.infra.cross_account_connector._boto_client")
    def test_get_cross_account_s3_client_assumes_execution_role(
        self, mock_boto_client, mock_assume
    ):
        """S3 client is created by assuming MediaLakeExecutionRole."""
        mock_assume.return_value = {
            "aws_access_key_id": "AKID",
            "aws_secret_access_key": "SECRET",
            "aws_session_token": "TOKEN",
        }
        mock_s3 = MagicMock()
        mock_boto_client.return_value = mock_s3

        client = CrossAccountConnectorProvisioner.get_cross_account_s3_client(
            execution_role_arn=EXECUTION_ROLE_ARN,
            external_id=EXTERNAL_ID,
            bucket_region=CUSTOMER_REGION,
        )

        mock_assume.assert_called_once_with(
            role_arn=EXECUTION_ROLE_ARN,
            external_id=EXTERNAL_ID,
            session_name="ml-cross-account-s3-read",
            region=CUSTOMER_REGION,
        )
        mock_boto_client.assert_called_once_with(
            "s3",
            CUSTOMER_REGION,
            mock_assume.return_value,
        )
        assert client == mock_s3

    @patch("connectors.infra.cross_account_connector.assume_role")
    @patch("connectors.infra.cross_account_connector._boto_client")
    def test_read_cross_account_s3_object(self, mock_boto_client, mock_assume, provisioner):
        """read_cross_account_s3_object calls GetObject with correct params."""
        mock_s3 = MagicMock()
        mock_s3.get_object.return_value = {
            "Body": b"file-content",
            "ContentType": "image/jpeg",
        }
        mock_assume.return_value = {
            "aws_access_key_id": "AKID",
            "aws_secret_access_key": "SECRET",
            "aws_session_token": "TOKEN",
        }
        mock_boto_client.return_value = mock_s3

        result = provisioner.read_cross_account_s3_object(
            bucket_name=BUCKET_NAME,
            object_key="uploads/photo.jpg",
        )

        mock_s3.get_object.assert_called_once_with(
            Bucket=BUCKET_NAME,
            Key="uploads/photo.jpg",
        )
        assert result["ContentType"] == "image/jpeg"

    def test_read_s3_raises_without_execution_role(self):
        """Raises ValueError if execution_role_arn is not configured."""
        p = CrossAccountConnectorProvisioner(
            customer_account_id=CUSTOMER_ACCOUNT,
            customer_region=CUSTOMER_REGION,
            media_lake_account_id=ML_ACCOUNT,
            media_lake_region=ML_REGION,
            trust_role_arn=TRUST_ROLE_ARN,
            external_id=EXTERNAL_ID,
            execution_role_arn=None,
        )
        p._customer_credentials = {
            "aws_access_key_id": "x",
            "aws_secret_access_key": "y",
            "aws_session_token": "z",
        }

        with pytest.raises(ValueError, match="execution_role_arn is required"):
            p.read_cross_account_s3_object(BUCKET_NAME, "key.txt")


# =========================================================================
# Cross-account connector deletion cleanup
# =========================================================================


class TestDeleteCustomerEventBridgeRule:
    """Test deletion of EventBridge rule from customer account."""

    def test_removes_targets_then_deletes_rule(self, provisioner):
        """Targets are removed before the rule is deleted."""
        provisioner._customer_events.list_targets_by_rule.return_value = {
            "Targets": [{"Id": f"cross-account-sqs-{SHORT_ID}"}]
        }

        result = provisioner.delete_customer_eventbridge_rule(CONNECTOR_ID)

        # Verify targets removed first
        provisioner._customer_events.remove_targets.assert_called_once()
        remove_kwargs = provisioner._customer_events.remove_targets.call_args[1]
        assert remove_kwargs["Rule"] == f"ml-dev-connector-{SHORT_ID}-rule"
        assert remove_kwargs["EventBusName"] == "default"

        # Verify rule deleted
        provisioner._customer_events.delete_rule.assert_called_once()
        delete_kwargs = provisioner._customer_events.delete_rule.call_args[1]
        assert delete_kwargs["Name"] == f"ml-dev-connector-{SHORT_ID}-rule"
        assert delete_kwargs["EventBusName"] == "default"

        assert len(result["deleted"]) == 2

    def test_handles_no_targets(self, provisioner):
        """Deletion works when rule has no targets."""
        provisioner._customer_events.list_targets_by_rule.return_value = {"Targets": []}

        result = provisioner.delete_customer_eventbridge_rule(CONNECTOR_ID)

        provisioner._customer_events.remove_targets.assert_not_called()
        provisioner._customer_events.delete_rule.assert_called_once()
        assert len(result["deleted"]) == 1

    def test_idempotent_when_rule_already_deleted(self, provisioner):
        """Handles ResourceNotFoundException gracefully (idempotent)."""
        error_response = {"Error": {"Code": "ResourceNotFoundException", "Message": "Not found"}}
        exc = type("ResourceNotFoundException", (Exception,), {"response": error_response})()
        provisioner._customer_events.list_targets_by_rule.side_effect = exc

        result = provisioner.delete_customer_eventbridge_rule(CONNECTOR_ID)

        assert result["deleted"] == []

    def test_raises_on_unexpected_error(self, provisioner):
        """Non-ResourceNotFoundException errors are re-raised."""
        error_response = {"Error": {"Code": "AccessDeniedException", "Message": "Denied"}}
        exc = type("AccessDeniedException", (Exception,), {"response": error_response})()
        provisioner._customer_events.list_targets_by_rule.side_effect = exc

        with pytest.raises(Exception):  # noqa: B017
            provisioner.delete_customer_eventbridge_rule(CONNECTOR_ID)


# =========================================================================
# AssumeRole helper
# =========================================================================


class TestAssumeRole:
    """Test the assume_role helper function."""

    @patch("connectors.infra.cross_account_connector.boto3")
    def test_returns_credential_dict(self, mock_boto3):
        """assume_role returns a dict with access key, secret, and token."""
        sts_mock = MagicMock()
        sts_mock.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "AKID",
                "SecretAccessKey": "SECRET",
                "SessionToken": "TOKEN",
                "Expiration": "2025-01-01T00:00:00Z",
            }
        }
        mock_boto3.client.return_value = sts_mock

        creds = assume_role(
            role_arn=TRUST_ROLE_ARN,
            external_id=EXTERNAL_ID,
            session_name="test-session",
        )

        assert creds["aws_access_key_id"] == "AKID"
        assert creds["aws_secret_access_key"] == "SECRET"
        assert creds["aws_session_token"] == "TOKEN"

    @patch("connectors.infra.cross_account_connector.boto3")
    def test_passes_external_id(self, mock_boto3):
        """External ID is always passed to sts:AssumeRole."""
        sts_mock = MagicMock()
        sts_mock.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "AKID",
                "SecretAccessKey": "SECRET",
                "SessionToken": "TOKEN",
                "Expiration": "2025-01-01T00:00:00Z",
            }
        }
        mock_boto3.client.return_value = sts_mock

        assume_role(
            role_arn=TRUST_ROLE_ARN,
            external_id=EXTERNAL_ID,
        )

        call_kwargs = sts_mock.assume_role.call_args[1]
        assert call_kwargs["ExternalId"] == EXTERNAL_ID
        assert call_kwargs["RoleArn"] == TRUST_ROLE_ARN


# =========================================================================
# Event pattern helper
# =========================================================================


class TestBuildS3EventPattern:
    """Test the S3 event pattern builder."""

    def test_pattern_without_prefix(self):
        """Pattern matches bucket without prefix filter."""
        pattern_str = CrossAccountConnectorProvisioner._build_s3_event_pattern(BUCKET_NAME)
        pattern = json.loads(pattern_str)

        assert pattern["source"] == ["aws.s3"]
        assert "Object Created" in pattern["detail-type"]
        assert "Object Deleted" in pattern["detail-type"]
        # Same list as every other connector path (S3_CONNECTOR_DETAIL_TYPES), so a
        # cross-account connector also sees restores, tier changes, tags and
        # annotations.
        from shared_utilities.event_constants import S3_CONNECTOR_DETAIL_TYPES

        assert pattern["detail-type"] == list(S3_CONNECTOR_DETAIL_TYPES)
        assert pattern["detail"]["bucket"]["name"] == [BUCKET_NAME]
        assert "object" not in pattern["detail"]

    def test_pattern_with_prefix(self):
        """Pattern includes prefix filter when specified."""
        pattern_str = CrossAccountConnectorProvisioner._build_s3_event_pattern(
            BUCKET_NAME, prefix="data/"
        )
        pattern = json.loads(pattern_str)

        assert pattern["detail"]["object"]["key"] == [{"prefix": "data/"}]
