"""Satellite mapping logic for connector bucket region auto-detection.

Pure domain layer — orchestration functions that determine which satellite
a connector should be deployed to based on the bucket's region and account.

AWS SDK calls (s3:GetBucketLocation, DynamoDB queries) are injected via
callables so this module stays free of direct AWS imports.

"""

from __future__ import annotations

from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class SatelliteMapping:
    """Result of mapping a bucket to a satellite deployment target."""

    deployment_region: str
    deployment_account_id: str
    satellite_id: str
    satellite_mode: bool = True


@dataclass
class AvailableSatellite:
    """Summary of an available satellite for error responses."""

    satellite_id: str
    region: str
    account_id: str
    display_name: str = ""


@dataclass
class UnsupportedRegionError(Exception):
    """Raised when no active satellite matches the bucket region/account."""

    bucket_region: str
    available_satellites: list[AvailableSatellite] = field(default_factory=list)

    def __str__(self) -> str:
        regions = ", ".join(s.region for s in self.available_satellites) or "none"
        return (
            f"No active satellite for region '{self.bucket_region}'. "
            f"Available satellite regions: {regions}"
        )


# ---------------------------------------------------------------------------
# Core functions
# ---------------------------------------------------------------------------


def detect_bucket_region(
    bucket_name: str,
    *,
    get_bucket_location: callable,
) -> str:
    """Determine the AWS region of an S3 bucket.

    Args:
        bucket_name: The S3 bucket name.
        get_bucket_location: A callable that accepts ``bucket_name`` and
            returns the ``LocationConstraint`` value from the
            ``s3:GetBucketLocation`` API (``None`` means ``us-east-1``).

    Returns:
        The AWS region string (e.g. ``"eu-west-1"``).
    """
    location = get_bucket_location(bucket_name)
    # S3 returns None / empty string for us-east-1
    return location or "us-east-1"


def find_matching_satellite(
    region: str,
    account_id: str,
    tenant_id: str,
    *,
    query_active_satellites: callable,
) -> dict | None:
    """Find an active satellite matching the given region and account.

    Args:
        region: Target AWS region.
        account_id: Target AWS account ID.
        tenant_id: The requesting tenant.
        query_active_satellites: A callable that accepts ``tenant_id`` and
            returns a list of satellite dicts with at least ``region``,
            ``accountId``, ``status``, and ``satelliteId`` keys.

    Returns:
        The matching satellite dict, or ``None`` if no match.
    """
    satellites = query_active_satellites(tenant_id)
    for sat in satellites:
        if (
            sat.get("region") == region
            and sat.get("accountId") == account_id
            and sat.get("status") == "active"
        ):
            return sat
    return None


def map_connector_to_satellite(
    bucket_name: str,
    account_id: str,
    tenant_id: str,
    primary_region: str,
    primary_account_id: str,
    *,
    get_bucket_location: callable,
    query_active_satellites: callable,
) -> SatelliteMapping | None:
    """Orchestrate bucket region detection and satellite matching.

    If the bucket is in the primary region *and* account, returns ``None``
    (no satellite needed — deploy locally).

    If a matching active satellite exists, returns a ``SatelliteMapping``.

    If no satellite matches and the bucket is outside the primary
    region/account, raises ``UnsupportedRegionError`` with the list of
    available satellites.

    Args:
        bucket_name: S3 bucket name.
        account_id: AWS account that owns the bucket.
        tenant_id: Requesting tenant ID.
        primary_region: The control-plane region (e.g. ``"us-east-1"``).
        primary_account_id: The control-plane AWS account ID.
        get_bucket_location: Injected S3 location callable.
        query_active_satellites: Injected satellite query callable.

    Returns:
        ``SatelliteMapping`` when a satellite is matched, ``None`` when the
        bucket is in the primary region/account.

    Raises:
        UnsupportedRegionError: When no satellite covers the bucket's
            region/account.
    """
    bucket_region = detect_bucket_region(bucket_name, get_bucket_location=get_bucket_location)

    # Bucket is in the primary region and account — no satellite needed
    if bucket_region == primary_region and account_id == primary_account_id:
        return None

    satellite = find_matching_satellite(
        bucket_region,
        account_id,
        tenant_id,
        query_active_satellites=query_active_satellites,
    )

    if satellite:
        return SatelliteMapping(
            deployment_region=satellite["region"],
            deployment_account_id=satellite["accountId"],
            satellite_id=satellite["satelliteId"],
            satellite_mode=True,
        )

    # No match — build available list for the error
    all_satellites = query_active_satellites(tenant_id)
    available = [
        AvailableSatellite(
            satellite_id=s["satelliteId"],
            region=s["region"],
            account_id=s["accountId"],
            display_name=s.get("displayName", ""),
        )
        for s in all_satellites
        if s.get("status") == "active"
    ]
    raise UnsupportedRegionError(
        bucket_region=bucket_region,
        available_satellites=available,
    )
