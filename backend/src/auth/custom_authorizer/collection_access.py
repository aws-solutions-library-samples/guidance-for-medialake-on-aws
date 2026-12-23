"""Collection access: one pure function that decides what a caller may do.

The canonical source. The custom authorizer is bundled with ``Code.from_asset()`` and
cannot import this layer, so ``backend/src/auth/custom_authorizer/collection_access.py``
is a byte-identical copy. ``backend/tests/guardrails/test_collection_access_copy_in_sync.py``
fails on any drift, and both copies run the one fixture file
``contracts/auth/collection-access.cases.json``.

This module has no imports outside the standard library and does no I/O. The caller
supplies the rows; the module never reads a table.

Decision rule (design.md, "Access")::

    effective(caller, collection):
        if caller is tenant admin: admin, may delete
        if caller owns the collection (user, or member of the owning team): level by role
        levels = []
        for node in [collection] + ancestors while ``inherit`` holds:
            for each active grant on node that matches the caller:
                levels.append(grant.level)
        return max(levels) or none

Rules:

* Levels order ``none < viewer < contributor < editor < admin < owner``.
* Walking up stops at a collection whose ``inherit`` is false. That collection's own
  grants still count; its ancestors' do not. A child can raise access, never lower it.
* A grant is active when ``expiresAt`` is empty or in the future. An unparseable value
  is expired.
* The tenant-wide grant is capped at ``editor`` and counts only when the tenant setting
  ``tenant_wide_allowed`` is true.
* Owner level by team role: ``owner`` and ``admin`` give ``admin`` and may delete;
  ``member`` gives ``editor``; ``viewer`` gives ``viewer``. A user owner has ``owner``.
* A tenant admin has ``admin`` and may delete.
* Delete and ownership transfer need the owner, the owning team's owner or admin, or a
  tenant admin. A granted ``admin`` can do neither.
* A collection that is deleted, or has a deleted ancestor, is not found for anyone except
  a caller who may delete it (so it can be recovered). A purged or unknown status is not
  found for anyone.
* A row flagged ``path_rewrite_blocked`` anywhere on the path is not found, except for a
  tenant admin (its stored path is stale, so nothing derived from it can be trusted).
* The rows must form a path: ``rows_on_path[0]`` is the collection and each following row
  is the previous row's parent. A path that is missing a row it needs is not found, except
  for a tenant admin. Fail closed.

Row shape (the ``CollectionAccessChanged`` facts, one per collection)::

    {"id": str, "status": "active" | "deleted" | "purged",
     "owner": {"kind": "user" | "team" | "tenant", "id": str},
     "parent_id": str | None, "inherit": bool,
     "grants": {"users": {user_id: {"level": str, "expiresAt": str?}},
                "teams": {team_id: {...}}, "tenant": {"level": str, "expiresAt": str?} | {}},
     "tenant_id": str?, "path_rewrite_blocked": bool?}

Caller shape: ``{"user_id", "tenant_id", "is_tenant_admin", "team_roles": {team_id: role}}``.
``is_service`` (optional, default false) marks a service acting as itself, with no person and
no team behind the call (a pipeline run nobody started and with no run-as). It needs no
``user_id``. It holds ``SERVICE_PUBLIC_LEVEL`` on a collection shared with everyone and nothing
on any other.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import IntEnum
from typing import Any

__all__ = [
    "SERVICE_PUBLIC_CAN_DELETE",
    "SERVICE_PUBLIC_LEVEL",
    "Access",
    "Level",
    "can_delete",
    "can_edit",
    "can_read",
    "can_share",
    "can_transfer",
    "can_write_contents",
    "effective_access",
    "effective_level",
]


class Level(IntEnum):
    """Access levels in ascending order. Compare with ``>=``."""

    NONE = 0
    VIEWER = 1
    CONTRIBUTOR = 2
    EDITOR = 3
    ADMIN = 4
    OWNER = 5


#: Levels a grant may carry. ``owner`` is never granted.
_GRANTABLE: dict[str, Level] = {
    "viewer": Level.VIEWER,
    "contributor": Level.CONTRIBUTOR,
    "editor": Level.EDITOR,
    "admin": Level.ADMIN,
}

#: Team role to the level it gives on a collection the team owns.
_TEAM_OWNER_LEVEL: dict[str, Level] = {
    "owner": Level.ADMIN,
    "admin": Level.ADMIN,
    "member": Level.EDITOR,
    "viewer": Level.VIEWER,
}

#: Team roles of the owning team that may delete and transfer.
_TEAM_DELETE_ROLES = frozenset({"owner", "admin"})

#: The tenant-wide grant never confers more than this.
TENANT_WIDE_MAX = Level.EDITOR

#: What a pipeline acting as ITSELF (a service caller with no actor) holds on a collection
#: that is shared with everyone in the tenant, whatever level that share carries. This is
#: one policy in one place so it can change without touching the decision below: raise the
#: level, or set the delete right to ``False``, and every caller of this module follows.
#: A collection that is not shared with everyone stays not-found for such a caller.
SERVICE_PUBLIC_LEVEL = Level.EDITOR
SERVICE_PUBLIC_CAN_DELETE = True

#: Stands in for a user id when the caller is a service acting as itself, so the
#: empty-user-id rule below does not hide a public collection from it. It can match no
#: owner and no per-user grant, because ids are never this string.
_SERVICE_ACTOR = "\x00service"


@dataclass(frozen=True)
class Access:
    """The decision for one caller on one collection.

    ``level`` is ``Level.NONE`` when the collection is not found for the caller.
    ``can_delete`` is true for the owner, the owning team's owner or admin, and a tenant
    admin. ``deleted`` is true when the collection or an ancestor is deleted; it can
    only be true when ``can_delete`` is true (nobody else sees a deleted collection).
    ``source_id`` is the id of the collection whose grant gave ``level`` (the collection
    itself or an ancestor), or ``None`` when the level comes from ownership or the
    tenant admin role.
    """

    level: Level = Level.NONE
    can_delete: bool = False
    deleted: bool = False
    source_id: str | None = None


_NOT_FOUND = Access()


def _parse_time(value: Any) -> datetime | None:
    """Parse an ISO 8601 timestamp; ``None`` when it is not one."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _grant_level(grant: Any, now: datetime) -> Level:
    """The level an active grant confers, or ``Level.NONE``.

    An expired grant, an unparseable expiry, an unknown level or a malformed grant
    confers nothing. The expiry is parsed, never string-compared: ``"not-a-date"``
    sorts after any real timestamp and would otherwise fail open.
    """
    if not isinstance(grant, dict):
        return Level.NONE
    level = _GRANTABLE.get(str(grant.get("level") or "").lower(), Level.NONE)
    if level == Level.NONE:
        return Level.NONE
    expires_at = grant.get("expiresAt")
    if expires_at:
        expiry = _parse_time(expires_at)
        if expiry is None or expiry <= now:
            return Level.NONE
    return level


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _role(team_roles: Any, team_id: str) -> str:
    if not isinstance(team_roles, dict) or not team_id:
        return ""
    role = team_roles.get(team_id)
    return role.lower() if isinstance(role, str) else ""


