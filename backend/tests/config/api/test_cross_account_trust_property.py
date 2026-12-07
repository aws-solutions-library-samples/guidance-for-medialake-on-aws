"""Property tests for cross-account trust validation.

**External ID Enforcement**
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _src not in sys.path:
    sys.path.insert(0, _src)
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

try:
    from hypothesis import given, settings
    from hypothesis import strategies as st

    HAS_HYPOTHESIS = True
except ImportError:
    HAS_HYPOTHESIS = False

pytestmark = pytest.mark.skipif(not HAS_HYPOTHESIS, reason="hypothesis not installed")


# Strategy for valid External IDs
external_id_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-"),
    min_size=4,
    max_size=20,
).map(lambda s: f"ml-ext-{s}")

# Strategy for valid role ARNs
role_arn_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"),
    min_size=12,
    max_size=12,
).map(lambda account: f"arn:aws:iam::{account}:role/ml-dev-MediaLakeTrustRole")


class TestExternalIdEnforcement:
    """External ID Enforcement


    For any cross-account satellite operation that involves sts:AssumeRole,
    the External ID parameter SHALL be included in the call and SHALL match
    the value stored in the corresponding CrossAccountRegistration.
    """

    @settings(max_examples=50, deadline=None)
    @given(external_id=external_id_strategy)
    def test_assume_role_always_includes_external_id(self, external_id):
        """AssumeRole calls must always include the External ID parameter."""
        from api.routes.validate_trust import _assume_role

        mock_sts = MagicMock()
        mock_sts.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "AKIA",
                "SecretAccessKey": "secret",
                "SessionToken": "token",
            }
        }

        with patch("api.routes.validate_trust.boto3") as mock_boto3:
            mock_boto3.client.return_value = mock_sts

            _assume_role(
                "arn:aws:iam::222222222222:role/ml-dev-MediaLakeTrustRole",
                external_id,
            )

        # Verify AssumeRole was called with ExternalId
        mock_sts.assume_role.assert_called_once()
        call_kwargs = mock_sts.assume_role.call_args
        assert call_kwargs[1]["ExternalId"] == external_id, (
            f"ExternalId must be {external_id}, got {call_kwargs[1].get('ExternalId')}"
        )

    @settings(max_examples=50, deadline=None)
    @given(external_id=external_id_strategy)
    def test_provision_credentials_include_external_id(self, external_id):
        """The provisioning workflow must pass External ID to AssumeRole."""
        from config.workers.satellite_manager.provision import _get_credentials

        mock_sts = MagicMock()
        mock_sts.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "AKIA",
                "SecretAccessKey": "secret",
                "SessionToken": "token",
            }
        }

        with patch("config.workers.satellite_manager.provision.boto3") as mock_boto3:
            mock_boto3.client.return_value = mock_sts

            _get_credentials(
                provisioning_role_arn="arn:aws:iam::222222222222:role/ml-dev-MediaLakeTrustRole",
                external_id=external_id,
                satellite_id="sat-test123",
            )

        mock_sts.assume_role.assert_called_once()
        call_kwargs = mock_sts.assume_role.call_args
        assert call_kwargs[1]["ExternalId"] == external_id

    @settings(max_examples=30, deadline=None)
    @given(external_id=external_id_strategy)
    def test_same_account_skips_assume_role(self, external_id):
        """Same-account satellites (no provisioning_role_arn) must not call AssumeRole."""
        from config.workers.satellite_manager.provision import _get_credentials

        result = _get_credentials(
            provisioning_role_arn=None,
            external_id=external_id,
            satellite_id="sat-test123",
        )

        assert result is None, "Same-account should return None credentials"
