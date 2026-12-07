"""Who holds tenant admin, by any route, for the last-admin rule.

Tenant admin means holding ``*:*`` in the tenant. A member can hold it through
their role, a team, or a direct grant, so the last-admin rule (a tenant must
keep at least one active admin) counts all three. Every action that can take
admin away from someone asks :meth:`TenantAdmins.would_remove_last_admin`
with a :class:`Change` describing it:

* Tenants: change a member's role, suspend or remove a member.
* Teams: remove someone from a team, delete a team.
* Permissions: unassign a set, archive a set, or edit it to drop ``*:*``.

How holding ``*:*`` is decided mirrors the pre-token Lambda, which builds the
token from the same rows: a principal (role, team or user) grants ``*:*`` when
an ACTIVE permission set assigned to it carries ``*:*``. Deny entries are
rejected when a set is written, so allows are all there is. Only ACTIVE
memberships count, and only ACTIVE teams.

Read-only. The three tables are injected (boto3 ``Table`` resources); this
module imports no AWS SDK.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from shared_utilities.exceptions import ConflictError
from shared_utilities.membership import is_active

TENANT_WILDCARD = "*:*"


class LastAdminError(ConflictError):
    """409: the change would leave the tenant without an active admin."""

    def __init__(self, tenant_id: str) -> None:
        super().__init__(f"Tenant '{tenant_id}' must keep at least one active admin")
        self.error_code = "CANNOT_REMOVE_LAST_ADMIN"


@dataclass(frozen=True)
class Change:
    """A proposed change, described by what it takes away."""

    #: The member is suspended or removed.
    member: str | None = None
    #: The member's role changes to one that is not a route to admin.
    role_of: str | None = None
    #: ``(team_id, user_id)``: the user leaves the team.
    team_member: tuple[str, str] | None = None
    #: The team is deleted.
    team: str | None = None
    #: ``(principal_type, principal_id, permission_set_id)`` is unassigned.
    assignment: tuple[str, str, str] | None = None
    #: The set no longer grants ``*:*`` (archived, or edited to drop it).
    permission_set: str | None = None


NO_CHANGE = Change()


class TenantAdmins:
    """Answers "who is a tenant admin" from Users, Permissions and Teams rows."""

    def __init__(self, *, users_table: Any, permissions_table: Any, teams_table: Any) -> None:
        self._users = users_table
        self._permissions = permissions_table
        self._teams = teams_table

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def holders(self, tenant_id: str, change: Change = NO_CHANGE) -> set[str]:
        """The active members holding ``*:*`` in the tenant, after ``change``."""
        members = self._active_members(tenant_id)  # user_id -> role
        principals = self._admin_principals(tenant_id, change)

        holders: set[str] = set()
        for principal_type, principal_id in principals:
            if principal_type == "USER":
                holders.add(principal_id)
            elif principal_type == "ROLE":
                holders.update(
                    user
                    for user, role in members.items()
                    if role == principal_id and user != change.role_of
                )
            elif (
                principal_type == "TEAM"
                and principal_id != change.team
                and self._team_is_active(tenant_id, principal_id)
            ):
                holders.update(
                    user
                    for user in self._team_members(tenant_id, principal_id)
                    if change.team_member != (principal_id, user)
                )
        holders &= set(members)
        holders.discard(change.member)  # type: ignore[arg-type]
        return holders

    def would_remove_last_admin(self, tenant_id: str, change: Change) -> bool:
        """True when the tenant has an admin now and would have none after ``change``."""
        return bool(self.holders(tenant_id)) and not self.holders(tenant_id, change)

    def guard(self, tenant_id: str, change: Change) -> None:
        """Raise :class:`LastAdminError` if ``change`` would remove the last admin."""
        if self.would_remove_last_admin(tenant_id, change):
            raise LastAdminError(tenant_id)

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def _active_members(self, tenant_id: str) -> dict[str, str]:
        """``user_id -> role`` for every ACTIVE membership of the tenant."""
        out: dict[str, str] = {}
        for item in _query_all(
            self._users,
            IndexName="GSI1",
            KeyConditionExpression="GSI1PK = :pk AND begins_with(GSI1SK, :sk)",
            ExpressionAttributeValues={":pk": f"TENANT#{tenant_id}", ":sk": "MEMBER#"},
        ):
            if not str(item.get("SK", "")).startswith("MEMBERSHIP#TENANT#"):
                continue
            if is_active(item):
                user = item.get("user_id") or str(item.get("GSI1SK", ""))[len("MEMBER#") :]
                out[user] = str(item.get("role") or "")
        return out

    def _admin_sets(self, tenant_id: str, change: Change) -> list[str]:
        sets = []
        for item in _query_all(
            self._permissions,
            IndexName="GSI1",
            KeyConditionExpression="GSI1PK = :pk",
            ExpressionAttributeValues={":pk": f"TENANT#{tenant_id}#PERMISSION_SETS"},
        ):
            ps_id = item.get("permission_set_id")
            if not ps_id or ps_id == change.permission_set:
                continue
            if item.get("status", "active") != "active":
                continue
            if (item.get("permissions") or {}).get(TENANT_WILDCARD) is True:
                sets.append(ps_id)
        return sets

    def _admin_principals(self, tenant_id: str, change: Change) -> set[tuple[str, str]]:
        principals: set[tuple[str, str]] = set()
        for ps_id in self._admin_sets(tenant_id, change):
            for item in _query_all(
                self._permissions,
                IndexName="GSI2",
                KeyConditionExpression="GSI2PK = :pk",
                ExpressionAttributeValues={":pk": f"TENANT#{tenant_id}#PS#{ps_id}"},
            ):
                principal_type, _, principal_id = str(item.get("GSI2SK", "")).partition("#")
                if not principal_id:
                    continue
                if change.assignment == (principal_type, principal_id, ps_id):
                    continue
                principals.add((principal_type, principal_id))
        return principals

    def _team_is_active(self, tenant_id: str, team_id: str) -> bool:
        item = self._teams.get_item(
            Key={"PK": f"TENANT#{tenant_id}#TEAM#{team_id}", "SK": "METADATA"},
            ConsistentRead=True,
        ).get("Item")
        return bool(item) and item.get("status", "active") != "deleted"

    def _team_members(self, tenant_id: str, team_id: str) -> list[str]:
        return [
            str(item["SK"])[len("MEMBER#") :]
            for item in _query_all(
                self._teams,
                KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
                ExpressionAttributeValues={
                    ":pk": f"TENANT#{tenant_id}#TEAM#{team_id}",
                    ":sk": "MEMBER#",
                },
                ConsistentRead=True,
            )
        ]


def _query_all(table: Any, **params: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    while True:
        response = table.query(**params)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            return items
        params["ExclusiveStartKey"] = last_key
