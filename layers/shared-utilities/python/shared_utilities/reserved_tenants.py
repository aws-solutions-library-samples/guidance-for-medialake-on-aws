"""Reserved tenant identifiers — the ONE definition of ``SYSTEM`` and ``PLATFORM``.

Two partitions in this platform are owned by no real tenant:

``SYSTEM``
    Content shipped with the codebase (the templates library under
    ``extensions/templates/``). Service-write-only.
``PLATFORM``
    Content or resources owned by the DEPLOYMENT rather than any tenant —
    platform-scope templates, and every deployment-wide runtime resource such as
    the SageMaker models, endpoints and scaling targets the models service runs
    for all tenants (``PK = TENANT#PLATFORM`` in ``models-runtime``).

These used to live only in ``templates/domain/partitions.py``. The runtime
registry needs ``PLATFORM`` too, and a shared library must not import a service
domain to get it, so the definition lives here and the Templates domain
re-exports it. One definition means the two can never drift: a registry row
written under a sentinel the Templates domain spells differently would be a row
that no reserved-id check recognises.

Reserved ids are matched **case-insensitively**, so a real tenant can never be
provisioned as ``platform``/``Platform`` and collide with — or be able to address
— a reserved partition.
"""

from __future__ import annotations

__all__ = [
    "PLATFORM_TENANT_ID",
    "RESERVED_TENANT_IDS",
    "SYSTEM_TENANT_ID",
    "is_reserved_tenant_id",
]

#: Owner of everything shipped in ``extensions/templates/``.
SYSTEM_TENANT_ID = "SYSTEM"

#: Owner of deployment-wide content and runtime resources (no real tenant).
PLATFORM_TENANT_ID = "PLATFORM"

#: Ids no real tenant may ever hold, compared case-insensitively.
RESERVED_TENANT_IDS = frozenset({SYSTEM_TENANT_ID, PLATFORM_TENANT_ID})


def is_reserved_tenant_id(tenant_id: str | None) -> bool:
    """Whether ``tenant_id`` names a reserved partition, in any casing."""
    return (tenant_id or "").strip().upper() in RESERVED_TENANT_IDS
