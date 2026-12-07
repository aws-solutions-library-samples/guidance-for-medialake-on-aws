"""Unit tests for pipeline satellite validation."""

from __future__ import annotations

import pytest
from domain.satellite_validation import (
    AvailableSatellite,
    InvalidSatelliteTargetError,
    SatelliteTarget,
    validate_satellite_target,
)

PRIMARY_REGION = "us-east-1"
PRIMARY_ACCOUNT = "111111111111"


def _make_satellite(
    region: str = "eu-west-1",
    account_id: str = "222222222222",
    satellite_id: str = "sat-abc123",
    status: str = "active",
    display_name: str = "",
) -> dict:
    return {
        "region": region,
        "account_id": account_id,
        "satellite_id": satellite_id,
        "status": status,
        "display_name": display_name,
    }


def _query_returning(*satellites):
    """Return a query callable that returns the given satellites."""

    def _query(tenant_id: str) -> list[dict]:
        return list(satellites)

    return _query


class TestValidateSatelliteTarget:
    """Tests for validate_satellite_target()."""

    def test_both_none_returns_none(self):
        """No satellite fields → pipeline runs in primary region."""
        result = validate_satellite_target(
            execution_region=None,
            execution_account_id=None,
            tenant_id="t-001",
            primary_region=PRIMARY_REGION,
            primary_account_id=PRIMARY_ACCOUNT,
            query_active_satellites=_query_returning(),
        )
        assert result is None

    def test_primary_region_and_account_returns_none(self):
        """Targeting primary region/account explicitly → no satellite needed."""
        result = validate_satellite_target(
            execution_region=PRIMARY_REGION,
            execution_account_id=PRIMARY_ACCOUNT,
            tenant_id="t-001",
            primary_region=PRIMARY_REGION,
            primary_account_id=PRIMARY_ACCOUNT,
            query_active_satellites=_query_returning(),
        )
        assert result is None

    def test_matching_active_satellite_returns_target(self):
        """Matching active satellite → returns SatelliteTarget."""
        sat = _make_satellite(region="eu-west-1", account_id="222222222222")
        result = validate_satellite_target(
            execution_region="eu-west-1",
            execution_account_id="222222222222",
            tenant_id="t-001",
            primary_region=PRIMARY_REGION,
            primary_account_id=PRIMARY_ACCOUNT,
            query_active_satellites=_query_returning(sat),
        )
        assert isinstance(result, SatelliteTarget)
        assert result.execution_region == "eu-west-1"
        assert result.execution_account_id == "222222222222"
        assert result.satellite_id == "sat-abc123"

    def test_no_matching_satellite_raises_error(self):
        """No active satellite for target → raises InvalidSatelliteTargetError."""
        sat = _make_satellite(region="ap-southeast-1", account_id="333333333333")
        with pytest.raises(InvalidSatelliteTargetError) as exc_info:
            validate_satellite_target(
                execution_region="eu-west-1",
                execution_account_id="222222222222",
                tenant_id="t-001",
                primary_region=PRIMARY_REGION,
                primary_account_id=PRIMARY_ACCOUNT,
                query_active_satellites=_query_returning(sat),
            )
        err = exc_info.value
        assert err.execution_region == "eu-west-1"
        assert len(err.available_satellites) == 1
        assert err.available_satellites[0].region == "ap-southeast-1"

    def test_inactive_satellite_not_matched(self):
        """Satellite with non-active status is not matched."""
        sat = _make_satellite(region="eu-west-1", account_id="222222222222", status="provisioning")
        with pytest.raises(InvalidSatelliteTargetError):
            validate_satellite_target(
                execution_region="eu-west-1",
                execution_account_id="222222222222",
                tenant_id="t-001",
                primary_region=PRIMARY_REGION,
                primary_account_id=PRIMARY_ACCOUNT,
                query_active_satellites=_query_returning(sat),
            )

    def test_invalid_region_format_raises_value_error(self):
        """Invalid region format → ValueError."""
        with pytest.raises(ValueError, match="Invalid execution_region format"):
            validate_satellite_target(
                execution_region="not-a-region",
                execution_account_id="222222222222",
                tenant_id="t-001",
                primary_region=PRIMARY_REGION,
                primary_account_id=PRIMARY_ACCOUNT,
                query_active_satellites=_query_returning(),
            )

    def test_invalid_account_format_raises_value_error(self):
        """Invalid account ID format → ValueError."""
        with pytest.raises(ValueError, match="Invalid execution_account_id format"):
            validate_satellite_target(
                execution_region="eu-west-1",
                execution_account_id="bad-account",
                tenant_id="t-001",
                primary_region=PRIMARY_REGION,
                primary_account_id=PRIMARY_ACCOUNT,
                query_active_satellites=_query_returning(),
            )

    def test_region_only_defaults_account_to_primary(self):
        """Only execution_region set → account defaults to primary."""
        sat = _make_satellite(region="eu-west-1", account_id=PRIMARY_ACCOUNT)
        result = validate_satellite_target(
            execution_region="eu-west-1",
            execution_account_id=None,
            tenant_id="t-001",
            primary_region=PRIMARY_REGION,
            primary_account_id=PRIMARY_ACCOUNT,
            query_active_satellites=_query_returning(sat),
        )
        assert isinstance(result, SatelliteTarget)
        assert result.execution_account_id == PRIMARY_ACCOUNT

    def test_account_only_defaults_region_to_primary(self):
        """Only execution_account_id set → region defaults to primary."""
        sat = _make_satellite(region=PRIMARY_REGION, account_id="222222222222")
        result = validate_satellite_target(
            execution_region=None,
            execution_account_id="222222222222",
            tenant_id="t-001",
            primary_region=PRIMARY_REGION,
            primary_account_id=PRIMARY_ACCOUNT,
            query_active_satellites=_query_returning(sat),
        )
        assert isinstance(result, SatelliteTarget)
        assert result.execution_region == PRIMARY_REGION

    def test_error_includes_available_satellites(self):
        """Error response includes list of available active satellites."""
        sats = [
            _make_satellite(region="eu-west-1", account_id="222222222222", satellite_id="sat-1"),
            _make_satellite(
                region="ap-southeast-1", account_id="333333333333", satellite_id="sat-2"
            ),
            _make_satellite(
                region="eu-central-1",
                account_id="444444444444",
                satellite_id="sat-3",
                status="failed",
            ),
        ]
        with pytest.raises(InvalidSatelliteTargetError) as exc_info:
            validate_satellite_target(
                execution_region="us-west-2",
                execution_account_id="555555555555",
                tenant_id="t-001",
                primary_region=PRIMARY_REGION,
                primary_account_id=PRIMARY_ACCOUNT,
                query_active_satellites=_query_returning(*sats),
            )
        # Only active satellites in available list (not the failed one)
        available = exc_info.value.available_satellites
        assert len(available) == 2
        assert {s.satellite_id for s in available} == {"sat-1", "sat-2"}


class TestSatelliteTarget:
    """Tests for SatelliteTarget dataclass."""

    def test_creation(self):
        target = SatelliteTarget(
            execution_region="eu-west-1",
            execution_account_id="222222222222",
            satellite_id="sat-abc",
        )
        assert target.execution_region == "eu-west-1"
        assert target.execution_account_id == "222222222222"
        assert target.satellite_id == "sat-abc"


class TestInvalidSatelliteTargetError:
    """Tests for InvalidSatelliteTargetError."""

    def test_str_representation(self):
        err = InvalidSatelliteTargetError(
            execution_region="eu-west-1",
            execution_account_id="222222222222",
            available_satellites=[
                AvailableSatellite(
                    satellite_id="sat-1", region="ap-southeast-1", account_id="333333333333"
                ),
            ],
        )
        msg = str(err)
        assert "eu-west-1" in msg
        assert "ap-southeast-1" in msg

    def test_str_no_available(self):
        err = InvalidSatelliteTargetError(
            execution_region="eu-west-1",
            execution_account_id="222222222222",
        )
        assert "none" in str(err)
