"""The templates permission vocabulary — canonical in one place.

Nine permissions, closed. The set exists here rather than being implied by
whatever strings the route table happens to contain, so a later epic adding a
route extends *this* vocabulary and the route-permission table rather than
inventing a tenth spelling that nothing enforces.

``publish`` and ``deprecate`` are **service-principal capabilities**: the external
publish routes are IAM-only (``rbac.require_iam``), and a JWT caller holding
``templates:publish`` still cannot reach them. They are named here because the
capability has to exist to be granted to the publishing service at all — an
unnamed capability cannot be audited or revoked.

"""

from __future__ import annotations

from enum import StrEnum

__all__ = [
    "IAM_ONLY_PERMISSIONS",
    "TEMPLATES_PERMISSIONS",
    "TemplatePermission",
    "is_templates_permission",
]


class TemplatePermission(StrEnum):
    """Every templates permission. Adding one is a deliberate single-file change."""

    LIST = "templates:list"
    READ = "templates:read"
    IMPORT = "templates:import"
    CREATE = "templates:create"
    UPDATE = "templates:update"
    DELETE = "templates:delete"
    PUBLISH = "templates:publish"
    DEPRECATE = "templates:deprecate"
    ADMIN = "templates:admin"


TEMPLATES_PERMISSIONS: frozenset[str] = frozenset(p.value for p in TemplatePermission)

#: Capabilities that only a service principal may exercise. A JWT caller holding
#: one is still refused at the route by ``rbac.require_iam``.
IAM_ONLY_PERMISSIONS: frozenset[str] = frozenset(
    {TemplatePermission.PUBLISH.value, TemplatePermission.DEPRECATE.value}
)


def is_templates_permission(value: str) -> bool:
    """Whether ``value`` is part of the closed templates vocabulary."""
    return value in TEMPLATES_PERMISSIONS
