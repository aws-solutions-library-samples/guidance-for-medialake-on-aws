"""Who may do what to a collection's items — pure Python, no AWS imports.

The decision is :mod:`shared_utilities.collection_access` (design: Access). This module only
turns the stored core rows into the rows that function reads and asks it, so the item service
never learns how a collection is stored. A collection's rows come from an injected
:class:`CollectionReader`; the hierarchy and CRUD service (T3.4) supplies the real one.

Not found and not readable look the same (404): a caller never learns that a collection they
cannot see exists. A caller who can read but not write gets 403.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from domain.access import link_rows
from domain.errors import CollectionNotFoundError
from domain.models import Collection, Grant

from shared_utilities.collection_access import (
    Access,
    can_read,
    can_write_contents,
    effective_access,
)
from shared_utilities.exceptions import ForbiddenError


@dataclass(frozen=True)
class Caller:
    """The facts :func:`effective_access` needs about the person making the request."""

    user_id: str
    tenant_id: str
    is_tenant_admin: bool = False
    #: ``{team_id: role}`` for every team the caller belongs to (``owner``, ``admin``,
    #: ``member`` or ``viewer``).
    team_roles: dict[str, str] = field(default_factory=dict)
    #: A pipeline acting as itself (``domain.access.CALLER_SERVICE``): no person and no team.
    is_service: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "is_tenant_admin": self.is_tenant_admin,
            "team_roles": dict(self.team_roles),
            "is_service": self.is_service,
        }


class CollectionReader(Protocol):
    """Reads the core rows access decisions need. Implemented by the collections service."""

    def path_rows(self, collection_ids: list[str]) -> dict[str, list[Collection]]:
        """For each id that exists, the collection followed by its ancestors, nearest first.

        An id with no row is absent from the result. A path that is missing an ancestor is
        returned as far as it goes (the access function then fails closed).
        """
        ...

    def tenant_wide_allowed(self) -> bool:
        """The tenant setting that lets a tenant-wide grant count."""
        ...


def _grant_facts(grant: Grant) -> dict[str, str]:
    facts = {"level": grant.level.value}
    if grant.expires_at:
        facts["expiresAt"] = grant.expires_at
    return facts


def access_row(collection: Collection) -> dict[str, Any]:
    """The ``CollectionAccessChanged`` facts of one core row (the shape ``effective_access`` reads)."""
    tenant_grant = next(iter(collection.grants.tenant.values()), None)
    return {
        "id": collection.collection_id,
        "status": collection.status.value,
        "owner": {"kind": collection.owner.kind.value, "id": collection.owner.id},
        "parent_id": collection.parent_id,
        "inherit": collection.inherit,
        "grants": {
            "users": {k: _grant_facts(g) for k, g in collection.grants.users.items()},
            "teams": {k: _grant_facts(g) for k, g in collection.grants.teams.items()},
            "tenant": _grant_facts(tenant_grant) if tenant_grant is not None else {},
        },
        "tenant_id": collection.tenant_id,
    }


class ItemAccess:
    """Access decisions for the item routes."""

    def __init__(
        self,
        reader: CollectionReader,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._reader = reader
        self._now = now

    def resolve_many(
        self, caller: Caller, collection_ids: Iterable[str]
    ) -> dict[str, tuple[Collection, Access]]:
        """Each existing collection with the caller's access to it (a missing id is absent)."""
        unique = list(dict.fromkeys(collection_ids))
        if not unique:
            return {}
        paths = self._reader.path_rows(unique)
        wide = self._reader.tenant_wide_allowed()
        now = self._now()
        return {
            collection_id: (
                rows[0],
                effective_access(
                    caller.as_dict(),
                    link_rows([access_row(c) for c in rows]),
                    now,
                    tenant_wide_allowed=wide,
                ),
            )
            for collection_id, rows in paths.items()
            if rows
        }

    def decide(self, caller: Caller, collection_id: str) -> Access:
        found = self.resolve_many(caller, [collection_id]).get(collection_id)
        return found[1] if found else Access()

    def require_read(self, caller: Caller, collection_id: str) -> Access:
        access = self.decide(caller, collection_id)
        if not can_read(access):
            raise CollectionNotFoundError()
        return access

    def require_write_contents(self, caller: Caller, collection_id: str) -> Access:
        """Contributor or above. A reader who cannot write gets 403, a stranger 404."""
        access = self.decide(caller, collection_id)
        if not can_read(access):
            raise CollectionNotFoundError()
        if not can_write_contents(access):
            raise ForbiddenError("You may not change this collection's items")
        return access