def _row_status(row: Any) -> str:
    return str(row.get("status") or "").lower() if isinstance(row, dict) else ""


def _owner_access(caller: dict[str, Any], owner: Any) -> tuple[Level, bool]:
    """Level and delete right the caller holds through owning the collection."""
    if not isinstance(owner, dict):
        return Level.NONE, False
    kind, owner_id = owner.get("kind"), _text(owner.get("id"))
    if not owner_id:
        return Level.NONE, False
    if kind == "user":
        return (
            (Level.OWNER, True) if owner_id == _text(caller.get("user_id")) else (Level.NONE, False)
        )
    if kind == "team":
        role = _role(caller.get("team_roles"), owner_id)
        return _TEAM_OWNER_LEVEL.get(role, Level.NONE), role in _TEAM_DELETE_ROLES
    # A tenant-owned (orphaned) collection has no owner caller. Tenant admins act on it.
    return Level.NONE, False


def effective_access(
    caller: dict[str, Any],
    rows_on_path: list[dict[str, Any]],
    now: datetime,
    *,
    tenant_wide_allowed: bool = False,
) -> Access:
    """Decide what ``caller`` may do on ``rows_on_path[0]``.

    ``rows_on_path`` is the collection's row followed by its ancestors, nearest first.
    ``tenant_wide_allowed`` is the tenant setting; a tenant-wide grant counts only when
    it is true. ``now`` is the reference time for grant expiry.
    """
    if not isinstance(rows_on_path, list) or not rows_on_path or not isinstance(caller, dict):
        return _NOT_FOUND
    # A service acting as itself: no person and no team stands behind the call. Whoever
    # builds the caller sets ``is_service`` only then, never beside a real actor.
    service = caller.get("is_service") is True
    user_id = _text(caller.get("user_id")) or (_SERVICE_ACTOR if service else "")
    tenant_id = _text(caller.get("tenant_id"))
    first = rows_on_path[0]
    if not user_id or not tenant_id or not isinstance(first, dict):
        return _NOT_FOUND
    now = _as_utc(now)

    # Tenant isolation. A row that names a different tenant is never visible.
    for row in rows_on_path:
        if isinstance(row, dict) and row.get("tenant_id") not in (None, "", tenant_id):
            return _NOT_FOUND

    is_tenant_admin = caller.get("is_tenant_admin") is True

    # Walk the inheritance chain. Stops at a collection whose inherit is false.
    nodes: list[dict[str, Any]] = []
    chain_complete = True
    index = 0
    while True:
        row = rows_on_path[index]
        if not isinstance(row, dict) or not _text(row.get("id")):
            chain_complete = False
            break
        nodes.append(row)
        if row.get("inherit") is not True:
            break
        parent_id = row.get("parent_id")
        if not parent_id:
            break
        index += 1
        if index >= len(rows_on_path):
            chain_complete = False
            break
        nxt = rows_on_path[index]
        if not isinstance(nxt, dict) or nxt.get("id") != parent_id:
            chain_complete = False
            break

    # Deletion applies through the whole path, whether or not access inherits.
    statuses = [_row_status(row) for row in rows_on_path]
    if any(s not in ("active", "deleted") for s in statuses):
        return _NOT_FOUND  # purged, or a status this module does not know
    deleted = "deleted" in statuses

    owner_level, owner_can_delete = _owner_access(caller, first.get("owner"))
    level = owner_level
    can_delete = owner_can_delete
    source_id: str | None = None
    if is_tenant_admin:
        level = max(level, Level.ADMIN)
        can_delete = True

    if not chain_complete and not is_tenant_admin:
        return _NOT_FOUND

    # A row the path rewrite could not move (the new path would pass the safety depth) still
    # holds its OLD path, so the chain read for it is not the one the hierarchy has. Treated like
    # an incomplete chain: not found, except for a tenant admin who must be able to repair it.
    if not is_tenant_admin and any(
        isinstance(row, dict) and row.get("path_rewrite_blocked") is True for row in rows_on_path
    ):
        return _NOT_FOUND

    team_ids = [t for t in (caller.get("team_roles") or {}) if isinstance(t, str)]
    for node in nodes:
        grants = node.get("grants")
        if not isinstance(grants, dict):
            continue
        users = grants.get("users")
        teams = grants.get("teams")
        held: list[Level] = []
        if isinstance(users, dict):
            held.append(_grant_level(users.get(user_id), now))
        if isinstance(teams, dict):
            held.extend(_grant_level(teams.get(team_id), now) for team_id in team_ids)
        tenant_grant = grants.get("tenant")
        if tenant_wide_allowed is True and isinstance(tenant_grant, dict):
            held.append(min(_grant_level(tenant_grant, now), TENANT_WIDE_MAX))
        best = max(held, default=Level.NONE)
        # Shared with everyone, at any level: a pipeline acting as itself may use it as the
        # service policy says (see ``SERVICE_PUBLIC_LEVEL``).
        if (
            service
            and tenant_wide_allowed is True
            and isinstance(tenant_grant, dict)
            and _grant_level(tenant_grant, now) > Level.NONE
        ):
            best = max(best, SERVICE_PUBLIC_LEVEL)
            can_delete = can_delete or SERVICE_PUBLIC_CAN_DELETE
        if best > level:
            level, source_id = best, _text(node.get("id")) or None

    if level == Level.NONE:
        return _NOT_FOUND
    if deleted:
        # Only a caller who may delete sees a deleted collection, to recover it.
        if not can_delete:
            return _NOT_FOUND
        return Access(level=level, can_delete=True, deleted=True, source_id=source_id)
    return Access(level=level, can_delete=can_delete, source_id=source_id)


