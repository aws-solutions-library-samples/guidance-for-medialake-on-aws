"""Partition model — tenancy is provenance, and the partition is the fact.

Every item in the templates catalog is keyed ``PK=TENANT#{tenantId}``. The
partition boundary is **provenance, not record kind**: what ships with the
codebase is ``SYSTEM``, what is authored inside a deployment is ``PLATFORM`` or
``TENANT#{t}``.

``TENANT#SYSTEM``
    Everything shipped in ``extensions/templates/`` — packages, standalone
    resources **and** the ``default-*`` pipeline templates. World-readable
    subject to availability;
    content is **service-write-only** (the IAM publish routes and the deploy
    seeder). No JWT caller writes catalog content here.
``TENANT#PLATFORM``
    Platform-scope content authored inside a deployment by that customer's own
    platform admin. Readable by every tenant in the deployment; written under
    ``templates:admin``.
``TENANT#{tenantId}``
    A tenant's own internal templates.

The partition is the **single encoding of ownership authority**. ``scope`` is
*derived* from it (:func:`scope_for_partition`) and is never independently
written — two fields encoding one fact is a drift class, and this one drifts in
the direction of a visibility bug.

Reserved ids are matched **case-insensitively**, so a real tenant can never be
provisioned as ``system``/``System``/``SYSTEM`` and collide with the shipped
library's partition.

"""

from __future__ import annotations

# The reserved ids are defined ONCE, in ``shared_utilities.reserved_tenants``, and
# re-exported here under their established public names. The runtime registry
# needs ``PLATFORM`` for deployment-wide model resources and a shared library must
# not import this domain to get it; a second copy would be free to drift.
from shared_utilities.reserved_tenants import (
    PLATFORM_TENANT_ID,
    RESERVED_TENANT_IDS,
    SYSTEM_TENANT_ID,
    is_reserved_tenant_id,
)

__all__ = [
    "PLATFORM_TENANT_ID",
    "RESERVED_TENANT_IDS",
    "SYSTEM_TENANT_ID",
    "TENANT_PK_PREFIX",
    "is_reserved_tenant_id",
    "is_service_write_only_partition",
    "scope_for_partition",
    "tenant_from_pk",
]

#: Bare partition-key prefix. ``runtime_registry.build_tenant_pk`` produces
#: ``TENANT#{id}`` with **no trailing ``#``**, which is why
#: ``tenant_guard.validate_tenant_pk`` (which requires the trailing ``#`` of a
#: composite key) cannot validate these keys and tests assert the prefix
#: explicitly instead.
TENANT_PK_PREFIX = "TENANT#"


def is_service_write_only_partition(tenant_id: str | None) -> bool:
    """Whether catalog *content* in this partition may only be service-written.

    True only for ``SYSTEM``. ``PLATFORM`` is deployment-authored content and is
    writable by a ``templates:admin`` JWT caller.
    """
    return (tenant_id or "").strip().upper() == SYSTEM_TENANT_ID


def scope_for_partition(owner_tenant_id: str | None) -> str:
    """Derive an internal template's ``scope`` from the partition that owns it.

    Both reserved partitions are readable across the deployment, so both derive
    ``"platform"``; the authority difference between them lives in the partition
    itself, not in ``scope``.
    """
    return "platform" if is_reserved_tenant_id(owner_tenant_id) else "tenant"


def tenant_from_pk(pk: str | None) -> str:
    """Extract the owning tenant id from a bare ``TENANT#{id}`` partition key.

    Returns ``""`` for anything that is not a tenant partition key, so a caller
    can distinguish "no owner recorded" from a real owner rather than inventing
    one.
    """
    if not pk or not pk.startswith(TENANT_PK_PREFIX):
        return ""
    return pk[len(TENANT_PK_PREFIX) :].split("#", 1)[0]
