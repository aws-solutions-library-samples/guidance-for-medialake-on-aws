"""Pipeline satellite validation — validate execution region/account against active satellites.

Pure domain layer — no AWS imports. Satellite queries are injected via callables.

"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_REGION_PATTERN = re.compile(r"^[a-z]{2}-[a-z]+-\d+$")
_ACCOUNT_PATTERN = re.compile(r"^\d{12}$")


# ---------------------------------------------------------------------------
# Result / error types
# ---------------------------------------------------------------------------


@dataclass
class SatelliteTarget:
    """Validated satellite target for pipeline deployment."""

    execution_region: str
    execution_account_id: str
    satellite_id: str


@dataclass
class AvailableSatellite:
    """Summary of an available satellite for error responses."""

    satellite_id: str
    region: str
    account_id: str
    display_name: str = ""


@dataclass
class InvalidSatelliteTargetError(Exception):
    """Raised when the specified execution region/account has no active satellite."""

    execution_region: str
    execution_account_id: str
    available_satellites: list[AvailableSatellite] = field(default_factory=list)

    def __str__(self) -> str:
        regions = ", ".join(s.region for s in self.available_satellites) or "none"
        return (
            f"No active satellite for region '{self.execution_region}' "
            f"account '{self.execution_account_id}'. "
            f"Available satellite regions: {regions}"
        )


# ---------------------------------------------------------------------------
# Validation functions
# ---------------------------------------------------------------------------


def validate_satellite_target(
    execution_region: str | None,
    execution_account_id: str | None,
    tenant_id: str,
    primary_region: str,
    primary_account_id: str,
    *,
    query_active_satellites: callable,
) -> SatelliteTarget | None:
    """Validate that execution_region/execution_account_id target an active satellite.

    If both fields are ``None``, returns ``None`` (pipeline runs in primary region).

    If the target matches the primary region and account, returns ``None``.

    If a matching active satellite exists, returns a ``SatelliteTarget``.

    Raises ``ValueError`` for invalid region/account format.
    Raises ``InvalidSatelliteTargetError`` if no active satellite matches.

    Args:
        execution_region: Target AWS region (or None for primary).
        execution_account_id: Target AWS account (or None for primary).
        tenant_id: Requesting tenant ID.
        primary_region: The control-plane region.
        primary_account_id: The control-plane AWS account ID.
        query_active_satellites: Callable accepting ``tenant_id``, returning
            list of satellite dicts with ``region``, ``accountId``, ``status``,
            ``satelliteId`` keys.

    Returns:
        ``SatelliteTarget`` when a satellite is matched, ``None`` when
        targeting the primary region.

    Raises:
        ValueError: Invalid region or account format.
        InvalidSatelliteTargetError: No active satellite for the target.
    """
    # Both None → primary region, no satellite needed
    if execution_region is None and execution_account_id is None:
        return None

    # If one is set, default the other to primary
    region = execution_region or primary_region
    account_id = execution_account_id or primary_account_id

    # Format validation
    if not _REGION_PATTERN.match(region):
        raise ValueError(f"Invalid execution_region format: '{region}'")
    if not _ACCOUNT_PATTERN.match(account_id):
        raise ValueError(f"Invalid execution_account_id format: '{account_id}'")

    # Target is the primary region/account — no satellite needed
    if region == primary_region and account_id == primary_account_id:
        return None

    # Search for matching active satellite
    satellites = query_active_satellites(tenant_id)
    for sat in satellites:
        if (
            sat.get("region") == region
            and sat.get("account_id") == account_id
            and sat.get("status") == "active"
        ):
            return SatelliteTarget(
                execution_region=region,
                execution_account_id=account_id,
                satellite_id=sat["satellite_id"],
            )

    # No match — build available list for the error
    available = [
        AvailableSatellite(
            satellite_id=s["satellite_id"],
            region=s["region"],
            account_id=s["account_id"],
            display_name=s.get("display_name", ""),
        )
        for s in satellites
        if s.get("status") == "active"
    ]
    raise InvalidSatelliteTargetError(
        execution_region=region,
        execution_account_id=account_id,
        available_satellites=available,
    )
