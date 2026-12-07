"""Tenants service constants — the cross-domain event contract.

The tenants domain publishes lifecycle events other domains subscribe to (permissions
provisions a new tenant's permission sets; entities provisions its default face index
and maintains a lifecycle projection). The strings live here so a subscriber's
EventBridge pattern and the publisher's dataclass cannot drift apart silently — a
misspelled detail-type is a rule that never fires, and nothing errors.

Mirrors ``backend/src/tenants/domain/events.py``; ``PermissionsService`` keeps aliases
to the two entries it already exposed.
"""

from __future__ import annotations


class Tenants:
    """Tenants domain — EventBridge contract."""

    #: EventBridge source of every tenants-domain event.
    EVENT_SOURCE = "media-lake.tenants"

    #: Lifecycle detail-types. A subscriber that maintains a projection of tenant
    #: status subscribes to all of them; a subscriber that seeds a new tenant needs
    #: only ``TENANT_CREATED`` (and ``TENANT_REACTIVATED`` if it seeds on reactivation).
    TENANT_CREATED = "TenantCreated"
    TENANT_UPDATED = "TenantUpdated"
    TENANT_DEACTIVATED = "TenantDeactivated"
    TENANT_REACTIVATED = "TenantReactivated"
    TENANT_SUSPENDED = "TenantSuspended"
    TENANT_DELETED = "TenantDeleted"

    #: The cascade-erasure request. Domains holding tenant-scoped data
    #: subscribe, erase, and ack with ``TenantDataErased``.
    TENANT_DELETION_REQUESTED = "TenantDeletionRequested"

    #: The set a status projection subscribes to (everything that changes status).
    LIFECYCLE_DETAIL_TYPES: tuple[str, ...] = (
        TENANT_CREATED,
        TENANT_DEACTIVATED,
        TENANT_REACTIVATED,
        TENANT_SUSPENDED,
        TENANT_DELETED,
    )

    #: Lifecycle statuses, mirroring ``tenants.domain.models.TenantStatus``.
    STATUS_ACTIVE = "active"
    STATUS_INACTIVE = "inactive"
    STATUS_SUSPENDED = "suspended"
    STATUS_DELETED = "deleted"
