"""Connectors domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field
from typing import ClassVar


@dataclass
class ConnectorCreated:
    """Published when a new connector is created."""

    connector_id: str = ""
    tenant_id: str = ""
    connector_type: str = ""
    created_by: str = ""
    source: str = field(default="media-lake.connectors", init=False)
    detail_type: str = field(default="ConnectorCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "connector",
        "resource_id": "connector_id",
        "actor_id": "created_by",
    }


@dataclass
class ConnectorUpdated:
    """Published when connector configuration changes."""

    connector_id: str = ""
    tenant_id: str = ""
    updated_fields: list[str] = field(default_factory=list)
    updated_by: str = ""
    source: str = field(default="media-lake.connectors", init=False)
    detail_type: str = field(default="ConnectorUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "connector",
        "resource_id": "connector_id",
        "actor_id": "updated_by",
    }


@dataclass
class ConnectorDeleted:
    """Published when a connector is deleted."""

    connector_id: str = ""
    tenant_id: str = ""
    deleted_by: str = ""
    source: str = field(default="media-lake.connectors", init=False)
    detail_type: str = field(default="ConnectorDeleted", init=False)
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "connector",
        "resource_id": "connector_id",
        "actor_id": "deleted_by",
    }


@dataclass
class ConnectorHealthChanged:
    """Published on a connector health-state transition (healthy<->degraded<->error).

    Drives the health display + alarming. Recorded with a timestamp + reason on transition so
    the read endpoint (same compute_health engine) agrees with this write path.
    """

    connector_id: str = ""
    tenant_id: str = ""
    previous_status: str = ""
    new_status: str = ""
    reason: str = ""
    changed_at: str = ""
    source: str = field(default="media-lake.connectors", init=False)
    detail_type: str = field(default="ConnectorHealthChanged", init=False)
    activity: ClassVar[dict] = {
        "action": "health_changed",
        "resource_type": "connector",
        "resource_id": "connector_id",
        "severity": "warning",
    }


@dataclass
class ConnectorSyncStarted:
    """Published when a sync job starts."""

    connector_id: str = ""
    tenant_id: str = ""
    sync_id: str = ""
    initiated_by: str = ""
    source: str = field(default="media-lake.connectors", init=False)
    detail_type: str = field(default="ConnectorSyncStarted", init=False)
    activity: ClassVar[dict] = {
        "action": "sync_started",
        "resource_type": "connector",
        "resource_id": "connector_id",
        "actor_id": "initiated_by",
    }


@dataclass
class ConnectorSyncCompleted:
    """Published when a sync job completes successfully."""

    connector_id: str = ""
    tenant_id: str = ""
    sync_id: str = ""
    items_synced: int = 0
    source: str = field(default="media-lake.connectors", init=False)
    detail_type: str = field(default="ConnectorSyncCompleted", init=False)
    activity: ClassVar[dict] = {
        "action": "sync_completed",
        "resource_type": "connector",
        "resource_id": "connector_id",
    }


@dataclass
class ConnectorSyncFailed:
    """Published when a sync job fails."""

    connector_id: str = ""
    tenant_id: str = ""
    sync_id: str = ""
    error: str = ""
    source: str = field(default="media-lake.connectors", init=False)
    detail_type: str = field(default="ConnectorSyncFailed", init=False)
    activity: ClassVar[dict] = {
        "action": "sync_failed",
        "resource_type": "connector",
        "resource_id": "connector_id",
        "severity": "warning",
    }


@dataclass
class ConnectorSyncCancelled:
    """Published when a sync job is cancelled by a user."""

    connector_id: str = ""
    tenant_id: str = ""
    sync_id: str = ""
    cancelled_by: str = ""
    source: str = field(default="media-lake.connectors", init=False)
    detail_type: str = field(default="ConnectorSyncCancelled", init=False)
    activity: ClassVar[dict] = {
        "action": "sync_cancelled",
        "resource_type": "connector",
        "resource_id": "connector_id",
        "actor_id": "cancelled_by",
    }


@dataclass
class TenantDataErased:
    """Erasure ack for the tenant cascade delete.

    Published by the connectors tenant-erasure worker once every connector of the deleted
    tenant has had its runtime resources torn down (queues, role, event source mappings,
    rules, schedules, worker function) and its rows in the connectors table are gone.
    Audit's erasure verification waits for ``domain``. The customer's own buckets and
    objects are never touched.
    """

    tenant_id: str = ""
    domain: str = "connectors"
    connectors_torn_down: int = 0
    items_deleted: int = 0
    erasure_contract_version: str = "1"
    #: The tenant is the aggregate: the erasure acks of one tenant stay in order.
    event_group_by: ClassVar[str | None] = "tenant_id"
    source: str = field(default="media-lake.connectors", init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
    }
