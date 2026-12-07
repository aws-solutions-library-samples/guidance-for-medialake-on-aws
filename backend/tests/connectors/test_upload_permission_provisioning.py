"""Tests for the upload-permission half of per-connector role provisioning.

A connector that opted into uploads (uploadPermission=read_write) gets object
write + tagging + multipart on its bucket, scoped to its prefix jail; a
read_only connector's role carries NO write statement.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from connectors.api.provisioner import ConnectorProvisioner


@pytest.fixture
def mock_iam():
    iam = MagicMock()
    iam.create_role.return_value = {
        "Role": {"Arn": "arn:aws:iam::123456789012:role/ml-dev-connector-abc12345-role"}
    }
    iam.get_role.return_value = {
        "Role": {"Arn": "arn:aws:iam::123456789012:role/ml-dev-connector-abc12345-role"}
    }
    iam.exceptions.EntityAlreadyExistsException = type(
        "EntityAlreadyExistsException", (Exception,), {}
    )
    return iam


@pytest.fixture
def provisioner(mock_iam, monkeypatch):
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    with patch("provisioner.time.sleep"):
        yield ConnectorProvisioner(
            region="us-east-1",
            account_id="123456789012",
            iam_client=mock_iam,
        )


def _role_statements(mock_iam) -> list[dict]:
    policy_doc = mock_iam.put_role_policy.call_args.kwargs["PolicyDocument"]
    return json.loads(policy_doc)["Statement"]


def _create_role(provisioner, **kwargs):
    defaults = {
        "connector_id": "abc12345-0000",
        "tenant_id": "t-1",
        "bucket_name": "customer-bucket",
        "queue_arn": "arn:aws:sqs:us-east-1:123:q",
        "dlq_t1_arn": "arn:aws:sqs:us-east-1:123:dlq",
        "event_bus_name": "bus",
    }
    defaults.update(kwargs)
    return provisioner._create_connector_role(**defaults)


class TestUploadPermissionProvisioning:
    def test_read_only_role_has_no_write_statement(self, provisioner, mock_iam):
        _create_role(provisioner)  # default read_only
        sids = {s["Sid"] for s in _role_statements(mock_iam)}
        assert "S3UploadWrite" not in sids
        assert "S3UploadBucketMultipart" not in sids
        # And no write action anywhere.
        actions = {a for s in _role_statements(mock_iam) for a in s["Action"]}
        assert "s3:PutObject" not in actions

    def test_read_write_role_gains_scoped_write(self, provisioner, mock_iam):
        _create_role(provisioner, upload_permission="read_write", prefix="media/incoming/")
        statements = {s["Sid"]: s for s in _role_statements(mock_iam)}
        write = statements["S3UploadWrite"]
        assert set(write["Action"]) == {
            "s3:PutObject",
            "s3:PutObjectTagging",
            "s3:PutObjectVersionTagging",
            "s3:AbortMultipartUpload",
            "s3:ListMultipartUploadParts",
        }
        # Scoped to the prefix jail, not the whole bucket.
        assert write["Resource"] == ["arn:aws:s3:::customer-bucket/media/incoming/*"]
        multipart = statements["S3UploadBucketMultipart"]
        assert multipart["Action"] == ["s3:ListBucketMultipartUploads"]
        assert multipart["Resource"] == ["arn:aws:s3:::customer-bucket"]

    def test_read_write_without_prefix_covers_the_bucket(self, provisioner, mock_iam):
        _create_role(provisioner, upload_permission="read_write", prefix=None)
        statements = {s["Sid"]: s for s in _role_statements(mock_iam)}
        assert statements["S3UploadWrite"]["Resource"] == ["arn:aws:s3:::customer-bucket/*"]

    def test_read_statements_unchanged_by_upload_permission(self, provisioner, mock_iam):
        _create_role(provisioner, upload_permission="read_write", prefix="p/")
        sids = {s["Sid"] for s in _role_statements(mock_iam)}
        # The read-side invariants stay exactly as before.
        assert {"S3ReadAccess", "S3BucketRead", "SQSAccess", "EventBridgePublish"} <= sids
