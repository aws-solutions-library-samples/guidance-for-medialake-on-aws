"""Unit tests for connector satellite mapping logic.

Tests bucket region detection, satellite matching, and the orchestration
function that maps connectors to satellites.

"""

from __future__ import annotations

import pytest

from connectors.domain.satellite_mapping import (
    AvailableSatellite,
    SatelliteMapping,
    UnsupportedRegionError,
    detect_bucket_region,
    find_matching_satellite,
    map_connector_to_satellite,
)

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

PRIMARY_REGION = "us-east-1"
PRIMARY_ACCOUNT = "111111111111"


def _make_satellite(
    region: str = "eu-west-1",
    account_id: str = PRIMARY_ACCOUNT,
    satellite_id: str = "sat-001",
    status: str = "active",
    display_name: str = "Europe Ireland",
) -> dict:
    return {
        "region": region,
        "accountId": account_id,
        "satelliteId": satellite_id,
        "status": status,
        "displayName": display_name,
    }


# ===================================================================
# detect_bucket_region
# ===================================================================


class TestDetectBucketRegion:
    """S3:GetBucketLocation auto-detection."""

    def test_returns_location_constraint(self):
        result = detect_bucket_region(
            "my-bucket",
            get_bucket_location=lambda _: "eu-west-1",
        )
        assert result == "eu-west-1"

    def test_none_means_us_east_1(self):
        """S3 returns None for us-east-1 buckets."""
        result = detect_bucket_region(
            "my-bucket",
            get_bucket_location=lambda _: None,
        )
        assert result == "us-east-1"

    def test_empty_string_means_us_east_1(self):
        """S3 may return empty string for us-east-1."""
        result = detect_bucket_region(
            "my-bucket",
            get_bucket_location=lambda _: "",
        )
        assert result == "us-east-1"

    def test_passes_bucket_name_to_callable(self):
        captured = {}

        def mock_location(bucket: str) -> str:
            captured["bucket"] = bucket
            return "ap-southeast-1"

        detect_bucket_region("test-bucket-123", get_bucket_location=mock_location)
        assert captured["bucket"] == "test-bucket-123"


# ===================================================================
# find_matching_satellite
# ===================================================================


class TestFindMatchingSatellite:
    """Query Config Service for matching satellite."""

    def test_finds_matching_active_satellite(self):
        satellites = [
            _make_satellite(region="eu-west-1", status="active"),
            _make_satellite(region="ap-southeast-1", satellite_id="sat-002", status="active"),
        ]
        result = find_matching_satellite(
            "eu-west-1",
            PRIMARY_ACCOUNT,
            "t-001",
            query_active_satellites=lambda _: satellites,
        )
        assert result is not None
        assert result["satelliteId"] == "sat-001"

    def test_returns_none_when_no_match(self):
        satellites = [_make_satellite(region="eu-west-1", status="active")]
        result = find_matching_satellite(
            "ap-southeast-1",
            PRIMARY_ACCOUNT,
            "t-001",
            query_active_satellites=lambda _: satellites,
        )
        assert result is None

    def test_ignores_non_active_satellites(self):
        satellites = [_make_satellite(region="eu-west-1", status="provisioning")]
        result = find_matching_satellite(
            "eu-west-1",
            PRIMARY_ACCOUNT,
            "t-001",
            query_active_satellites=lambda _: satellites,
        )
        assert result is None

    def test_matches_on_both_region_and_account(self):
        satellites = [
            _make_satellite(region="eu-west-1", account_id="222222222222"),
            _make_satellite(
                region="eu-west-1",
                account_id=PRIMARY_ACCOUNT,
                satellite_id="sat-002",
            ),
        ]
        result = find_matching_satellite(
            "eu-west-1",
            PRIMARY_ACCOUNT,
            "t-001",
            query_active_satellites=lambda _: satellites,
        )
        assert result is not None
        assert result["satelliteId"] == "sat-002"

    def test_returns_none_for_empty_list(self):
        result = find_matching_satellite(
            "eu-west-1",
            PRIMARY_ACCOUNT,
            "t-001",
            query_active_satellites=lambda _: [],
        )
        assert result is None


# ===================================================================
# map_connector_to_satellite
# ===================================================================


