"""Collections' record-level access check — pure Python, no AWS imports.

One decision rule exists, in ``shared_utilities.collection_access`` (the specification Auth's
copy is tested against). This module only adapts Collections' own rows to the row shape that
rule reads, and builds the :class:`Caller` from the request.

Collections never trusts index data here: every row it decides over was read from the table.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from aws_lambda_powertools import Logger
from domain.models import Collection, Grant
from domain.ports import TeamRoles

from shared_utilities.collection_access import (
    Access,
    Level,
    can_delete,
    can_edit,
    can_read,
    can_share,
    can_transfer,
    can_write_contents,
    effective_access,
)

logger = Logger(child=True)

__all__ = [
    "CALLER_SERVICE",
    "CALLER_TEAM",
    "CALLER_USER",
    "Access",
    "Caller",
    "Level",
    "access_row",
    "access_rows",
    "build_chain",
    "can_delete",
    "can_edit",
    "can_read",
    "can_share",
    "can_transfer",
    "can_write_contents",
    "caller_from_context",
    "decide",
    "link_rows",
    "resolve_team_roles",
    "visible",
]

#: Permission that makes a caller a tenant admin of Collections (``*:*`` and
#: ``collections:*`` satisfy it through the shared matcher).
TENANT_ADMIN_PERMISSION = "collections:admin"

#: Role of a team the Teams service could not resolve. Failing to ``member`` never raises a
#: caller's level: ``owner`` and ``admin`` are the only roles that delete or transfer, and
#: ``member`` is the role every team in the ``custom:teams`` claim has at least.
DEFAULT_TEAM_ROLE = "member"

#: Roles the access rule knows. Any other value from a role source is treated as ``member``.
TEAM_ROLES = frozenset({"owner", "admin", "member", "viewer"})

#: The kinds of caller (``Caller.kind``), which are the authorizer's ``actorKind`` values.
CALLER_USER = "user"
CALLER_TEAM = "team"
CALLER_SERVICE = "service"

#: The role a pipeline's run-as team acts with: an editor of what the team owns, and never
#: able to delete or transfer through the team (that needs a team owner or admin).
RUN_AS_TEAM_ROLE = "member"


@dataclass(frozen=True)
class Caller:
    """Who is asking, in the shape the access rule reads."""

    user_id: str
    tenant_id: str
    is_tenant_admin: bool = False
    team_roles: Mapping[str, str] = field(default_factory=dict)
    #: ``user``: a person (the default, and a pipeline acting as the person who started the
    #: run or as its run-as user). ``team``: a pipeline acting as its run-as team.
    #: ``service``: a pipeline acting as itself. See :func:`caller_from_context`.
    kind: str = CALLER_USER

    @property
    def team_ids(self) -> frozenset[str]:
        return frozenset(self.team_roles)

    @property
    def acting_team_id(self) -> str | None:
        """The team a ``team`` caller acts as; ``None`` for every other caller."""
        return next(iter(self.team_roles), None) if self.kind == CALLER_TEAM else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "is_tenant_admin": self.is_tenant_admin,
            "team_roles": dict(self.team_roles),
            "is_service": self.kind == CALLER_SERVICE,
        }


def resolve_team_roles(
    port: TeamRoles | None, tenant_id: str, user_id: str, team_ids: Sequence[str]
) -> dict[str, str]:
    """The caller's role in each of ``team_ids``, failing closed to ``member``.

    ``port`` may be ``None`` (no role source). A failure of the port, a team it does not name
    and a role it does not know all give ``member``, never a higher role.
    """
    roles = dict.fromkeys((t for t in team_ids if isinstance(t, str) and t), DEFAULT_TEAM_ROLE)
    if not roles or port is None or not user_id:
        return roles
    try:
        found = port.roles(tenant_id, user_id, list(roles))
    except Exception:  # noqa: BLE001 - a role lookup that fails must never raise a level
        logger.warning("Team role lookup failed; treating every team as member")
        return roles
    for team_id, role in dict(found or {}).items():
        if team_id in roles and isinstance(role, str) and role.lower() in TEAM_ROLES:
            roles[team_id] = role.lower()
    return roles


def _pipeline_caller(ctx: Any, tenant_id: str, user_id: str, teams: list[str]) -> Caller | None:
    """The caller of a pipeline node acting as a team or as itself; ``None`` otherwise.

    The custom authorizer says which it is (``ctx.actor_kind``), and only for a service
    principal with no person behind the call. Neither is ever a tenant admin, whatever
    permissions the call carries.

    - ``service``: the pipeline itself. Its id names no user, so it owns nothing a person
      made and no grant names it; the access rule opens collections shared with everyone.
    - ``team``: the pipeline's run-as team, acting as a ``member`` of exactly that team. A
      call that does not name exactly one team is given an empty id, which every use case
      refuses.
    """
    kind = getattr(ctx, "actor_kind", "") or ""
    if user_id or getattr(ctx, "principal_type", "user") != "service":
        return None
    if kind == CALLER_SERVICE:
        principal = getattr(ctx, "principal_id", "") or "pipeline"
        return Caller(user_id=f"service:{principal}", tenant_id=tenant_id, kind=CALLER_SERVICE)
    if kind == CALLER_TEAM:
        if len(teams) != 1:
            return Caller(user_id="", tenant_id=tenant_id, kind=CALLER_TEAM)
        return Caller(
            user_id=f"team:{teams[0]}",
            tenant_id=tenant_id,
            team_roles={teams[0]: RUN_AS_TEAM_ROLE},
            kind=CALLER_TEAM,
        )
    return None


def caller_from_context(ctx: Any, team_roles: TeamRoles | None = None) -> Caller:
    """The :class:`Caller` of a request context.

    Tenant admin comes from the ``collections:admin`` permission. Team ids come from the
    ``custom:teams`` claim (``ctx.teams``). Each team's role comes from ``team_roles`` (the Teams
    service) and is ``member`` when it cannot be resolved (see :func:`resolve_team_roles`).
    """
    has_permission = getattr(ctx, "has_permission", None)
    is_admin = bool(has_permission(TENANT_ADMIN_PERMISSION)) if callable(has_permission) else False
    teams = [t for t in (getattr(ctx, "teams", None) or []) if isinstance(t, str) and t]
    tenant_id = getattr(ctx, "tenant_id", "") or ""
    user_id = getattr(ctx, "user_id", "") or ""
    pipeline_caller = _pipeline_caller(ctx, tenant_id, user_id, teams)
    if pipeline_caller is not None:
        return pipeline_caller
    return Caller(
        user_id=user_id,
        tenant_id=tenant_id,
        is_tenant_admin=is_admin,
        team_roles=resolve_team_roles(team_roles, tenant_id, user_id, teams),
    )


def _grant_fact(grant: Grant) -> dict[str, Any]:
    fact: dict[str, Any] = {"level": grant.level.value}
    if grant.expires_at:
        fact["expiresAt"] = grant.expires_at
    return fact


def access_row(collection: Collection) -> dict[str, Any]:
    """The facts of one collection, as the access rule reads them.

    The tenant-wide grant is a single grant on the wire; the table keeps a map. At most one
    entry exists by design, and the highest level wins if there is ever more than one.
    """
    tenant_grants = sorted(
        collection.grants.tenant.values(), key=lambda g: _level_rank(g), reverse=True
    )
    return {
        "id": collection.collection_id,
        "tenant_id": collection.tenant_id,
        "status": collection.status.value,
        "owner": {"kind": collection.owner.kind.value, "id": collection.owner.id},
        "parent_id": collection.parent_id,
        "inherit": collection.inherit,
        "path_rewrite_blocked": collection.path_rewrite_blocked is True,
        "grants": {
            "users": {k: _grant_fact(g) for k, g in collection.grants.users.items()},
            "teams": {k: _grant_fact(g) for k, g in collection.grants.teams.items()},
            "tenant": _grant_fact(tenant_grants[0]) if tenant_grants else {},
        },
    }


_GRANT_ORDER = ("viewer", "contributor", "editor", "admin")


def _level_rank(grant: Grant) -> int:
    return _GRANT_ORDER.index(grant.level.value)


def build_chain(collection: Collection, rows: Mapping[str, Collection]) -> list[Collection]:
    """``collection``'s ancestors, nearest first, from the ``path`` it stores.

    A descendant of a moved collection keeps its old ``path`` until the path rewrite reaches
    it, and until then access is evaluated against that old path: the old ancestors are read,
    and :func:`access_rows` links them in the stored order. Following ``parent_id`` instead
    would reach the moved collection's new parent, which the stored path does not name, and an
    ancestor chain that ends there fails closed for a caller who may read the descendant.

    Stops at the first path id that is not in ``rows`` (the access rule then fails closed for
    anyone but a tenant admin).
    """
    chain: list[Collection] = []
    seen = {collection.collection_id}
    for ancestor_id in reversed(collection.path):
        row = rows.get(ancestor_id)
        if row is None or ancestor_id in seen:
            break
        seen.add(ancestor_id)
        chain.append(row)
    return chain


def access_rows(collection: Collection, ancestors: Sequence[Collection]) -> list[dict[str, Any]]:
    """The access rows of ``collection`` and its ancestors, nearest first, linked by path order.

    The collection's own ``parent_id`` is kept, so a path whose last id is not its parent fails
    closed. Each ancestor's ``parent_id`` is the next row of the path (``None`` for the last):
    after a move, an ancestor's stored parent is its new parent, but the collection below it
    still sits on the old path until the rewrite reaches it.
    """
    return link_rows([access_row(c) for c in (collection, *ancestors)])


def link_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` (the collection, then its ancestors) with each ancestor's ``parent_id`` set to
    the next row's id, ``None`` for the last. The first row is left as stored."""
    for index in range(1, len(rows)):
        rows[index]["parent_id"] = rows[index + 1]["id"] if index + 1 < len(rows) else None
    return rows


def decide(
    caller: Caller,
    collection: Collection,
    ancestors: list[Collection],
    now: datetime,
    *,
    tenant_wide_allowed: bool = False,
) -> Access:
    """What ``caller`` may do on ``collection``, given its ancestors nearest first."""
    rows = access_rows(collection, ancestors)
    return effective_access(caller.as_dict(), rows, now, tenant_wide_allowed=tenant_wide_allowed)


def visible(access: Access) -> bool:
    """The collection exists for the caller. A deleted one is visible only to who may delete it."""
    return access.level > Level.NONE
