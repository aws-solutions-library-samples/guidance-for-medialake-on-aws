"""Access-resolver helpers for the Agent Fabric.

Pure functions over the read shapes (see
``contracts/auth/access-resolver-reads.schema.json`` and the team rows).
They import no boto3 and perform no I/O themselves: where a repository read is
needed it is supplied as an injected callable, so the same logic serves the
agents API Lambda (``shared_utilities.access.resolve_effective_access``) and a
parity copy in the custom authorizer (``access_resolver``).

Contract notes:

* ``resolve_effective_access`` (``access_resolver``) unions the actor's
  ``RESOLVED_PERMISSIONS`` row and one row per snapshot team, under the tenant's
  status. A suspended or inactive tenant yields no permissions; a missing config
  row or attribute does not revoke (pre_token_gen parity). Nothing is cached.
* ``is_team_admin`` (``team_admin_check``) is a point read of the teams
  table's ``ADMIN#`` row for (tenant, team, user).
* ``keep_tenant_teams`` (``team_snapshot.tenant_filter``) keeps a snapshot's
  teams to those that exist in this tenant. There are no system teams: a
  member's role is the baseline and every team is a tenant Teams row (main
  0062063aa).

Every helper refuses a missing/empty tenant with a clear ``ValidationError``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence

from shared_utilities.tenant_keys import (
    _validate_tenant_id,
    team_pk,
    user_pk,
)

#: Structural sort key of the resolved-permissions rows (reads).
RESOLVED_PERMISSIONS_SK = "RESOLVED_PERMISSIONS"
#: Structural sort key of the tenant config row (reads).
CONFIG_SK = "CONFIG"
#: Teams-table admin-row sort-key prefix.
TEAM_ADMIN_SK_PREFIX = "ADMIN#"
#: Tenant statuses that yield no permissions.
_NO_PERMISSION_STATUSES = frozenset({"suspended", "inactive"})

#: BatchGet-style reader: given a list of (PK, SK) keys, return the rows that
#: exist (order and absence are both handled by the caller's adapter).
BatchReader = Callable[[list[tuple[str, str]]], list[dict]]
#: Point reader: given (PK, SK), return the row or ``None``.
PointReader = Callable[[str, str], dict | None]
#: Team-existence check: given (tenant_id, team), return whether a team row exists.
TeamExists = Callable[[str, str], bool]


def _tenant_config_pk(tenant_id: str) -> str:
    """The config-table partition key for a tenant (``TENANT#{tenantId}``)."""
    return f"TENANT#{tenant_id}"


def resolve_effective_access(
    *,
    tenant_id: str,
    user_id: str | None,
    teams: Sequence[str],
    read: BatchReader,
    role: str | None = None,
) -> dict[str, list[str]]:
    """Resolve an actor's effective permissions (``access_resolver``).

    ``role`` is the user's membership role in the tenant, read fresh by the
    caller (``None`` for no active membership, or a pipeline actor). Since main
    28324c16c the role is the baseline permission set: its ROLE principal's
    ``RESOLVED_PERMISSIONS`` row joins the union, as in pre-token generation.

    Reads, through *read*, the tenant's ``CONFIG`` row, the actor's
    ``RESOLVED_PERMISSIONS`` row (skipped for a pipeline actor with no user), and
    one ``RESOLVED_PERMISSIONS`` row per snapshot team. The result is the union
    of all permission lists, with the tenant in every key.

    Args:
        tenant_id: The run's tenant. Required and non-empty.
        user_id: The actor's user id, or ``None`` for a pipeline actor.
        teams: The run's team snapshot (already tenant-filtered).
        read: Injected BatchGet-style reader over ``(PK, SK)`` keys.

    Returns:
        ``{"permissions": [...]}`` — effective, team-inherited permissions.

    Raises:
        ValidationError: If *tenant_id* is empty.
    """
    _validate_tenant_id(tenant_id)

    keys: list[tuple[str, str]] = [(_tenant_config_pk(tenant_id), CONFIG_SK)]
    if user_id:
        keys.append((user_pk(tenant_id, user_id), RESOLVED_PERMISSIONS_SK))
    role_key = (f"TENANT#{tenant_id}#ROLE#{role}", RESOLVED_PERMISSIONS_SK) if role else None
    if role_key:
        keys.append(role_key)
    for team in teams:
        keys.append((team_pk(tenant_id, team), RESOLVED_PERMISSIONS_SK))

    rows = read(keys)
    by_key: dict[tuple[str, str], dict] = {}
    for row in rows:
        pk = row.get("PK")
        sk = row.get("SK")
        if pk is not None and sk is not None:
            by_key[(pk, sk)] = row

    # Tenant status gate: suspended/inactive yields no permissions. A missing
    # config row or status attribute does not revoke (pre_token_gen parity).
    config = by_key.get((_tenant_config_pk(tenant_id), CONFIG_SK))
    if config is not None:
        status = config.get("status")
        if status in _NO_PERMISSION_STATUSES:
            return {"permissions": []}

    effective: list[str] = []
    seen: set[str] = set()
    source_keys: list[tuple[str, str]] = []
    if user_id:
        source_keys.append((user_pk(tenant_id, user_id), RESOLVED_PERMISSIONS_SK))
    if role_key:
        source_keys.append(role_key)
    source_keys.extend((team_pk(tenant_id, team), RESOLVED_PERMISSIONS_SK) for team in teams)
    for key in source_keys:
        row = by_key.get(key)
        if not row:
            continue
        for perm in row.get("permissions", []) or []:
            if perm not in seen:
                seen.add(perm)
                effective.append(perm)
    return {"permissions": effective}


def is_team_admin(
    *,
    tenant_id: str,
    team_id: str,
    user_id: str,
    read: PointReader,
) -> bool:
    """Return whether *user_id* is an admin of *team_id* (point read).

    Reads, through *read*, the teams-table ``ADMIN#{userId}`` row under the
    team's partition. Presence of the row means team-admin authority.

    Raises:
        ValidationError: If *tenant_id* is empty.
    """
    _validate_tenant_id(tenant_id)
    pk = team_pk(tenant_id, team_id)
    sk = f"{TEAM_ADMIN_SK_PREFIX}{user_id}"
    return read(pk, sk) is not None


def keep_tenant_teams(
    *,
    tenant_id: str,
    teams: Iterable[str],
    team_exists: TeamExists,
) -> list[str]:
    """Keep a snapshot's teams to those that exist in this tenant (filter).

    A team is kept only when *team_exists* reports a team row for it in this
    tenant. Order is preserved and duplicates dropped.

    Raises:
        ValidationError: If *tenant_id* is empty.
    """
    _validate_tenant_id(tenant_id)
    kept: list[str] = []
    seen: set[str] = set()
    for team in teams:
        if team in seen:
            continue
        if team_exists(tenant_id, team):
            seen.add(team)
            kept.append(team)
    return kept
