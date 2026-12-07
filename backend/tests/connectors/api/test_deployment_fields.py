"""Where a new S3 connector deploys, with satellites read from the config API."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

_API = str(Path(__file__).resolve().parents[3] / "src" / "connectors" / "api")
if _API not in sys.path:
    sys.path.insert(0, _API)

from domain.satellite_mapping import UnsupportedRegionError  # noqa: E402

from connectors.api.routes import manage_connectors  # noqa: E402

PRIMARY_ACCOUNT = "111111111111"
SAT_ACCOUNT = "222222222222"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AWS_ACCOUNT_ID", PRIMARY_ACCOUNT)
    monkeypatch.setenv("AWS_REGION", "us-east-1")


def _fields(bucket_region: str, satellites: list[dict], **data):
    s3 = MagicMock()
    s3.get_bucket_location.return_value = {"LocationConstraint": bucket_region}
    directory = MagicMock()
    directory.active_satellites.return_value = satellites
    with (
        patch.object(manage_connectors.boto3, "client", return_value=s3),
        patch.object(manage_connectors, "satellite_directory", directory),
    ):
        return manage_connectors._deployment_fields("t1", {"bucketName": "b", **data})


def _sat(account: str, region: str) -> dict:
    return {
        "satelliteId": f"sat-{account}-{region}",
        "accountId": account,
        "region": region,
        "status": "active",
        "displayName": "EU",
    }


def test_a_primary_region_bucket_needs_no_satellite():
    assert _fields("us-east-1", []) == {}


def test_a_cross_account_bucket_maps_to_its_satellite():
    fields = _fields(
        "eu-west-1",
        [_sat(SAT_ACCOUNT, "eu-west-1")],
        bucketAccountId=SAT_ACCOUNT,
        bucketRegion="eu-west-1",
    )
    assert fields["satellite_id"] == f"sat-{SAT_ACCOUNT}-eu-west-1"
    assert fields["deployment_account_id"] == SAT_ACCOUNT
    assert fields["satellite_mode"] is True


def test_a_cross_account_bucket_without_a_satellite_is_refused():
    with pytest.raises(UnsupportedRegionError) as exc:
        _fields("eu-west-1", [_sat(SAT_ACCOUNT, "ap-south-1")], bucketAccountId=SAT_ACCOUNT)
    assert [s.account_id for s in exc.value.available_satellites] == [SAT_ACCOUNT]


def test_a_same_account_bucket_in_another_region_deploys_there_without_a_satellite():
    assert _fields("eu-west-1", []) == {}


def test_a_same_account_satellite_in_the_buckets_region_is_used():
    fields = _fields("eu-west-1", [_sat(PRIMARY_ACCOUNT, "eu-west-1")])
    assert fields["deployment_region"] == "eu-west-1"
    # The detected Region is settled in the settings.
    assert fields["config"]["bucketRegion"] == "eu-west-1"
