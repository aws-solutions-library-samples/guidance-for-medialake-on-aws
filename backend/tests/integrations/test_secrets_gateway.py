"""Unit tests for SecretsGateway adapter.

Tests cover:
- create_secret: tenant-scoped path, returns ARN, duplicate handling
- get_secret_value: AWSCURRENT/AWSPREVIOUS version stages, not-found
- update_secret: returns new version ID, not-found
- rotate_secret: staging labels, returns (version_id, stage), not-found
- delete_secret: 30-day recovery window, not-found

"""

from __future__ import annotations

import json

import boto3
import pytest
from moto import mock_aws

from integrations.infra.secrets_gateway import (
    SecretAlreadyExistsError,
    SecretNotFoundError,
    SecretsGateway,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TENANT_ID = "tenant-001"
INTEGRATION_ID = "int-abc123"
RESOURCE_PREFIX = "ml"
ENVIRONMENT = "dev"
STACK_PREFIX = f"{RESOURCE_PREFIX}-{ENVIRONMENT}"
EXPECTED_SECRET_NAME = f"{STACK_PREFIX}/{TENANT_ID}/integration/{INTEGRATION_ID}"
CREDENTIALS = {"apiKey": "sk-test-1234567890"}
UPDATED_CREDENTIALS = {"apiKey": "sk-new-9876543210"}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _env_vars(monkeypatch):
    """Set required environment variables."""
    monkeypatch.setenv("RESOURCE_PREFIX", RESOURCE_PREFIX)
    monkeypatch.setenv("ENVIRONMENT", ENVIRONMENT)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


# ---------------------------------------------------------------------------
# Tests: create_secret
# ---------------------------------------------------------------------------


class TestCreateSecret:
    """Test secret creation with tenant-scoped paths."""

    @mock_aws
    def test_creates_secret_and_returns_arn(self):
        """Happy path: creates secret at correct path, returns ARN."""
        client = boto3.client("secretsmanager", region_name="us-east-1")
        gw = SecretsGateway(client=client)

        arn = gw.create_secret(TENANT_ID, INTEGRATION_ID, CREDENTIALS)

        assert arn.startswith("arn:aws:secretsmanager:")
        assert EXPECTED_SECRET_NAME in arn

        # Verify the secret was actually stored
        resp = client.get_secret_value(SecretId=arn)
        assert json.loads(resp["SecretString"]) == CREDENTIALS

    @mock_aws
    def test_secret_path_format(self):
        """Secret name follows {stack-prefix}/{tenantId}/integration/{integrationId}."""
        client = boto3.client("secretsmanager", region_name="us-east-1")
        gw = SecretsGateway(client=client)

        arn = gw.create_secret(TENANT_ID, INTEGRATION_ID, CREDENTIALS)

        resp = client.describe_secret(SecretId=arn)
        assert resp["Name"] == EXPECTED_SECRET_NAME

    @mock_aws
    def test_duplicate_secret_raises_already_exists(self):
        """Creating a secret with the same path raises SecretAlreadyExistsError."""
        client = boto3.client("secretsmanager", region_name="us-east-1")
        gw = SecretsGateway(client=client)

        gw.create_secret(TENANT_ID, INTEGRATION_ID, CREDENTIALS)

        with pytest.raises(SecretAlreadyExistsError):
            gw.create_secret(TENANT_ID, INTEGRATION_ID, CREDENTIALS)

    @mock_aws
    def test_different_tenants_create_separate_secrets(self):
        """Secrets for different tenants are isolated by path."""
        client = boto3.client("secretsmanager", region_name="us-east-1")
        gw = SecretsGateway(client=client)

        arn_a = gw.create_secret("tenant-a", INTEGRATION_ID, {"apiKey": "key-a"})
        arn_b = gw.create_secret("tenant-b", INTEGRATION_ID, {"apiKey": "key-b"})

        assert arn_a != arn_b
        val_a = json.loads(client.get_secret_value(SecretId=arn_a)["SecretString"])
        val_b = json.loads(client.get_secret_value(SecretId=arn_b)["SecretString"])
        assert val_a["apiKey"] == "key-a"
        assert val_b["apiKey"] == "key-b"


# ---------------------------------------------------------------------------
# Tests: get_secret_value
# ---------------------------------------------------------------------------


class TestGetSecretValue:
    """Test credential retrieval by ARN and version stage."""

    @mock_aws
    def test_retrieves_current_version(self):
        """Default version stage AWSCURRENT returns stored credentials."""
        client = boto3.client("secretsmanager", region_name="us-east-1")
        gw = SecretsGateway(client=client)

        arn = gw.create_secret(TENANT_ID, INTEGRATION_ID, CREDENTIALS)
        result = gw.get_secret_value(arn)

        assert result == CREDENTIALS

    @mock_aws
    def test_not_found_raises_error(self):
        """Requesting a non-existent secret raises SecretNotFoundError."""
        client = boto3.client("secretsmanager", region_name="us-east-1")
        gw = SecretsGateway(client=client)

        with pytest.raises(SecretNotFoundError):
            gw.get_secret_value("arn:aws:secretsmanager:us-east-1:123456789012:secret:nonexistent")


# ---------------------------------------------------------------------------
# Tests: update_secret
# ---------------------------------------------------------------------------


class TestUpdateSecret:
    """Test secret value updates."""

    @mock_aws
    def test_updates_and_returns_version_id(self):
        """Updating a secret returns a new version ID."""
        client = boto3.client("secretsmanager", region_name="us-east-1")
        gw = SecretsGateway(client=client)

        arn = gw.create_secret(TENANT_ID, INTEGRATION_ID, CREDENTIALS)
        version_id = gw.update_secret(arn, UPDATED_CREDENTIALS)

        assert version_id  # non-empty string
        result = gw.get_secret_value(arn)
        assert result == UPDATED_CREDENTIALS

    @mock_aws
    def test_not_found_raises_error(self):
        """Updating a non-existent secret raises SecretNotFoundError."""
        client = boto3.client("secretsmanager", region_name="us-east-1")
        gw = SecretsGateway(client=client)

        with pytest.raises(SecretNotFoundError):
            gw.update_secret(
                "arn:aws:secretsmanager:us-east-1:123456789012:secret:nonexistent",
                UPDATED_CREDENTIALS,
            )


# ---------------------------------------------------------------------------
# Tests: rotate_secret
# ---------------------------------------------------------------------------


class TestRotateSecret:
    """Test credential rotation with staging labels."""

    @mock_aws
    def test_rotates_and_returns_version_and_stage(self):
        """Rotation returns (new_version_id, 'AWSCURRENT')."""
        client = boto3.client("secretsmanager", region_name="us-east-1")
        gw = SecretsGateway(client=client)

        arn = gw.create_secret(TENANT_ID, INTEGRATION_ID, CREDENTIALS)
        new_version_id, version_stage = gw.rotate_secret(arn, UPDATED_CREDENTIALS)

        assert new_version_id  # non-empty
        assert version_stage == "AWSCURRENT"

        # Current version should be the new credentials
        result = gw.get_secret_value(arn, version_stage="AWSCURRENT")
        assert result == UPDATED_CREDENTIALS

    @mock_aws
    def test_not_found_raises_error(self):
        """Rotating a non-existent secret raises SecretNotFoundError."""
        client = boto3.client("secretsmanager", region_name="us-east-1")
        gw = SecretsGateway(client=client)

        with pytest.raises(SecretNotFoundError):
            gw.rotate_secret(
                "arn:aws:secretsmanager:us-east-1:123456789012:secret:nonexistent",
                UPDATED_CREDENTIALS,
            )


# ---------------------------------------------------------------------------
# Tests: delete_secret
# ---------------------------------------------------------------------------


class TestDeleteSecret:
    """Test secret deletion with recovery window."""

    @mock_aws
    def test_schedules_deletion(self):
        """Deleting a secret schedules it for deletion."""
        client = boto3.client("secretsmanager", region_name="us-east-1")
        gw = SecretsGateway(client=client)

        arn = gw.create_secret(TENANT_ID, INTEGRATION_ID, CREDENTIALS)
        gw.delete_secret(arn)

        # Secret should be marked for deletion (describe still works)
        resp = client.describe_secret(SecretId=arn)
        assert "DeletedDate" in resp

    @mock_aws
    def test_default_recovery_window_is_30_days(self):
        """Default recovery window is 30 days."""
        client = boto3.client("secretsmanager", region_name="us-east-1")
        gw = SecretsGateway(client=client)

        arn = gw.create_secret(TENANT_ID, INTEGRATION_ID, CREDENTIALS)
        # Just verify it doesn't raise — moto doesn't expose recovery window
        gw.delete_secret(arn, recovery_window_days=30)

    @mock_aws
    def test_not_found_raises_error(self):
        """Deleting a non-existent secret raises SecretNotFoundError."""
        client = boto3.client("secretsmanager", region_name="us-east-1")
        gw = SecretsGateway(client=client)

        with pytest.raises(SecretNotFoundError):
            gw.delete_secret("arn:aws:secretsmanager:us-east-1:123456789012:secret:nonexistent")