def effective_level(
    caller: dict[str, Any],
    rows_on_path: list[dict[str, Any]],
    now: datetime,
    *,
    tenant_wide_allowed: bool = False,
) -> Level:
    """The caller's level on the collection; ``Level.NONE`` means not found."""
    return effective_access(
        caller, rows_on_path, now, tenant_wide_allowed=tenant_wide_allowed
    ).level


def _at_least(access: Access, level: Level) -> bool:
    # A deleted collection is visible only for recovery, which needs ``can_delete``.
    return not access.deleted and access.level >= level


def can_read(access: Access) -> bool:
    """View the collection."""
    return _at_least(access, Level.VIEWER)


def can_write_contents(access: Access) -> bool:
    """Add and remove items."""
    return _at_least(access, Level.CONTRIBUTOR)


def can_edit(access: Access) -> bool:
    """Edit metadata and manage rules."""
    return _at_least(access, Level.EDITOR)


def can_share(access: Access) -> bool:
    """Manage grants."""
    return _at_least(access, Level.ADMIN)


def can_delete(access: Access) -> bool:
    """Delete, and recover or purge a deleted collection. Never from a grant."""
    return access.can_delete


def can_transfer(access: Access) -> bool:
    """Transfer ownership. Follows the same narrow rule as delete, but not when deleted."""
    return access.can_delete and not access.deleted
