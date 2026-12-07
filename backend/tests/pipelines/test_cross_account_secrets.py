"""Tests for cross-account secret replication."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from infra.cross_account_secrets import (
    delete_replicated_secret,
    replicate_secret,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TARGET_ACCOUNT = "222222222222"
TARGET_REGION = "eu-west-1"
SOURCE_REGION = "us-east-1"
TRUST_ROLE_ARN = f"arn:aws:iam::{TARGET_ACCOUNT}:role/ml-dev-MediaLakeTrustRole"
EXTERNAL_ID = "ml-ext-tenant123-abc123"
SECRET_NAME = "my-integration-api-key"
REPLICATED_NAME = f"ml-dev-replicated-{SECRET_NAME}"
SECRET_VALUE = '{"api_key": "sk-test-12345"}'
SECRET_ARN = (
    f"arn:aws:secretsmanager:{TARGET_REGION}:{TARGET_ACCOUNT}:secret:{REPLICATED_NAME}-AbCdEf"
)

MOCK_CREDENTIALS = {
    "aws_access_key_id": "AKIAIOSFODNN7EXAMPLE",
    "aws_secret_access_key": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "aws_session_token": "FwoGZXIvYXdzEBYaDH...",
}


@pytest.fixture(autouse=True)
def _naming_env(monkeypatch):
    """Provide the REQUIRED naming env vars (no fallback exists in the module).

    ``_replicated_secret_name`` reads RESOURCE_PREFIX / ENVIRONMENT strictly —
    a missing value raises instead of silently building "<prefix>-<env>-..." names.
    Tests pin the values matching REPLICATED_NAME above.
    """
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")


# ---------------------------------------------------------------------------
# Tests: replicate_secret
# ---------------------------------------------------------------------------


class TestReplicateSecret:
    """Test secret replication from primary to satellite account."""

    @patch("infra.cross_account_secrets._assume_role", return_value=MOCK_CREDENTIALS)
    @patch("infra.cross_account_secrets._boto_client")
    def test_creates_new_secret_in_satellite(self, mock_boto_client, mock_assume):
        """When the secret does not exist in satellite, it is created."""
        primary_sm = MagicMock()
        primary_sm.get_secret_value.return_value = {"SecretString": SECRET_VALUE}

        satellite_sm = MagicMock()
        # Simulate ResourceNotFoundException on put_secret_value
        not_found = type("ResourceNotFoundException", (Exception,), {})
        satellite_sm.exceptions.ResourceNotFoundException = not_found
        satellite_sm.put_secret_value.side_effect = not_found()
        satellite_sm.create_secret.return_value = {"ARN": SECRET_ARN}

        # First call returns primary SM, second returns satellite SM
        mock_boto_client.side_effect = [primary_sm, satellite_sm]

        result = replicate_secret(
            secret_name=SECRET_NAME,
            source_region=SOURCE_REGION,
            target_account_id=TARGET_ACCOUNT,
            target_region=TARGET_REGION,
            trust_role_arn=TRUST_ROLE_ARN,
            external_id=EXTERNAL_ID,
        )

        assert result["secret_arn"] == SECRET_ARN
        assert result["replicated_name"] == REPLICATED_NAME
        primary_sm.get_secret_value.assert_called_once_with(SecretId=SECRET_NAME)
        satellite_sm.create_secret.assert_called_once()
        create_kwargs = satellite_sm.create_secret.call_args
        assert create_kwargs.kwargs["Name"] == REPLICATED_NAME
        assert create_kwargs.kwargs["SecretString"] == SECRET_VALUE

    @patch("infra.cross_account_secrets._assume_role", return_value=MOCK_CREDENTIALS)
    @patch("infra.cross_account_secrets._boto_client")
    def test_updates_existing_secret_in_satellite(self, mock_boto_client, mock_assume):
        """When the secret already exists (rotation), it is updated in place."""
        primary_sm = MagicMock()
        primary_sm.get_secret_value.return_value = {"SecretString": SECRET_VALUE}

        satellite_sm = MagicMock()
        not_found = type("ResourceNotFoundException", (Exception,), {})
        satellite_sm.exceptions.ResourceNotFoundException = not_found
        # put_secret_value succeeds — secret already exists
        satellite_sm.put_secret_value.return_value = {}
        satellite_sm.describe_secret.return_value = {"ARN": SECRET_ARN}

        mock_boto_client.side_effect = [primary_sm, satellite_sm]

        result = replicate_secret(
            secret_name=SECRET_NAME,
            source_region=SOURCE_REGION,
            target_account_id=TARGET_ACCOUNT,
            target_region=TARGET_REGION,
            trust_role_arn=TRUST_ROLE_ARN,
            external_id=EXTERNAL_ID,
        )

        assert result["secret_arn"] == SECRET_ARN
        satellite_sm.put_secret_value.assert_called_once_with(
            SecretId=REPLICATED_NAME,
            SecretString=SECRET_VALUE,
        )
        satellite_sm.create_secret.assert_not_called()

    @patch("infra.cross_account_secrets._assume_role", return_value=MOCK_CREDENTIALS)
    @patch("infra.cross_account_secrets._boto_client")
    def test_assumes_trust_role_with_external_id(self, mock_boto_client, mock_assume):
        """AssumeRole is called with the correct trust role and external ID."""
        primary_sm = MagicMock()
        primary_sm.get_secret_value.return_value = {"SecretString": SECRET_VALUE}

        satellite_sm = MagicMock()
        not_found = type("ResourceNotFoundException", (Exception,), {})
        satellite_sm.exceptions.ResourceNotFoundException = not_found
        satellite_sm.put_secret_value.return_value = {}
        satellite_sm.describe_secret.return_value = {"ARN": SECRET_ARN}

        mock_boto_client.side_effect = [primary_sm, satellite_sm]

        replicate_secret(
            secret_name=SECRET_NAME,
            source_region=SOURCE_REGION,
            target_account_id=TARGET_ACCOUNT,
            target_region=TARGET_REGION,
            trust_role_arn=TRUST_ROLE_ARN,
            external_id=EXTERNAL_ID,
        )

        mock_assume.assert_called_once_with(
            role_arn=TRUST_ROLE_ARN,
            external_id=EXTERNAL_ID,
            session_name="ml-secret-replication",
            region=TARGET_REGION,
        )

    @patch("infra.cross_account_secrets._assume_role", return_value=MOCK_CREDENTIALS)
    @patch("infra.cross_account_secrets._boto_client")
    def test_missing_naming_env_fails_before_any_aws_activity(
        self, mock_boto_client, mock_assume, monkeypatch
    ):
        """Missing RESOURCE_PREFIX/ENVIRONMENT raises BEFORE secret reads or AssumeRole."""
        monkeypatch.delenv("RESOURCE_PREFIX", raising=False)

        with pytest.raises(ValueError, match="RESOURCE_PREFIX"):
            replicate_secret(
                secret_name=SECRET_NAME,
                source_region=SOURCE_REGION,
                target_account_id=TARGET_ACCOUNT,
                target_region=TARGET_REGION,
                trust_role_arn=TRUST_ROLE_ARN,
                external_id=EXTERNAL_ID,
            )

        mock_boto_client.assert_not_called()
        mock_assume.assert_not_called()


# ---------------------------------------------------------------------------
# Tests: delete_replicated_secret
# ---------------------------------------------------------------------------


class TestDeleteReplicatedSecret:
    """Test replicated secret deletion from satellite account."""

    @patch("infra.cross_account_secrets._assume_role", return_value=MOCK_CREDENTIALS)
    @patch("infra.cross_account_secrets._boto_client")
    def test_deletes_secret_with_force(self, mock_boto_client, mock_assume):
        """Secret is deleted with ForceDeleteWithoutRecovery=True."""
        satellite_sm = MagicMock()
        mock_boto_client.return_value = satellite_sm

        result = delete_replicated_secret(
            secret_name=SECRET_NAME,
            target_account_id=TARGET_ACCOUNT,
            target_region=TARGET_REGION,
            trust_role_arn=TRUST_ROLE_ARN,
            external_id=EXTERNAL_ID,
        )

        assert result["deleted"] is True
        assert result["replicated_name"] == REPLICATED_NAME
        satellite_sm.delete_secret.assert_called_once_with(
            SecretId=REPLICATED_NAME,
            ForceDeleteWithoutRecovery=True,
        )

    @patch("infra.cross_account_secrets._assume_role", return_value=MOCK_CREDENTIALS)
    @patch("infra.cross_account_secrets._boto_client")
    def test_idempotent_when_secret_already_deleted(self, mock_boto_client, mock_assume):
        """Handles ResourceNotFoundException gracefully (idempotent)."""
        satellite_sm = MagicMock()
        not_found_exc = Exception("Secret not found")
        not_found_exc.response = {"Error": {"Code": "ResourceNotFoundException"}}
        satellite_sm.delete_secret.side_effect = not_found_exc
        mock_boto_client.return_value = satellite_sm

        result = delete_replicated_secret(
            secret_name=SECRET_NAME,
            target_account_id=TARGET_ACCOUNT,
            target_region=TARGET_REGION,
            trust_role_arn=TRUST_ROLE_ARN,
            external_id=EXTERNAL_ID,
        )

        assert result["deleted"] is False

    @patch("infra.cross_account_secrets._assume_role", return_value=MOCK_CREDENTIALS)
    @patch("infra.cross_account_secrets._boto_client")
    def test_raises_on_unexpected_error(self, mock_boto_client, mock_assume):
        """Unexpected errors are re-raised."""
        satellite_sm = MagicMock()
        unexpected_exc = Exception("Access denied")
        unexpected_exc.response = {"Error": {"Code": "AccessDeniedException"}}
        satellite_sm.delete_secret.side_effect = unexpected_exc
        mock_boto_client.return_value = satellite_sm

        with pytest.raises(Exception, match="Access denied"):
            delete_replicated_secret(
                secret_name=SECRET_NAME,
                target_account_id=TARGET_ACCOUNT,
                target_region=TARGET_REGION,
                trust_role_arn=TRUST_ROLE_ARN,
                external_id=EXTERNAL_ID,
            )

    @patch("infra.cross_account_secrets._assume_role", return_value=MOCK_CREDENTIALS)
    @patch("infra.cross_account_secrets._boto_client")
    def test_assumes_trust_role_with_external_id(self, mock_boto_client, mock_assume):
        """AssumeRole is called with correct parameters for deletion."""
        satellite_sm = MagicMock()
        mock_boto_client.return_value = satellite_sm

        delete_replicated_secret(
            secret_name=SECRET_NAME,
            target_account_id=TARGET_ACCOUNT,
            target_region=TARGET_REGION,
            trust_role_arn=TRUST_ROLE_ARN,
            external_id=EXTERNAL_ID,
        )

        mock_assume.assert_called_once_with(
            role_arn=TRUST_ROLE_ARN,
            external_id=EXTERNAL_ID,
            session_name="ml-secret-cleanup",
            region=TARGET_REGION,
        )