class TestMapConnectorToSatellite:
    """Full orchestration."""

    def test_returns_none_for_primary_region_bucket(self):
        """Bucket in primary region/account needs no satellite."""
        result = map_connector_to_satellite(
            bucket_name="my-bucket",
            account_id=PRIMARY_ACCOUNT,
            tenant_id="t-001",
            primary_region=PRIMARY_REGION,
            primary_account_id=PRIMARY_ACCOUNT,
            get_bucket_location=lambda _: None,  # us-east-1
            query_active_satellites=lambda _: [],
        )
        assert result is None

    def test_returns_mapping_when_satellite_matches(self):
        satellites = [_make_satellite(region="eu-west-1", satellite_id="sat-eu")]
        result = map_connector_to_satellite(
            bucket_name="eu-bucket",
            account_id=PRIMARY_ACCOUNT,
            tenant_id="t-001",
            primary_region=PRIMARY_REGION,
            primary_account_id=PRIMARY_ACCOUNT,
            get_bucket_location=lambda _: "eu-west-1",
            query_active_satellites=lambda _: satellites,
        )
        assert isinstance(result, SatelliteMapping)
        assert result.deployment_region == "eu-west-1"
        assert result.satellite_id == "sat-eu"
        assert result.satellite_mode is True

    def test_raises_unsupported_region_when_no_satellite(self):
        """UNSUPPORTED_REGION error."""
        satellites = [_make_satellite(region="eu-west-1", satellite_id="sat-eu")]
        with pytest.raises(UnsupportedRegionError) as exc_info:
            map_connector_to_satellite(
                bucket_name="ap-bucket",
                account_id=PRIMARY_ACCOUNT,
                tenant_id="t-001",
                primary_region=PRIMARY_REGION,
                primary_account_id=PRIMARY_ACCOUNT,
                get_bucket_location=lambda _: "ap-southeast-1",
                query_active_satellites=lambda _: satellites,
            )
        err = exc_info.value
        assert err.bucket_region == "ap-southeast-1"
        assert len(err.available_satellites) == 1
        assert err.available_satellites[0].region == "eu-west-1"

    def test_unsupported_region_error_includes_all_active_satellites(self):
        satellites = [
            _make_satellite(region="eu-west-1", satellite_id="sat-eu"),
            _make_satellite(region="ap-southeast-1", satellite_id="sat-ap", status="active"),
            _make_satellite(region="us-west-2", satellite_id="sat-us", status="provisioning"),
        ]
        with pytest.raises(UnsupportedRegionError) as exc_info:
            map_connector_to_satellite(
                bucket_name="sa-bucket",
                account_id=PRIMARY_ACCOUNT,
                tenant_id="t-001",
                primary_region=PRIMARY_REGION,
                primary_account_id=PRIMARY_ACCOUNT,
                get_bucket_location=lambda _: "sa-east-1",
                query_active_satellites=lambda _: satellites,
            )
        err = exc_info.value
        # Only active satellites in the available list
        active_regions = {s.region for s in err.available_satellites}
        assert "eu-west-1" in active_regions
        assert "ap-southeast-1" in active_regions
        assert "us-west-2" not in active_regions  # provisioning, not active

    def test_cross_account_bucket_maps_to_satellite(self):
        cross_account = "222222222222"
        satellites = [
            _make_satellite(
                region="us-east-1",
                account_id=cross_account,
                satellite_id="sat-cross",
            )
        ]
        result = map_connector_to_satellite(
            bucket_name="cross-bucket",
            account_id=cross_account,
            tenant_id="t-001",
            primary_region=PRIMARY_REGION,
            primary_account_id=PRIMARY_ACCOUNT,
            get_bucket_location=lambda _: None,  # us-east-1
            query_active_satellites=lambda _: satellites,
        )
        assert isinstance(result, SatelliteMapping)
        assert result.deployment_account_id == cross_account
        assert result.satellite_id == "sat-cross"

    def test_unsupported_region_str_representation(self):
        err = UnsupportedRegionError(
            bucket_region="ap-northeast-1",
            available_satellites=[
                AvailableSatellite(satellite_id="sat-1", region="eu-west-1", account_id="111"),
            ],
        )
        msg = str(err)
        assert "ap-northeast-1" in msg
        assert "eu-west-1" in msg
