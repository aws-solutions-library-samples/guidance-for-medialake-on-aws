"""Grants, inheritance, ownership transfer, the people picker and the move preview.

Design: ``openwiki/records/specs/collections-redesign/design.md`` (Access, Grants) and the
requirements R-S1 to R-S6 and R-H4.

Rules this module keeps:

* Every decision is made by the one access rule, through :class:`CollectionService`, over rows
  read from the table. A caller who cannot see a collection gets ``COLLECTION_NOT_FOUND``.
* Sharing needs the ``admin`` level (``can_share``): the owner, the owning team's owner or admin,
  a tenant admin, or a granted ``admin``. Transfer needs ``can_transfer``, which a granted
  ``admin`` does not hold.
* A grant is changed one key at a time (the repository's single-key update), so two concurrent
  shares cannot undo each other.
* The service publishes nothing. ``CollectionGranted``, ``CollectionGrantRevoked`` and
  ``CollectionOwnerChanged`` leave through the relay that reads the table stream. A tenant-wide
  grant is a grant on the row like any other and the relay emits no ``CollectionGranted`` for it,
  so it notifies no one (R-S5). The grant's ``granted_by`` and the row's ``updated_by`` and
  ``owner_change_reason`` are what the relay reads.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from domain.access import (
    Caller,
    access_row,
    can_edit,
    can_read,
    can_share,
    can_transfer,
)
from domain.defaults import NoDirectory
from domain.errors import (
    CollectionNotFoundError,
    CollectionStateError,
    CollectionValidationError,
    GrantLimitExceededError,
    GrantNotFoundError,
    NotTeamMemberError,
    VersionConflictError,
)
from domain.models import (
    GRANT_MAP_BY_KIND,
    MAX_GRANTS_PER_COLLECTION,
    Collection,
    Grant,
    GranteeKind,
    GrantLevel,
    Owner,
    OwnerKind,
)
from domain.ports import PrincipalDirectory
from domain.services import CollectionService, Resolved

from shared_utilities.collection_access import TENANT_WIDE_MAX, Level, effective_access
from shared_utilities.exceptions import ForbiddenError

#: How many times an inheritance switch re-reads the row when another write bumps its version.
MAX_SWITCH_ATTEMPTS = 3
#: Names and ids a move preview lists per side. The counts are always complete.
PREVIEW_LIST_LIMIT = 20
#: Longest grantee id accepted. Ids are opaque to Collections; this only bounds the key.
MAX_GRANTEE_ID_LENGTH = 128
#: Grants kept on a collection, expired ones included (the limit counts only those in effect).
MAX_GRANT_ROWS = 2 * MAX_GRANTS_PER_COLLECTION
#: The reason stored for a person's transfer. The event schema documents the others.
TRANSFER_REASON = "transfer"

_LEVEL_OF: dict[GrantLevel, Level] = {level: Level[level.name] for level in GrantLevel}
#: Synthetic caller ids for the move preview. A NUL cannot appear in a real id.
_ANYONE = "\x00anyone"
_TEAM_PRINCIPAL = "\x00team"

#: ``(current owner kind, new owner kind)`` pairs a transfer may make.
_TRANSFERS = frozenset(
    {
        (OwnerKind.USER, OwnerKind.USER),
        (OwnerKind.USER, OwnerKind.TEAM),
        (OwnerKind.TEAM, OwnerKind.USER),
        # An orphaned (tenant-owned) collection is handed to a person or a team by a tenant admin.
        (OwnerKind.TENANT, OwnerKind.USER),
        (OwnerKind.TENANT, OwnerKind.TEAM),
    }
)


def _parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def normalize_expiry(value: str | None, now: datetime) -> str | None:
    """``value`` as a UTC ``Z`` timestamp, or ``None`` for no expiry.

    Raises ``CollectionValidationError`` when it is not a timestamp or is not in the future.
    """
    if value is None or value == "":
        return None
    parsed = _parse_time(value) if isinstance(value, str) else None
    if parsed is None:
        raise CollectionValidationError(
            "expiresAt must be an ISO 8601 timestamp",
            error_code="INVALID_EXPIRY",
            field="expiresAt",
        )
    if parsed <= now:
        raise CollectionValidationError(
            "expiresAt must be in the future", error_code="INVALID_EXPIRY", field="expiresAt"
        )
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _is_active(expires_at: str | None, now: datetime) -> bool:
    if not expires_at:
        return True
    parsed = _parse_time(expires_at)
    return parsed is not None and parsed > now


# --- results ---


def active_grant_count(collection: Collection, now: datetime) -> int:
    """Grants that are in effect (not expired): the ones the limit counts."""
    grants = collection.grants
    return sum(
        1
        for group in (grants.users, grants.teams, grants.tenant)
        for grant in group.values()
        if _is_active(grant.expires_at, now)
    )


@dataclass(frozen=True)
class GrantRow:
    """One row of the grants list: a direct grant, or one inherited from an ancestor."""

    grant: Grant
    #: ``None`` for a grant on the collection itself.
    source_id: str | None = None
    source_name: str | None = None
    #: False when the grant is expired, or is tenant-wide and the tenant setting is off.
    active: bool = True

    @property
    def inherited(self) -> bool:
        return self.source_id is not None


@dataclass(frozen=True)
class GrantListing:
    collection: Collection
    rows: list[GrantRow]
    tenant_wide_allowed: bool
    limit: int = MAX_GRANTS_PER_COLLECTION
    #: Grants in effect; an expired one no longer counts toward ``limit``.
    active_count: int = 0


@dataclass(frozen=True)
class Principals:
    users: list[dict[str, str]]
    teams: list[dict[str, str]]
    users_truncated: bool = False
    teams_truncated: bool = False


@dataclass(frozen=True)
class AccessChange:
    """One principal's level before and after a move (``none`` is no access)."""

    kind: str
    id: str
    before: str
    after: str
    name: str | None = None


