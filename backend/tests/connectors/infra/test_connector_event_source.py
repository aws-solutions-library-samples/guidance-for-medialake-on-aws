"""Tests for connector_event_source — ingest ESM toggle primitive.

Covers:
  - UPDATED when an enabled ESM is disabled
  - NO_OP when already in the desired state
  - NOT_FOUND when no event_source_mapping_uuid on the item
  - PENDING when ESM is mid-transition
  - Mode A (same account / same region) → main-account client, no STS call
  - Mode C (cross-account) → assume_role is called; a cross-account client is built
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest

from connectors.infra.connector_event_source import (
    ConnectorToggleStatus,
    lambda_client_for,
    set_connector_event_source_enabled,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

ESM_UUID = "aaaabbbb-cccc-dddd-eeee-ffffffffffff"

MAIN_ACCOUNT = "111111111111"
MAIN_REGION = "us-east-1"
SAT_ACCOUNT = "222222222222"
SAT_REGION = "eu-west-1"

CONNECTOR_BASE = {
    "connector_id": "conn-0001",
    "tenant_id": "tenant-abc",
    "event_source_mapping_uuid": ESM_UUID,
}


def _make_client(state: str) -> MagicMock:
    """Return a mock Lambda client whose get_event_source_mapping returns ``state``."""
    client = MagicMock()
    client.get_event_source_mapping.return_value = {"State": state}
    return client


def _static_resolver(client: MagicMock):
    """Return a lambda_client_resolver that always yields ``client``."""
    return lambda _item: client


# ---------------------------------------------------------------------------
# Core toggle logic tests (client injected, no AWS calls)
# ---------------------------------------------------------------------------


class TestToggleLogic:
    def test_disables_enabled_esm(self):
        """Disabling an Enabled ESM returns UPDATED and calls update_event_source_mapping."""
        client = _make_client("Enabled")
        result = set_connector_event_source_enabled(
            CONNECTOR_BASE,
            enabled=False,
            lambda_client_resolver=_static_resolver(client),
        )

        assert result.status == ConnectorToggleStatus.UPDATED
        assert result.uuid == ESM_UUID
        client.update_event_source_mapping.assert_called_once_with(UUID=ESM_UUID, Enabled=False)

    def test_enables_disabled_esm(self):
        """Enabling a Disabled ESM returns UPDATED."""
        client = _make_client("Disabled")
        result = set_connector_event_source_enabled(
            CONNECTOR_BASE,
            enabled=True,
            lambda_client_resolver=_static_resolver(client),
        )

        assert result.status == ConnectorToggleStatus.UPDATED
        assert result.uuid == ESM_UUID
        client.update_event_source_mapping.assert_called_once_with(UUID=ESM_UUID, Enabled=True)

    def test_no_op_already_disabled(self):
        """Returns NO_OP when ESM is already Disabled and enabled=False."""
        client = _make_client("Disabled")
        result = set_connector_event_source_enabled(
            CONNECTOR_BASE,
            enabled=False,
            lambda_client_resolver=_static_resolver(client),
        )

        assert result.status == ConnectorToggleStatus.NO_OP
        assert result.uuid == ESM_UUID
        client.update_event_source_mapping.assert_not_called()

    def test_no_op_already_enabled(self):
        """Returns NO_OP when ESM is already Enabled and enabled=True."""
        client = _make_client("Enabled")
        result = set_connector_event_source_enabled(
            CONNECTOR_BASE,
            enabled=True,
            lambda_client_resolver=_static_resolver(client),
        )

        assert result.status == ConnectorToggleStatus.NO_OP
        client.update_event_source_mapping.assert_not_called()

    def test_not_found_when_no_uuid(self):
        """Returns NOT_FOUND when connector item has no event_source_mapping_uuid."""
        item = {k: v for k, v in CONNECTOR_BASE.items() if k != "event_source_mapping_uuid"}
        fake_resolver = MagicMock()

        result = set_connector_event_source_enabled(
            item,
            enabled=False,
            lambda_client_resolver=fake_resolver,
        )

        assert result.status == ConnectorToggleStatus.NOT_FOUND
        assert result.uuid is None
        # Resolver should never be called if there's no UUID
        fake_resolver.assert_not_called()

    @pytest.mark.parametrize("state", ["Enabling", "Disabling", "Creating", "Updating"])
    def test_pending_on_transitional_states(self, state: str):
        """Returns PENDING for any mid-transition ESM state."""
        client = _make_client(state)
        result = set_connector_event_source_enabled(
            CONNECTOR_BASE,
            enabled=False,
            lambda_client_resolver=_static_resolver(client),
        )

        assert result.status == ConnectorToggleStatus.PENDING
        assert result.uuid == ESM_UUID
        client.update_event_source_mapping.assert_not_called()


# ---------------------------------------------------------------------------
# Mode-resolution tests (lambda_client_for)
# ---------------------------------------------------------------------------


class TestModeResolution:
    """Verify that lambda_client_for builds the right client for each mode."""

    @patch.dict(os.environ, {"AWS_ACCOUNT_ID": MAIN_ACCOUNT, "AWS_REGION": MAIN_REGION})
    @patch("connectors.infra.connector_event_source.boto3")
    def test_mode_a_same_account_same_region(self, mock_boto3):
        """Mode A: no deployment_account_id → boto3.client('lambda') with main region, no STS."""
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client

        item = {
            **CONNECTOR_BASE,
            # no deployment_account_id, no deployment_region
        }

        client = lambda_client_for(item)

        mock_boto3.client.assert_called_once_with("lambda", region_name=MAIN_REGION)
        assert client is mock_client

    @patch.dict(
        os.environ,
        {"AWS_ACCOUNT_ID": MAIN_ACCOUNT, "AWS_REGION": MAIN_REGION},
    )
    @patch("connectors.infra.connector_event_source.boto3")
    def test_mode_b_same_account_different_region(self, mock_boto3):
        """Mode B: same account but different region → client in deployment_region."""
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client

        item = {
            **CONNECTOR_BASE,
            "deployment_region": SAT_REGION,
            # no deployment_account_id (or same account)
        }

        client = lambda_client_for(item)

        mock_boto3.client.assert_called_once_with("lambda", region_name=SAT_REGION)
        assert client is mock_client

    @patch.dict(
        os.environ,
        {
            "AWS_ACCOUNT_ID": MAIN_ACCOUNT,
            "AWS_REGION": MAIN_REGION,
        },
    )
    @patch("connectors.infra.connector_event_source.satellite_directory")
    @patch("connectors.infra.connector_event_source.assume_role")
    @patch("connectors.infra.connector_event_source.boto3")
    def test_mode_c_cross_account_assumes_satellite_role(
        self, mock_boto3, mock_assume_role, mock_directory
    ):
        """Mode C: different deployment_account_id → assume_role called, cross-account client built.

        The satellite comes from the config API (camelCase), never the config table.
        """
        mock_directory.satellite_for_account.return_value = {
            "provisioningRoleArn": f"arn:aws:iam::{SAT_ACCOUNT}:role/ml-dev-TrustRole",
            "externalId": "ext-abc",
            "accountId": SAT_ACCOUNT,
            "status": "active",
        }

        # assume_role returns fake credentials
        fake_creds = {
            "aws_access_key_id": "AKID",
            "aws_secret_access_key": "SECRET",
            "aws_session_token": "TOKEN",
        }
        mock_assume_role.return_value = fake_creds

        mock_lambda_client = MagicMock()
        mock_boto3.client.return_value = mock_lambda_client

        item = {
            **CONNECTOR_BASE,
            "deployment_account_id": SAT_ACCOUNT,
            "deployment_region": SAT_REGION,
        }

        client = lambda_client_for(item)

        mock_directory.satellite_for_account.assert_called_once_with(
            CONNECTOR_BASE["tenant_id"], SAT_ACCOUNT
        )
        mock_boto3.resource.assert_not_called()
        # Verify assume_role was called with correct args
        mock_assume_role.assert_called_once_with(
            role_arn=f"arn:aws:iam::{SAT_ACCOUNT}:role/ml-dev-TrustRole",
            external_id="ext-abc",
            session_name="ml-connector-esm-toggle",
            region=SAT_REGION,
        )

        # Verify Lambda client built with cross-account creds
        mock_boto3.client.assert_called_once_with(
            "lambda",
            region_name=SAT_REGION,
            **fake_creds,
        )
        assert client is mock_lambda_client
