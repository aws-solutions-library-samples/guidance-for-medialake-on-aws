"""Tenant domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field
from typing import ClassVar


@dataclass
class TenantCreated:
    """Published when a new tenant is created.

    Carries the first tenant admin's identity so the downstream
    provisioning worker can create that admin without a second call — closing
    the "never left without an administrator" window. The fields are
    additive; the only consumer is the permissions provisioning worker.
    """

    tenant_id: str = ""
    name: str = ""
    created_by: str = ""
    first_admin_email: str = ""
    first_admin_given_name: str = ""
    first_admin_family_name: str = ""
    #: Required by ``contracts/events/tenant-created.schema.json``. A tenant id is
    #: minted once (``tnt_<hex>``) and never reused, so a created tenant is generation 1.
    tenant_generation: int = 1
    source: str = field(default="media-lake.tenants", init=False)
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
    source: str = field(default="media-lake.tenants", init=False)
    detail_type: str = field(default="TenantUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "actor_id": "updated_by",
    }


@dataclass
class TenantDeleted:
    """Published when a tenant is permanently deleted."""

    tenant_id: str = ""
    deleted_by: str = ""
    source: str = field(default="media-lake.tenants", init=False)
    detail_type: str = field(default="TenantDeleted", init=False)
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
        "actor_id": "deleted_by",
    }


@dataclass
class TenantDeletionRequested:
    """The standardized cascade-erasure contract event.

    Published when an approved tenant cascade delete begins. Every domain that
    holds tenant-scoped data subscribes to this ``media-lake.tenants`` /
    ``TenantDeletionRequested`` event and erases its own partition
    (``TENANT#{tenant_id}#…``) — memberships/teams, owned
    resources (7.1), audit (8.5). The tenants domain erases the delegation-related data
    it owns directly (tenant CONFIG + delegation postures) before publishing.
    ``erasure_contract_version`` lets subscribers evolve their handler against a
    known contract; ``requested_by`` is the platform admin for the audit trail.
    """

    tenant_id: str = ""
    requested_by: str = ""
    erasure_contract_version: str = "1"
    #: Required by ``contracts/events/tenant-deletion-requested.schema.json``: the
    #: tenant being erased is the one its create made, generation 1.
    tenant_generation: int = 1
    source: str = field(default="media-lake.tenants", init=False)
    detail_type: str = field(default="TenantDeletionRequested", init=False)
    activity: ClassVar[None] = (
        None  # cross-domain erasure cascade contract (machine-to-machine fan-out); TenantDeleted is the user-visible record of the same act
    )


@dataclass
class TenantDataErased:
    """Erasure-completion ack of the Tenants service itself (``domain="tenants"``).

    The Tenants service erases its data (tenant record and delegation postures) in the delete
    request, before it publishes ``TenantDeletionRequested``, so it acknowledges at once. Audit's
    verification expects this ack; without it no tenant erasure could ever be verified.
    """

    tenant_id: str = ""
    domain: str = "tenants"
    postures_deleted: int = 0
    erasure_contract_version: str = "1"
    source: str = field(default="media-lake.tenants", init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
    }


@dataclass
class TenantDeactivated:
    """Published when a tenant is deactivated."""

    tenant_id: str = ""
    deactivated_by: str = ""
    source: str = field(default="media-lake.tenants", init=False)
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
    source: str = field(default="media-lake.tenants", init=False)
    detail_type: str = field(default="TenantReactivated", init=False)
    activity: ClassVar[dict] = {
        "action": "reactivated",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "actor_id": "reactivated_by",
    }


@dataclass
class TenantSuspended:
    """Published when a tenant is suspended.

    Suspension is a distinct, more severe state than deactivation: like inactive
    it revokes members' access on their next token refresh (``pre_token_gen``
    treats both ``suspended`` and ``inactive`` as revoking), but it is set by an
    explicit admin suspend action and is reversible via reactivate.
    """

    tenant_id: str = ""
    suspended_by: str = ""
    source: str = field(default="media-lake.tenants", init=False)
    detail_type: str = field(default="TenantSuspended", init=False)
    activity: ClassVar[dict] = {
        "action": "suspended",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "actor_id": "suspended_by",
    }


@dataclass
class MemberAdded:
    """Published when a member is added to a tenant."""

    tenant_id: str = ""
    user_id: str = ""
    role: str = ""
    added_by: str = ""
    source: str = field(default="media-lake.tenants", init=False)
    detail_type: str = field(default="MemberAdded", init=False)
    activity: ClassVar[dict] = {
        "action": "added",
        "resource_type": "member",
        "resource_id": "user_id",
        "actor_id": "added_by",
    }


@dataclass
class MemberSuspended:
    """Published when a membership is suspended (access to the tenant paused)."""

    tenant_id: str = ""
    user_id: str = ""
    suspended_by: str = ""
    source: str = field(default="media-lake.tenants", init=False)
    detail_type: str = field(default="MemberSuspended", init=False)
    activity: ClassVar[dict] = {
        "action": "suspended",
        "resource_type": "member",
        "resource_id": "user_id",
        "actor_id": "suspended_by",
    }


@dataclass
class MemberReactivated:
    """Published when a suspended membership is reactivated."""

    tenant_id: str = ""
    user_id: str = ""
    reactivated_by: str = ""
    source: str = field(default="media-lake.tenants", init=False)
    detail_type: str = field(default="MemberReactivated", init=False)
    activity: ClassVar[dict] = {
        "action": "reactivated",
        "resource_type": "member",
        "resource_id": "user_id",
        "actor_id": "reactivated_by",
    }


@dataclass
class MemberRemoved:
    """Published when a member is removed from a tenant."""

    tenant_id: str = ""
    user_id: str = ""
    removed_by: str = ""
    source: str = field(default="media-lake.tenants", init=False)
    detail_type: str = field(default="MemberRemoved", init=False)
    activity: ClassVar[dict] = {
        "action": "removed",
        "resource_type": "member",
        "resource_id": "user_id",
        "actor_id": "removed_by",
    }


@dataclass
class MemberRoleUpdated:
    """Published when a member's role is changed."""

    tenant_id: str = ""
    user_id: str = ""
    previous_role: str = ""
    new_role: str = ""
    changed_by: str = ""
    source: str = field(default="media-lake.tenants", init=False)
    detail_type: str = field(default="MemberRoleUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "member_role",
        "resource_id": "user_id",
        "actor_id": "changed_by",
    }


@dataclass
class TenantActivated:
    """Published once when a provisioning tenant becomes active.

    The tenant's per-tenant content indexes (assets, entities, vectors) have each been
    reconciled at least once, so writes for it land in an index instead of being parked.
    ``provisioning_done`` lists the steps that completed.
    """

    tenant_id: str = ""
    provisioning_done: list[str] = field(default_factory=list)
    source: str = field(default="media-lake.tenants", init=False)
    detail_type: str = field(default="TenantActivated", init=False)
    activity: ClassVar[dict] = {
        "action": "activated",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
    }