@dataclass(frozen=True)
class MovePreview:
    """Who gains and loses access if the collection moves. Counts are complete; lists are capped."""

    gained_count: int = 0
    lost_count: int = 0
    gained: list[AccessChange] = field(default_factory=list)
    lost: list[AccessChange] = field(default_factory=list)
    #: ``(before, after)`` of the tenant-wide grant's effect, or ``None`` when it does not change.
    tenant_wide: tuple[str, str] | None = None


class GrantsService:
    """Sharing and ownership use cases for one tenant."""

    def __init__(
        self,
        collections: CollectionService,
        *,
        tenant_id: str,
        directory: PrincipalDirectory | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._collections = collections
        self._store = collections.store
        self._tenant_id = tenant_id
        self._directory = directory or NoDirectory()
        self._clock = clock or (lambda: collections.now)

    # --- shared checks ---

    @property
    def _tenant_wide_allowed(self) -> bool:
        return self._collections.tenant_wide_allowed

    def _load_for_sharing(self, caller: Caller, collection_id: str) -> Resolved:
        resolved = self._collections.load(caller, collection_id)
        if resolved.access.deleted:
            raise CollectionStateError("Collection is deleted", error_code="COLLECTION_DELETED")
        if not can_share(resolved.access):
            raise ForbiddenError("Not allowed to share this collection")
        return resolved

    # --- list ---

    def list_grants(self, caller: Caller, collection_id: str) -> GrantListing:
        """Direct grants, then grants inherited from ancestors the caller can read.

        Needs ``read``. An ancestor the caller cannot read contributes no row and is never named.
        Inherited rows stop where the access rule stops: at the first collection whose
        ``inherit`` is false, whose own grants still count.
        """
        resolved = self._collections.load(caller, collection_id)
        if resolved.access.deleted:
            raise CollectionStateError("Collection is deleted", error_code="COLLECTION_DELETED")
        if not can_read(resolved.access):
            raise CollectionNotFoundError()
        now = self._clock()
        allowed = self._tenant_wide_allowed
        collection = resolved.collection
        rows = self._rows(collection, now, allowed)
        chain = resolved.ancestors
        if collection.inherit:
            for index, ancestor in enumerate(chain):
                above = chain[index + 1 :]
                if can_read(self._collections._decide(caller, ancestor, above)):  # noqa: SLF001
                    rows.extend(self._rows(ancestor, now, allowed, source=ancestor))
                if not ancestor.inherit:
                    break
        return GrantListing(
            collection, rows, allowed, active_count=active_grant_count(collection, now)
        )

    @staticmethod
    def _rows(
        collection: Collection,
        now: datetime,
        allowed: bool,
        *,
        source: Collection | None = None,
    ) -> list[GrantRow]:
        out: list[GrantRow] = []
        for attribute in ("users", "teams", "tenant"):
            for grant in sorted(
                getattr(collection.grants, attribute).values(), key=lambda g: g.grantee_id
            ):
                active = _is_active(grant.expires_at, now) and (attribute != "tenant" or allowed)
                out.append(
                    GrantRow(
                        grant,
                        source.collection_id if source else None,
                        source.name if source else None,
                        active,
                    )
                )
        return out

    # --- put / remove ---

    def _grantee(self, kind: str, grantee_id: str) -> tuple[GranteeKind, str]:
        try:
            grantee_kind = GranteeKind(kind)
        except ValueError:
            raise CollectionValidationError(
                "granteeKind must be user, team or tenant", field="granteeKind"
            ) from None
        if grantee_kind is GranteeKind.TENANT:
            # One tenant-wide entry, keyed by the tenant, whatever id the path carried.
            if grantee_id not in ("tenant", self._tenant_id):
                raise CollectionValidationError(
                    "A tenant-wide grant is made to the tenant", field="granteeId"
                )
            return grantee_kind, self._tenant_id
        if (
            not isinstance(grantee_id, str)
            or not grantee_id.strip()
            or len(grantee_id) > MAX_GRANTEE_ID_LENGTH
            or grantee_id != grantee_id.strip()
        ):
            raise CollectionValidationError("granteeId is not valid", field="granteeId")
        return grantee_kind, grantee_id

    def _require_known_grantee(self, kind: GranteeKind, grantee_id: str) -> None:
        """Refuse a new grant to a user or team that is not in this tenant's directory.

        One error for "no such id" and "an id of another tenant": the directory is read for this
        tenant only, so the answer reveals nothing about other tenants. When the directory
        cannot say (down, or not configured) the grant is accepted: a grant to an id that is not
        a member gives nobody access, and sharing must not stop because the directory is slow.
        """
        if kind is GranteeKind.TENANT:
            return
        if kind is GranteeKind.USER:
            known = self._directory.has_user(self._tenant_id, grantee_id)
        else:
            known = self._directory.has_team(self._tenant_id, grantee_id)
        if known is False:
            raise CollectionValidationError(
                f"No such {kind.value} to share with",
                error_code="GRANTEE_NOT_FOUND",
                field="granteeId",
            )

    def put_grant(
        self,
        caller: Caller,
        collection_id: str,
        kind: str,
        grantee_id: str,
        *,
        level: str,
        expires_at: str | None = None,
    ) -> Grant:
        """Grant (or change the grant of) one user, team or the tenant.

        Needs the share capability (``admin``, the highest level a grant carries), so any level a
        grant can name is within the caller's own. A tenant-wide
        grant is at most ``editor`` and is refused while the tenant setting is off. A new grant
        is refused at ``MAX_GRANTS_PER_COLLECTION``; changing one never is.
        """
        resolved = self._load_for_sharing(caller, collection_id)
        grantee_kind, grantee_id = self._grantee(kind, grantee_id)
        try:
            grant_level = GrantLevel(level)
        except ValueError:
            raise CollectionValidationError(
                "level must be viewer, contributor, editor or admin", field="level"
            ) from None
        if grantee_kind is GranteeKind.TENANT:
            if not self._tenant_wide_allowed:
                raise CollectionValidationError(
                    "Tenant-wide grants are turned off for this tenant",
                    error_code="TENANT_WIDE_DISABLED",
                    field="granteeKind",
                )
            if _LEVEL_OF[grant_level] > TENANT_WIDE_MAX:
                raise CollectionValidationError(
                    "A tenant-wide grant is at most editor",
                    error_code="TENANT_WIDE_LEVEL_TOO_HIGH",
                    field="level",
                )
        expiry = normalize_expiry(expires_at, self._clock())
        grants = resolved.collection.grants
        existing = getattr(grants, GRANT_MAP_BY_KIND[grantee_kind])
        if grantee_id not in existing:
            if active_grant_count(resolved.collection, self._clock()) >= MAX_GRANTS_PER_COLLECTION:
                raise GrantLimitExceededError(
                    f"A collection has at most {MAX_GRANTS_PER_COLLECTION} grants"
                )
            if grants.count >= MAX_GRANT_ROWS:
                # Expired grants stay on the row until removed; the row must not grow without bound.
                raise GrantLimitExceededError(
                    "Too many expired grants are kept on this collection; remove some first"
                )
            self._require_known_grantee(grantee_kind, grantee_id)
        grant = Grant(
            grantee_kind=grantee_kind,
            grantee_id=grantee_id,
            level=grant_level,
            expires_at=expiry,
            granted_by=caller.user_id,
            granted_at=self._clock().astimezone(UTC).isoformat().replace("+00:00", "Z"),
        )
        self._store.set_grant(collection_id, grant, updated_by=caller.user_id)
        return grant

    def remove_grant(self, caller: Caller, collection_id: str, kind: str, grantee_id: str) -> None:
        """Revoke one grant. Needs the share capability. ``GRANT_NOT_FOUND`` when there is none."""
        self._load_for_sharing(caller, collection_id)
        grantee_kind, grantee_id = self._grantee(kind, grantee_id)
        removed = self._store.remove_grant(
            collection_id, grantee_kind, grantee_id, updated_by=caller.user_id
        )
        if not removed:
            raise GrantNotFoundError()

    # --- inheritance ---

    def set_inheritance(self, caller: Caller, collection_id: str, inherit: bool) -> Resolved:
        """Turn inheritance from ancestors on or off. Needs the share capability."""
        for _ in range(MAX_SWITCH_ATTEMPTS):
            resolved = self._load_for_sharing(caller, collection_id)
            collection = resolved.collection
            if collection.inherit is inherit:
                return resolved
            try:
                updated = self._store.update(
                    collection_id,
                    expected_version=collection.version,
                    changes={"inherit": inherit},
                    updated_by=caller.user_id,
                )
            except VersionConflictError:
                continue  # another write bumped the version: look again
            return Resolved(updated, self._decide(caller, updated, resolved), resolved.ancestors)
        raise VersionConflictError("The collection kept changing; try again")

    def _decide(self, caller: Caller, collection: Collection, resolved: Resolved):
        return self._collections._decide(caller, collection, resolved.ancestors)  # noqa: SLF001

    # --- ownership ---

    def transfer_owner(
        self,
        caller: Caller,
        collection_id: str,
        new_owner: Owner,
        *,
        expected_version: int | None = None,
        reason: str = TRANSFER_REASON,
    ) -> Resolved:
        """Hand the collection to a user or a team.

        Needs the owner, the owning team's owner or admin, or a tenant admin (``can_transfer``);
        a granted ``admin`` cannot. user to user, user to team and team to user are allowed, and a
        tenant admin may hand a tenant-owned (orphaned) collection to a user or a team. A team
        target needs the caller's own membership in it, or the tenant admin role. ``reason`` is
        what ``CollectionOwnerChanged`` reports.
        """
        resolved = self._collections.load(caller, collection_id)
        if resolved.access.deleted:
            raise CollectionStateError("Collection is deleted", error_code="COLLECTION_DELETED")
        if not can_transfer(resolved.access):
            raise ForbiddenError("Not allowed to transfer this collection")
        collection = resolved.collection
        if expected_version is not None and collection.version != expected_version:
            raise VersionConflictError()
        if not new_owner.id or len(new_owner.id) > MAX_GRANTEE_ID_LENGTH:
            raise CollectionValidationError("owner.id is not valid", field="owner.id")
        if new_owner == collection.owner:
            return resolved
        if (collection.owner.kind, new_owner.kind) not in _TRANSFERS:
            raise CollectionValidationError(
                f"A {collection.owner.kind.value}-owned collection cannot be transferred "
                f"to a {new_owner.kind.value}",
                error_code="OWNER_TRANSFER_NOT_ALLOWED",
                field="owner.kind",
            )
        if (
            new_owner.kind is OwnerKind.TEAM
            and new_owner.id not in caller.team_ids
            and not caller.is_tenant_admin
        ):
            raise NotTeamMemberError()
        updated = self._store.change_owner(
            collection_id,
            new_owner,
            updated_by=caller.user_id,
            expected_version=collection.version,
            reason=reason,
        )
        return Resolved(updated, self._decide(caller, updated, resolved), resolved.ancestors)

    # --- people picker ---

    def shareable_principals(self, caller: Caller, *, search: str | None = None) -> Principals:
        """Users and teams a collection can be shared with: ids, display names and user emails.

        Up to 500 of each kind; ``*_truncated`` says the directory held more. ``search`` keeps
        rows whose name (or a user's email) contains it, case-insensitively.
        """
        self._collections._check_caller(caller)  # noqa: SLF001
        users, users_truncated = self._directory.users(self._tenant_id)
        teams, teams_truncated = self._directory.teams(self._tenant_id)
        needle = (search or "").strip().lower()
        if needle:
            users = [
                u for u in users if needle in f"{u.get('name', '')} {u.get('email', '')}".lower()
            ]
            teams = [t for t in teams if needle in t.get("name", "").lower()]
        return Principals(users, teams, users_truncated, teams_truncated)

    # --- move preview ---

    def move_preview(
        self, caller: Caller, collection_id: str, parent_id: str | None
    ) -> MovePreview:
        """Who would gain and lose access if the collection moved under ``parent_id``.

        Makes the same checks as the move (``edit`` on the collection, ``contributor`` on the
        destination) and writes nothing. Access is compared for every user and team named by a
        grant on an ancestor on either path (the collection's own grants do not change), and for
        the tenant-wide grant. Counts are complete; each list holds the first
        ``PREVIEW_LIST_LIMIT`` by id. Descendants inherit through the moved collection and change
        the same way, so they are not listed.
        """
        parent_id = parent_id or None
        resolved = self._collections.load(caller, collection_id)
        if resolved.access.deleted:
            raise CollectionStateError("Collection is deleted", error_code="COLLECTION_DELETED")
        if not can_edit(resolved.access):
            raise ForbiddenError("Not allowed to move this collection")
        collection = resolved.collection
        if parent_id == collection.parent_id:
            return MovePreview()
        new_chain: list[Collection] = (
            self._collections.destination_chain(caller, collection_id, parent_id)
            if parent_id
            else []
        )
        old_rows = [access_row(c) for c in (collection, *resolved.ancestors)]
        moved = collection.model_copy(update={"parent_id": parent_id})
        new_rows = [access_row(c) for c in (moved, *new_chain)]
        now = self._clock()
        allowed = self._tenant_wide_allowed

        def level(row_path: list[dict], user: str, teams: dict[str, str]) -> Level:
            who = {
                "user_id": user,
                "tenant_id": self._tenant_id,
                "is_tenant_admin": False,
                "team_roles": teams,
            }
            return effective_access(who, row_path, now, tenant_wide_allowed=allowed).level

        candidates: set[tuple[str, str]] = set()
        for ancestor in (*resolved.ancestors, *new_chain):
            candidates.update(("user", u) for u in ancestor.grants.users)
            candidates.update(("team", t) for t in ancestor.grants.teams)
        gained: list[AccessChange] = []
        lost: list[AccessChange] = []
        for kind, principal in sorted(candidates):
            user, teams = (
                (principal, {}) if kind == "user" else (_TEAM_PRINCIPAL, {principal: "viewer"})
            )
            before, after = level(old_rows, user, teams), level(new_rows, user, teams)
            if after > before:
                gained.append(
                    AccessChange(kind, principal, before.name.lower(), after.name.lower())
                )
            elif after < before:
                lost.append(AccessChange(kind, principal, before.name.lower(), after.name.lower()))
        everyone_before, everyone_after = level(old_rows, _ANYONE, {}), level(new_rows, _ANYONE, {})
        tenant_wide = (
            (everyone_before.name.lower(), everyone_after.name.lower())
            if everyone_before != everyone_after
            else None
        )
        shown_gained = gained[:PREVIEW_LIST_LIMIT]
        shown_lost = lost[:PREVIEW_LIST_LIMIT]
        names = self._names(shown_gained + shown_lost)
        return MovePreview(
            gained_count=len(gained),
            lost_count=len(lost),
            gained=[self._named(c, names) for c in shown_gained],
            lost=[self._named(c, names) for c in shown_lost],
            tenant_wide=tenant_wide,
        )

    def _names(self, changes: list[AccessChange]) -> dict[tuple[str, str], str]:
        """Display names for the listed principals, best effort (the directory may be down)."""
        names: dict[tuple[str, str], str] = {}
        kinds = {c.kind for c in changes}
        try:
            if "user" in kinds:
                rows, _ = self._directory.users(self._tenant_id)
                names.update((("user", r["id"]), r.get("name", "")) for r in rows)
            if "team" in kinds:
                rows, _ = self._directory.teams(self._tenant_id)
                names.update((("team", r["id"]), r.get("name", "")) for r in rows)
        except Exception:  # noqa: BLE001 - names are a convenience of the confirmation dialog
            return {}
        return names

    @staticmethod
    def _named(change: AccessChange, names: dict[tuple[str, str], str]) -> AccessChange:
        name = names.get((change.kind, change.id)) or None
        return AccessChange(change.kind, change.id, change.before, change.after, name)


__all__ = [
    "AccessChange",
    "GrantRow",
    "GrantListing",
    "GrantsService",
    "MovePreview",
    "Principals",
    "normalize_expiry",
]
