"""Attaching a runtime-model location to a ``PLATFORM`` satellite.

A satellite location is two records written together, both in home:

* the ``model_runtime`` extension on the satellite's ``SatelliteRecord`` (config table), which
  holds **once** each of the location's infrastructure references: the model location role ARN,
  a newly generated model-location external ID (never the satellite's own), the status-delivery
  role, agent and gateway identifiers, the signing key ARN and pinned public-key fingerprints, the
  network profile, the regional artifact and ``modelctl-io`` buckets, the ECR repository and the
  KMS keys;
* the ``LOCATION#<locationId>`` item (runtime table), which holds only placement-facing fields
  and ``satelliteRef``. Account and region are **not** stored on it: they are read from the
  satellite record, so they exist in one place.

This module is pure: it validates the satellite, generates the external ID and builds both
records. ``RuntimeTable.attach_location`` writes them in one transaction conditional on the
satellite still being ``active`` with no extension.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import Field, field_validator

from shared_utilities.models import InternalModel

from ..errors import ErrorCode, StateError
from .clock import format_instant
from .entities import Location, LocationDriver, Residency, SatelliteRef
from .enums import LocationKind, LocationStatus, SatelliteAttachment

__all__ = [
    "LOCATION_ID_PATTERN",
    "PLATFORM_TENANT",
    "AttachRequest",
    "LocationAttachment",
    "ModelRuntimeExtension",
    "plan_attach",
    "redact",
]

PLATFORM_TENANT = "PLATFORM"
#: ``loc-<region>-<suffix>``-style ids; ``home`` is reserved.
LOCATION_ID_PATTERN = re.compile(r"^loc-[a-z0-9][a-z0-9-]{1,60}$")
_ARN = re.compile(r"^arn:aws:[a-z0-9-]+:[a-z0-9-]*:\d{12}:.+$")
_FINGERPRINT = re.compile(r"^sha256:[0-9a-f]{64}$")


class ModelRuntimeExtension(InternalModel):
    """``SatelliteRecord.model_runtime``. Every reference is stored here once.

    Fields the foundation creates later are optional at attach: a location is
    ``registering`` until its foundation exists and is probed.
    """

    location_id: str
    #: Generated at attach; distinct from the satellite's ``external_id``.
    external_id: str = Field(min_length=32)
    location_role_arn: str | None = None
    status_delivery_role_arn: str | None = None
    agent_id: str | None = None
    gateway_id: str | None = None
    signing_key_arn: str | None = None
    signing_key_fingerprints: list[str] = Field(default_factory=list)
    network_profile: str | None = None
    artifact_bucket: str | None = None
    io_bucket: str | None = None
    ecr_repository: str | None = None
    kms_key_arns: dict[str, str] = Field(default_factory=dict)
    attached_at: str
    attached_by: str

    @field_validator("location_role_arn", "status_delivery_role_arn", "signing_key_arn")
    @classmethod
    def _arn(cls, value: str | None) -> str | None:
        if value is not None and not _ARN.fullmatch(value):
            raise ValueError("not an aws-partition ARN")
        return value

    @field_validator("signing_key_fingerprints")
    @classmethod
    def _fingerprints(cls, value: list[str]) -> list[str]:
        bad = [v for v in value if not _FINGERPRINT.fullmatch(v)]
        if bad:
            raise ValueError("fingerprints are sha256:<64 hex>")
        return value


@dataclass(frozen=True)
class AttachRequest:
    """What an admin asks for (served over the API)."""

    location_id: str
    satellite_id: str
    drivers: tuple[LocationDriver, ...] = ()
    residency: Residency | None = None
    cost_tier: str = "standard"
    network_profile: str | None = None


@dataclass(frozen=True)
class LocationAttachment:
    """Both records an attach writes, and the condition the satellite must still meet."""

    location: Location
    extension: ModelRuntimeExtension
    #: The satellite's config-table key, read from the record (never rebuilt from input).
    satellite_key: Mapping[str, str]


def plan_attach(
    request: AttachRequest,
    satellite: Mapping[str, Any],
    *,
    actor: str,
    now: datetime,
    token: Callable[[int], str] = secrets.token_hex,
) -> LocationAttachment:
    """Validate ``satellite`` for an attach and build both records, or refuse.

    ``satellite`` is the stored ``SatelliteRecord`` item (snake_case, with ``PK``/``SK``).
    Refusals: a malformed location id (``PLACEMENT_INVALID``), a tenant-owned satellite
    (``SATELLITE_NOT_PLATFORM``), another partition (``PARTITION_UNSUPPORTED``), a satellite
    that is not ``active`` (``SATELLITE_NOT_ACTIVE``) or one already attached
    (``SATELLITE_ALREADY_ATTACHED``).
    """
    if not LOCATION_ID_PATTERN.fullmatch(request.location_id):
        raise StateError(
            ErrorCode.PLACEMENT_INVALID,
            "a location id is loc-<lowercase letters, digits, hyphens>; home is reserved",
        )
    if satellite.get("tenant_id") != PLATFORM_TENANT:
        raise StateError(
            ErrorCode.SATELLITE_NOT_PLATFORM,
            "only a PLATFORM-owned satellite can host runtime models",
        )
    partition = satellite.get("partition") or "aws"
    if partition != "aws":
        raise StateError(
            ErrorCode.PARTITION_UNSUPPORTED,
            f"partition {partition!r} is not supported yet",
        )
    if satellite.get("status") != "active":
        raise StateError(
            ErrorCode.SATELLITE_NOT_ACTIVE,
            f"the satellite is {satellite.get('status')!r}, not active",
        )
    if satellite.get("model_runtime"):
        raise StateError(
            ErrorCode.SATELLITE_ALREADY_ATTACHED,
            "the satellite already hosts a runtime-model location",
        )
    external_id = token(32)
    if external_id == satellite.get("external_id"):  # pragma: no cover - 256 random bits
        raise StateError(ErrorCode.STATE_CONFLICT, "generated external ID collided; retry")
    ref = SatelliteRef(tenant_id=PLATFORM_TENANT, satellite_id=str(satellite["satellite_id"]))
    location = Location(
        location_id=request.location_id,
        kind=LocationKind.SATELLITE,
        satellite_ref=ref,
        status=LocationStatus.REGISTERING,
        satellite_attachment=SatelliteAttachment.ATTACHED,
        attached_satellite_ref=ref.ref,
        drivers=list(request.drivers),
        residency=request.residency or Residency(),
        cost_tier=request.cost_tier,
        network_profile=request.network_profile,
        installed_by=actor,
        installed_at=now,
        updated_at=now,
    )
    extension = ModelRuntimeExtension(
        location_id=request.location_id,
        external_id=external_id,
        network_profile=request.network_profile,
        attached_at=format_instant(now),
        attached_by=actor,
    )
    return LocationAttachment(
        location=location,
        extension=extension,
        satellite_key={"PK": str(satellite["PK"]), "SK": str(satellite["SK"])},
    )


_SECRET_KEYS = frozenset(
    {
        "external_id",
        "location_role_arn",
        "status_delivery_role_arn",
        "signing_key_arn",
        "kms_key_arns",
        "provisioning_role_arn",
        "execution_role_arn",
    }
)


def redact(value: Any) -> Any:
    """``value`` with every role ARN, external ID and key ARN replaced (logs)."""
    if isinstance(value, Mapping):
        return {k: ("<redacted>" if k in _SECRET_KEYS else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str) and value.startswith("arn:"):
        return "<redacted>"
    return value
