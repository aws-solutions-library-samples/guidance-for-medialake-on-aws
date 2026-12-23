"""Unit and property-based tests for satellite data models.

Tests Pydantic validation for SatelliteRecord, CrossAccountRegistration,
RegionalCapability, and ProxyRegionConfig models.

**Registration Input Validation** — valid regions/accounts pass,
invalid ones fail.

"""

from __future__ import annotations

import re

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from config.domain.satellite_models import (
    AWS_ACCOUNT_ID_PATTERN,
    AWS_REGION_PATTERN,
    CrossAccountRegistration,
    SatelliteRecord,
    SatelliteStatus,
    SatelliteType,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Valid AWS region: 2 lowercase letters, dash, 1+ lowercase letters, dash, 1+ digits
valid_region_st = st.from_regex(r"\A[a-z]{2}-[a-z]{1,10}-[0-9]{1,2}\Z", fullmatch=True)

# Valid 12-digit account ID
# [0-9], not \d: Hypothesis draws Unicode digits for \d, which the model refuses.
valid_account_id_st = st.from_regex(r"\A[0-9]{12}\Z", fullmatch=True)

# Invalid region: strings that do NOT match the AWS region pattern
invalid_region_st = st.text(min_size=1, max_size=30).filter(
    lambda s: not re.match(AWS_REGION_PATTERN, s)
)

# Invalid account ID: strings that do NOT match the 12-digit pattern
invalid_account_id_st = st.text(min_size=1, max_size=30).filter(
    lambda s: not re.match(AWS_ACCOUNT_ID_PATTERN, s)
)


# ---------------------------------------------------------------------------
# Helper to build a minimal valid SatelliteRecord kwargs dict
# ---------------------------------------------------------------------------


def _base_satellite_kwargs(
    region: str = "us-east-1",
    account_id: str = "123456789012",
    sat_type: SatelliteType = SatelliteType.SAME_ACCOUNT,
    **overrides,
) -> dict:
    base = {
        "satellite_id": "sat-test-001",
        "tenant_id": "t-tenant-001",
        "region": region,
        "account_id": account_id,
        "type": sat_type,
    }
    base.update(overrides)
    return base


# ===================================================================
# Unit tests — SatelliteRecord
# ===================================================================


class TestSatelliteRecordValidation:
    """Unit tests for SatelliteRecord Pydantic validation."""

    def test_valid_same_account_satellite(self):
        rec = SatelliteRecord(**_base_satellite_kwargs())
        assert rec.region == "us-east-1"
        assert rec.account_id == "123456789012"
        assert rec.status == SatelliteStatus.PENDING

    def test_invalid_region_rejected(self):
        with pytest.raises(ValidationError):
            SatelliteRecord(**_base_satellite_kwargs(region="invalid-region"))

    def test_invalid_account_id_rejected(self):
        with pytest.raises(ValidationError):
            SatelliteRecord(**_base_satellite_kwargs(account_id="12345"))

    def test_cross_account_requires_provisioning_role(self):
        with pytest.raises(ValueError, match="provisioning_role_arn"):
            SatelliteRecord(
                **_base_satellite_kwargs(
                    sat_type=SatelliteType.CROSS_ACCOUNT_SAME_REGION,
                    execution_role_arn="arn:aws:iam::222222222222:role/exec",
                    external_id="ext-123",
                )
            )

    def test_cross_account_requires_execution_role(self):
        with pytest.raises(ValueError, match="execution_role_arn"):
            SatelliteRecord(
                **_base_satellite_kwargs(
                    sat_type=SatelliteType.CROSS_ACCOUNT_CROSS_REGION,
                    provisioning_role_arn="arn:aws:iam::222222222222:role/prov",
                    external_id="ext-123",
                )
            )

    def test_cross_account_requires_external_id(self):
        with pytest.raises(ValueError, match="external_id"):
            SatelliteRecord(
                **_base_satellite_kwargs(
                    sat_type=SatelliteType.CROSS_ACCOUNT_SAME_REGION,
                    provisioning_role_arn="arn:aws:iam::222222222222:role/prov",
                    execution_role_arn="arn:aws:iam::222222222222:role/exec",
                )
            )

    def test_cross_account_with_all_fields_succeeds(self):
        rec = SatelliteRecord(
            **_base_satellite_kwargs(
                sat_type=SatelliteType.CROSS_ACCOUNT_CROSS_REGION,
                provisioning_role_arn="arn:aws:iam::222222222222:role/prov",
                execution_role_arn="arn:aws:iam::222222222222:role/exec",
                external_id="ext-123",
            )
        )
        assert rec.is_cross_account is True


# ===================================================================
# Unit tests — DynamoDB key properties
# ===================================================================


class TestSatelliteRecordKeys:
    """Test DynamoDB pk/sk format."""

    def test_pk_format(self):
        rec = SatelliteRecord(**_base_satellite_kwargs())
        assert rec.pk == "TENANT#t-tenant-001"

    def test_sk_format(self):
        rec = SatelliteRecord(**_base_satellite_kwargs())
        assert rec.sk == "SATELLITE#region#us-east-1#account#123456789012"

    def test_sk_varies_with_region_and_account(self):
        rec = SatelliteRecord(
            **_base_satellite_kwargs(region="eu-west-1", account_id="999999999999")
        )
        assert rec.sk == "SATELLITE#region#eu-west-1#account#999999999999"


# ===================================================================
# Unit tests — CrossAccountRegistration
# ===================================================================


class TestCrossAccountRegistration:
    def test_valid_registration(self):
        reg = CrossAccountRegistration(
            registration_id="reg-001",
            tenant_id="t-001",
            target_account_id="222222222222",
            regions=["us-east-1"],
            external_id="ext-001",
        )
        assert reg.pk == "TENANT#t-001"
        assert reg.sk == "REGISTRATION#reg-001"

    def test_invalid_target_account_rejected(self):
        with pytest.raises(ValidationError):
            CrossAccountRegistration(
                registration_id="reg-001",
                tenant_id="t-001",
                target_account_id="bad",
                regions=["us-east-1"],
                external_id="ext-001",
            )

    def test_invalid_region_in_list_rejected(self):
        with pytest.raises(ValueError, match="Invalid AWS region"):
            CrossAccountRegistration(
                registration_id="reg-001",
                tenant_id="t-001",
                target_account_id="222222222222",
                regions=["not-a-region"],
                external_id="ext-001",
            )

    def test_empty_regions_rejected(self):
        with pytest.raises(ValidationError):
            CrossAccountRegistration(
                registration_id="reg-001",
                tenant_id="t-001",
                target_account_id="222222222222",
                regions=[],
                external_id="ext-001",
            )


# ===================================================================
# Registration Input Validation
# ===================================================================


class TestProperty1RegistrationInputValidation:
    """**Registration Input Validation** — property-based test that
    valid regions/accounts pass, invalid ones fail.

    """

    @settings(max_examples=100, deadline=None)
    @given(region=valid_region_st, account_id=valid_account_id_st)
    def test_valid_region_and_account_accepted(self, region: str, account_id: str):
        """Any string matching the AWS region pattern and 12-digit account ID
        should be accepted by SatelliteRecord."""
        rec = SatelliteRecord(**_base_satellite_kwargs(region=region, account_id=account_id))
        assert rec.region == region
        assert rec.account_id == account_id

    @settings(max_examples=100, deadline=None)
    @given(region=invalid_region_st)
    def test_invalid_region_rejected(self, region: str):
        """Any string NOT matching the AWS region pattern should be rejected."""
        with pytest.raises(ValidationError):
            SatelliteRecord(**_base_satellite_kwargs(region=region))

    @settings(max_examples=100, deadline=None)
    @given(account_id=invalid_account_id_st)
    def test_invalid_account_id_rejected(self, account_id: str):
        """Any string NOT matching the 12-digit pattern should be rejected."""
        with pytest.raises(ValidationError):
            SatelliteRecord(**_base_satellite_kwargs(account_id=account_id))

    @settings(max_examples=100, deadline=None)
    @given(region=valid_region_st)
    def test_valid_region_in_cross_account_registration(self, region: str):
        """Valid regions should also be accepted in CrossAccountRegistration.regions."""
        reg = CrossAccountRegistration(
            registration_id="reg-001",
            tenant_id="t-001",
            target_account_id="222222222222",
            regions=[region],
            external_id="ext-001",
        )
        assert reg.regions == [region]

    @settings(max_examples=100, deadline=None)
    @given(region=invalid_region_st)
    def test_invalid_region_in_cross_account_registration(self, region: str):
        """Invalid regions should be rejected in CrossAccountRegistration.regions."""
        with pytest.raises(ValueError):
            CrossAccountRegistration(
                registration_id="reg-001",
                tenant_id="t-001",
                target_account_id="222222222222",
                regions=[region],
                external_id="ext-001",
            )
