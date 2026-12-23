"""Config domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field
from typing import ClassVar


@dataclass
class TenantCreated:
    """Published when a new tenant is created."""

    tenant_id: str = ""
    name: str = ""
    created_by: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="TenantCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "resource_label": "name",
        "actor_id": "created_by",
    }


@dataclass
class TenantUpdated:
    """Published when tenant configuration changes."""

    tenant_id: str = ""
    updated_fields: list[str] = field(default_factory=list)
    updated_by: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="TenantUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "actor_id": "updated_by",
    }


@dataclass
class TenantDeactivated:
    """Published when a tenant is deactivated."""

    tenant_id: str = ""
    deactivated_by: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="TenantDeactivated", init=False)
    activity: ClassVar[dict] = {
        "action": "deactivated",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "actor_id": "deactivated_by",
    }


@dataclass
class TenantReactivated:
    """Published when a tenant is reactivated."""

    tenant_id: str = ""
    reactivated_by: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="TenantReactivated", init=False)
    activity: ClassVar[dict] = {
        "action": "reactivated",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "actor_id": "reactivated_by",
    }


@dataclass
class TenantDeleted:
    """Published when a tenant is permanently deleted."""

    tenant_id: str = ""
    deleted_by: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="TenantDeleted", init=False)
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
        "actor_id": "deleted_by",
    }


# ---------------------------------------------------------------------------
# Satellite events
# ---------------------------------------------------------------------------


@dataclass
class SatelliteRegistered:
    """Published when a new satellite region/account is registered."""

    satellite_id: str = ""
    tenant_id: str = ""
    region: str = ""
    account_id: str = ""
    satellite_type: str = ""
    registered_by: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="SatelliteRegistered", init=False)
    activity: ClassVar[dict] = {
        "action": "registered",
        "resource_type": "satellite",
        "resource_id": "satellite_id",
        "resource_label": "region",
        "actor_id": "registered_by",
    }


@dataclass
class SatelliteRegionProvisioned:
    """Published when satellite foundation provisioning completes successfully."""

    satellite_id: str = ""
    tenant_id: str = ""
    region: str = ""
    account_id: str = ""
    event_bus_arn: str = ""
    artifact_bucket: str = ""
    pipeline_io_bucket: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="SatelliteRegionProvisioned", init=False)
    activity: ClassVar[dict] = {
        "action": "provisioned",
        "resource_type": "satellite",
        "resource_id": "satellite_id",
        "resource_label": "region",
    }


@dataclass
class SatelliteProvisioningFailed:
    """Published when satellite foundation provisioning fails."""

    satellite_id: str = ""
    tenant_id: str = ""
    region: str = ""
    account_id: str = ""
    failed_step: str = ""
    error: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="SatelliteProvisioningFailed", init=False)
    activity: ClassVar[dict] = {
        "action": "provisioning_failed",
        "resource_type": "satellite",
        "resource_id": "satellite_id",
        "resource_label": "region",
        "severity": "warning",
    }


@dataclass
class SatelliteRegionDecommissioned:
    """Published when satellite decommissioning completes successfully."""

    satellite_id: str = ""
    tenant_id: str = ""
    region: str = ""
    account_id: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="SatelliteRegionDecommissioned", init=False)
    activity: ClassVar[dict] = {
        "action": "decommissioned",
        "resource_type": "satellite",
        "resource_id": "satellite_id",
        "resource_label": "region",
    }


@dataclass
class SatelliteLayerSyncFailed:
    """Published when layer sync fails for a satellite."""

    satellite_id: str = ""
    tenant_id: str = ""
    region: str = ""
    account_id: str = ""
    layer_name: str = ""
    error: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="SatelliteLayerSyncFailed", init=False)
    activity: ClassVar[dict] = {
        "action": "layer_sync_failed",
        "resource_type": "satellite",
        "resource_id": "satellite_id",
        "resource_label": "region",
        "severity": "warning",
    }


@dataclass
class SatelliteArtifactSyncFailed:
    """Published when artifact sync fails for a satellite."""

    satellite_id: str = ""
    tenant_id: str = ""
    region: str = ""
    account_id: str = ""
    error: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="SatelliteArtifactSyncFailed", init=False)
    activity: ClassVar[dict] = {
        "action": "artifact_sync_failed",
        "resource_type": "satellite",
        "resource_id": "satellite_id",
        "resource_label": "region",
        "severity": "warning",
    }


# ---------------------------------------------------------------------------
# Search Profile lifecycle (Config → Search boundary)
# ---------------------------------------------------------------------------
# Profiles are AUTHORED here (Config owns tenant settings) and EXECUTED by
# Search, which projects them into its own read model from these events rather
# than calling Config on the query path. The event carries the WHOLE profile, not
# just an id: an id-only event would force the consumer to call back, which is
# the cross-domain dependency the event exists to remove.


@dataclass
class SearchProfilePublished:
    """A profile passed the publish gate with every binding resolved."""

    tenant_id: str = ""
    profile_id: str = ""
    revision: int = 0
    status: str = "published"
    profile: dict = field(default_factory=dict)
    degradations: list = field(default_factory=list)
    performed_by: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="SearchProfilePublished", init=False)
    activity: ClassVar[dict] = {
        "action": "published",
        "resource_type": "search_profile",
        "resource_id": "profile_id",
        "actor_id": "performed_by",
    }


@dataclass
class SearchProfileDegraded:
    """Published, but an OPTIONAL binding was unavailable.

    Distinct detail-type from Published so a consumer can react differently — a
    degraded profile still serves queries, with the dropped features named.
    """

    tenant_id: str = ""
    profile_id: str = ""
    revision: int = 0
    status: str = "published_degraded"
    profile: dict = field(default_factory=dict)
    degradations: list = field(default_factory=list)
    performed_by: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="SearchProfileDegraded", init=False)
    activity: ClassVar[dict] = {
        "action": "degraded",
        "resource_type": "search_profile",
        "resource_id": "profile_id",
        "severity": "warning",
        "actor_id": "performed_by",
    }


@dataclass
class SearchProfileBlocked:
    """A REQUIRED binding was unavailable — the profile cannot serve queries.

    Still published as an event: Search needs to KNOW the profile exists and is
    unusable so resolution falls through to the tenant default instead of
    treating it as absent.
    """

    tenant_id: str = ""
    profile_id: str = ""
    revision: int = 0
    status: str = "blocked"
    profile: dict = field(default_factory=dict)
    degradations: list = field(default_factory=list)
    performed_by: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="SearchProfileBlocked", init=False)
    activity: ClassVar[dict] = {
        "action": "blocked",
        "resource_type": "search_profile",
        "resource_id": "profile_id",
        "severity": "warning",
        "actor_id": "performed_by",
    }


@dataclass
class SearchProfileArchived:
    """A profile was retired. Existing data keeps working; it stops being offered."""

    tenant_id: str = ""
    profile_id: str = ""
    revision: int = 0
    profile: dict = field(default_factory=dict)
    performed_by: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="SearchProfileArchived", init=False)
    activity: ClassVar[dict] = {
        "action": "archived",
        "resource_type": "search_profile",
        "resource_id": "profile_id",
        "actor_id": "performed_by",
    }


@dataclass
class SearchProfileDeleted:
    """A profile was removed; the consumer drops its projected copy."""

    tenant_id: str = ""
    profile_id: str = ""
    performed_by: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="SearchProfileDeleted", init=False)
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "search_profile",
        "resource_id": "profile_id",
        "actor_id": "performed_by",
    }


@dataclass
class SearchDefaultProfileChanged:
    """The tenant default moved to a different profile."""

    tenant_id: str = ""
    profile_id: str = ""
    performed_by: str = ""
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="SearchDefaultProfileChanged", init=False)
    activity: ClassVar[dict] = {
        "action": "changed",
        "resource_type": "default_search_profile",
        "resource_id": "profile_id",
        "actor_id": "performed_by",
    }


@dataclass
class ReleaseFlagChanged:
    """A platform admin changed a release flag (set it, or reset it to the catalog default).

    One event per key whose effective value or stored state changed. ``old_source`` and
    ``new_source`` are ``stored`` (an admin set a value) or ``default`` (the catalog default
    applies). Release flags are the same for every tenant, so ``tenant_id`` is ``default``.
    """

    key: str = ""
    old_value: bool = False
    new_value: bool = False
    old_source: str = "default"
    new_source: str = "default"
    actor: str = ""
    tenant_id: str = "default"
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="ReleaseFlagChanged", init=False)
    activity: ClassVar[dict] = {
        "action": "changed",
        "resource_type": "release_flag",
        "resource_id": "key",
        "resource_label": "key",
        "actor_id": "actor",
    }


@dataclass
class TenantDataErased:
    """Erasure ack for the tenant cascade delete.

    Published by the config tenant-erasure worker once the deleted tenant's rows in the
    config table (settings, search profiles, binding projections and the other rows) are gone. Audit's erasure verification waits for ``domain``.
    """

    tenant_id: str = ""
    domain: str = "config"
    items_deleted: int = 0
    erasure_contract_version: str = "1"
    #: The tenant is the aggregate: the erasure acks of one tenant stay in order.
    event_group_by: ClassVar[str | None] = "tenant_id"
    source: str = field(default="media-lake.config", init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
    }
