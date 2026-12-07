"""Property-based tests for satellite mapping correctness.

Satellite Mapping Correctness — For any bucket region and account,
and any set of active satellites, the satellite mapping logic SHALL return the
satellite whose region and account match the bucket, or raise UNSUPPORTED_REGION
if no match exists. The mapping SHALL never return an inactive or non-matching
satellite.

"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from connectors.domain.satellite_mapping import (
    SatelliteMapping,
    UnsupportedRegionError,
    map_connector_to_satellite,
)

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

AWS_REGIONS = [
    "us-east-1",
    "us-east-2",
    "us-west-1",
    "us-west-2",
    "eu-west-1",
    "eu-west-2",
    "eu-west-3",
    "eu-central-1",
    "eu-north-1",
    "ap-southeast-1",
    "ap-southeast-2",
    "ap-northeast-1",
    "ap-northeast-2",
    "ap-south-1",
    "sa-east-1",
    "ca-central-1",
    "me-south-1",
    "af-south-1",
]

_region = st.sampled_from(AWS_REGIONS)

_account_id = st.from_regex(r"\d{12}", fullmatch=True)

SATELLITE_STATUSES = ["active", "provisioning", "failed", "degraded", "decommissioned"]

_satellite_status = st.sampled_from(SATELLITE_STATUSES)


def _satellite_dict(
    region_st: st.SearchStrategy = _region,
    account_st: st.SearchStrategy = _account_id,
    status_st: st.SearchStrategy = _satellite_status,
) -> st.SearchStrategy:
    """Strategy that builds a satellite dict."""
    return st.fixed_dictionaries(
        {
            "region": region_st,
            "accountId": account_st,
            "status": status_st,
            "satelliteId": st.from_regex(r"sat-[a-z0-9]{8}", fullmatch=True),
            "displayName": st.just("Test Satellite"),
        }
    )


_satellites_list = st.lists(_satellite_dict(), min_size=0, max_size=8)

# Fixed primary region/account for all tests
PRIMARY_REGION = "us-east-1"
PRIMARY_ACCOUNT = "111111111111"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run_mapping(
    bucket_region: str,
    account_id: str,
    satellites: list[dict],
) -> SatelliteMapping | None:
    """Run map_connector_to_satellite with injected callables."""
    return map_connector_to_satellite(
        bucket_name="test-bucket",
        account_id=account_id,
        tenant_id="t-001",
        primary_region=PRIMARY_REGION,
        primary_account_id=PRIMARY_ACCOUNT,
        get_bucket_location=lambda _: bucket_region if bucket_region != "us-east-1" else None,
        query_active_satellites=lambda _: satellites,
    )


def _has_active_match(bucket_region: str, account_id: str, satellites: list[dict]) -> bool:
    """Check if any satellite is active and matches region + account."""
    return any(
        s["region"] == bucket_region and s["accountId"] == account_id and s["status"] == "active"
        for s in satellites
    )


def _is_primary(bucket_region: str, account_id: str) -> bool:
    return bucket_region == PRIMARY_REGION and account_id == PRIMARY_ACCOUNT


# ---------------------------------------------------------------------------
# Satellite Mapping Correctness
# ---------------------------------------------------------------------------


class TestSatelliteMappingCorrectness:
    """Satellite Mapping Correctness.

    For any bucket region and account, and any set of active satellites,
    the satellite mapping logic SHALL return the satellite whose region
    and account match the bucket, or raise UNSUPPORTED_REGION if no match
    exists. The mapping SHALL never return an inactive or non-matching
    satellite.

    """

    @settings(max_examples=200)
    @given(satellites=_satellites_list)
    def test_primary_region_and_account_returns_none(self, satellites: list[dict]) -> None:
        """Bucket in primary region AND primary account → None (no satellite)."""
        result = _run_mapping(PRIMARY_REGION, PRIMARY_ACCOUNT, satellites)
        assert result is None

    @settings(max_examples=200)
    @given(
        bucket_region=_region,
        bucket_account=_account_id,
        satellites=_satellites_list,
    )
    def test_matching_active_satellite_returned(
        self,
        bucket_region: str,
        bucket_account: str,
        satellites: list[dict],
    ) -> None:
        """If an active satellite matches region+account → returns that satellite.
        If no match and outside primary → UnsupportedRegionError.
        If primary region+account → None."""
        if _is_primary(bucket_region, bucket_account):
            result = _run_mapping(bucket_region, bucket_account, satellites)
            assert result is None
            return

        has_match = _has_active_match(bucket_region, bucket_account, satellites)

        if has_match:
            result = _run_mapping(bucket_region, bucket_account, satellites)
            assert isinstance(result, SatelliteMapping)
            assert result.deployment_region == bucket_region
            assert result.deployment_account_id == bucket_account
            assert result.satellite_mode is True
        else:
            with pytest.raises(UnsupportedRegionError) as exc_info:
                _run_mapping(bucket_region, bucket_account, satellites)
            err = exc_info.value
            assert err.bucket_region == bucket_region

    @settings(max_examples=200)
    @given(
        bucket_region=_region.filter(lambda r: r != PRIMARY_REGION),
        bucket_account=st.just(PRIMARY_ACCOUNT),
        satellites=_satellites_list,
    )
    def test_never_returns_inactive_satellite(
        self,
        bucket_region: str,
        bucket_account: str,
        satellites: list[dict],
    ) -> None:
        """The mapping SHALL never return an inactive or non-matching satellite."""
        try:
            result = _run_mapping(bucket_region, bucket_account, satellites)
        except UnsupportedRegionError:
            return  # expected when no active match

        if result is None:
            return  # primary region/account

        # Verify the returned satellite is active and matches
        matching = [
            s
            for s in satellites
            if s["region"] == result.deployment_region
            and s["accountId"] == result.deployment_account_id
            and s["status"] == "active"
        ]
        assert len(matching) >= 1, (
            f"Returned satellite region={result.deployment_region} "
            f"account={result.deployment_account_id} but no active match in input"
        )

    @settings(max_examples=200)
    @given(
        bucket_region=_region.filter(lambda r: r != PRIMARY_REGION),
        bucket_account=_account_id,
        satellites=_satellites_list,
    )
    def test_unsupported_region_lists_only_active_satellites(
        self,
        bucket_region: str,
        bucket_account: str,
        satellites: list[dict],
    ) -> None:
        """The available_satellites in UnsupportedRegionError contains only
        active satellites."""
        if _is_primary(bucket_region, bucket_account):
            return

        if _has_active_match(bucket_region, bucket_account, satellites):
            return  # skip — this case returns a mapping, not an error

        with pytest.raises(UnsupportedRegionError) as exc_info:
            _run_mapping(bucket_region, bucket_account, satellites)

        err = exc_info.value
        active_in_input = {s["satelliteId"] for s in satellites if s["status"] == "active"}
        available_ids = {s.satellite_id for s in err.available_satellites}

        # Every satellite in the error must be active
        assert available_ids <= active_in_input, (
            f"Error lists non-active satellites: {available_ids - active_in_input}"
        )
        # All active satellites should be listed
        assert active_in_input <= available_ids, (
            f"Error missing active satellites: {active_in_input - available_ids}"
        )
