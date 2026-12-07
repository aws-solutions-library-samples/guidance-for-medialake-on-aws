"""Tests for browser-upload CORS on connector buckets (additive + scoped removal).

A connector-targeted browser upload failed silently because
the customer bucket has no CORS configuration — the browser blocks the
cross-origin presigned PUT and nothing server-side ever sees the request. The
provisioner now adds ONE identified rule for upload-enabled connectors and
removes only that rule, preserving whatever the customer already had.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from connectors.api.provisioner import UPLOAD_CORS_RULE_ID_PREFIX, ConnectorProvisioner

CONNECTOR_ID = "abc12345-0000"
BUCKET = "customer-bucket"
RULE_ID = f"{UPLOAD_CORS_RULE_ID_PREFIX}{CONNECTOR_ID}"

CUSTOMER_RULE = {
    "ID": "customer-existing-rule",
    "AllowedMethods": ["GET"],
    "AllowedOrigins": ["https://customer.example"],
}


def _no_cors_error() -> ClientError:
    return ClientError(
        {"Error": {"Code": "NoSuchCORSConfiguration", "Message": "not found"}},
        "GetBucketCors",
    )


@pytest.fixture
def s3():
    return MagicMock()


@pytest.fixture
def provisioner(s3, monkeypatch):
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.delenv("UPLOAD_CORS_ALLOWED_ORIGINS", raising=False)
    with patch("provisioner.time.sleep"):
        yield ConnectorProvisioner(region="us-east-1", account_id="123456789012", s3_client=s3)


def _put_rules(s3) -> list[dict]:
    return s3.put_bucket_cors.call_args.kwargs["CORSConfiguration"]["CORSRules"]


class TestProvisionUploadCors:
    def test_adds_rule_when_bucket_has_no_cors(self, provisioner, s3):
        s3.get_bucket_cors.side_effect = _no_cors_error()
        rule_id = provisioner.provision_upload_cors(CONNECTOR_ID, BUCKET)
        assert rule_id == RULE_ID
        rules = _put_rules(s3)
        assert [r["ID"] for r in rules] == [RULE_ID]
        # ETag must be exposed or browser multipart cannot read part ETags.
        assert "ETag" in rules[0]["ExposeHeaders"]
        assert set(rules[0]["AllowedMethods"]) >= {"PUT", "POST"}

    def test_preserves_existing_customer_rules(self, provisioner, s3):
        s3.get_bucket_cors.return_value = {"CORSRules": [CUSTOMER_RULE]}
        provisioner.provision_upload_cors(CONNECTOR_ID, BUCKET)
        rules = _put_rules(s3)
        assert CUSTOMER_RULE in rules, "customer rule must be preserved verbatim"
        assert [r["ID"] for r in rules] == ["customer-existing-rule", RULE_ID]

    def test_reprovision_is_idempotent(self, provisioner, s3):
        stale = {"ID": RULE_ID, "AllowedMethods": ["GET"], "AllowedOrigins": ["*"]}
        s3.get_bucket_cors.return_value = {"CORSRules": [CUSTOMER_RULE, stale]}
        provisioner.provision_upload_cors(CONNECTOR_ID, BUCKET)
        rules = _put_rules(s3)
        assert [r["ID"] for r in rules].count(RULE_ID) == 1, "must replace, not duplicate"
        assert CUSTOMER_RULE in rules

    def test_origins_are_configurable(self, provisioner, s3, monkeypatch):
        monkeypatch.setenv("UPLOAD_CORS_ALLOWED_ORIGINS", "https://app.example, https://b.example")
        s3.get_bucket_cors.side_effect = _no_cors_error()
        provisioner.provision_upload_cors(CONNECTOR_ID, BUCKET)
        assert _put_rules(s3)[0]["AllowedOrigins"] == ["https://app.example", "https://b.example"]

    def test_failure_is_swallowed_not_raised(self, provisioner, s3):
        s3.get_bucket_cors.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "denied"}}, "GetBucketCors"
        )
        assert provisioner.provision_upload_cors(CONNECTOR_ID, BUCKET) == ""
        s3.put_bucket_cors.assert_not_called()


class TestRemoveUploadCors:
    def test_removes_only_our_rule_and_keeps_customer_rules(self, provisioner, s3):
        ours = {"ID": RULE_ID, "AllowedMethods": ["PUT"], "AllowedOrigins": ["*"]}
        s3.get_bucket_cors.return_value = {"CORSRules": [CUSTOMER_RULE, ours]}
        provisioner.remove_upload_cors(CONNECTOR_ID, BUCKET)
        rules = _put_rules(s3)
        assert rules == [CUSTOMER_RULE]
        s3.delete_bucket_cors.assert_not_called()

    def test_deletes_configuration_when_ours_was_the_only_rule(self, provisioner, s3):
        ours = {"ID": RULE_ID, "AllowedMethods": ["PUT"], "AllowedOrigins": ["*"]}
        s3.get_bucket_cors.return_value = {"CORSRules": [ours]}
        provisioner.remove_upload_cors(CONNECTOR_ID, BUCKET)
        # Restores the bucket's original "no CORS configuration" state rather
        # than leaving an empty configuration behind.
        s3.delete_bucket_cors.assert_called_once_with(Bucket=BUCKET)
        s3.put_bucket_cors.assert_not_called()

    def test_leaves_bucket_untouched_when_our_rule_is_absent(self, provisioner, s3):
        s3.get_bucket_cors.return_value = {"CORSRules": [CUSTOMER_RULE]}
        provisioner.remove_upload_cors(CONNECTOR_ID, BUCKET)
        s3.put_bucket_cors.assert_not_called()
        s3.delete_bucket_cors.assert_not_called()

    def test_no_configuration_is_a_noop(self, provisioner, s3):
        s3.get_bucket_cors.side_effect = _no_cors_error()
        provisioner.remove_upload_cors(CONNECTOR_ID, BUCKET)
        s3.put_bucket_cors.assert_not_called()
        s3.delete_bucket_cors.assert_not_called()

    def test_another_connectors_rule_is_not_removed(self, provisioner, s3):
        other = {"ID": f"{UPLOAD_CORS_RULE_ID_PREFIX}other-connector", "AllowedMethods": ["PUT"]}
        ours = {"ID": RULE_ID, "AllowedMethods": ["PUT"]}
        s3.get_bucket_cors.return_value = {"CORSRules": [other, ours]}
        provisioner.remove_upload_cors(CONNECTOR_ID, BUCKET)
        assert _put_rules(s3) == [other], "a sibling connector's rule must survive"

    def test_removal_failure_is_swallowed(self, provisioner, s3):
        s3.get_bucket_cors.return_value = {"CORSRules": [{"ID": RULE_ID}]}
        s3.delete_bucket_cors.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "denied"}}, "DeleteBucketCors"
        )
        provisioner.remove_upload_cors(CONNECTOR_ID, BUCKET)  # must not raise
