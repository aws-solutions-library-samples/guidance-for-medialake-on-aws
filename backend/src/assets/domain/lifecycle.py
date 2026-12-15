"""Asset lifecycle: one state, named holds and a revision — pure Python, no AWS.

An asset is in exactly one lifecycle state, stored as ``status`` on ``META#CORE``:

* ``active`` — editable; pipelines may start and write;
* ``archived`` — read-only and hidden from default listing; bytes stay readable;
* ``trashed`` — read-only, in the trash view; purged after ``purge_after`` unless held;
* ``purging`` — terminal; only the purge worker writes.

The details of the last transition live in the ``lifecycle`` map (``from``, ``at``,
``by``, ``cause``, ``reason``, ``purge_after``). Named holds live in the ``holds`` map
(at most :data:`MAX_HOLDS`); a held asset is never purged. ``rev`` is the command token:
every lifecycle command and core edit names the ``rev`` it read and increments it.

This replaces ``is_deleted``, ``previous_status``, ``deleted_*``, ``tombstone_cause``,
``scheduled_purge_at`` and the boolean ``legal_hold``, which could contradict each other.
The purge TTL is derived in one place,
:func:`purge_at_for`, from the state, the holds and ``purge_after``, and every command
recomputes it in the same conditional write.

Functions here only *plan* a transition: they validate it against the current core and
return the attribute updates. The repository applies them conditioned on ``rev``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

#: Most active holds one asset may carry; bounds the core item.
MAX_HOLDS = 20

#: Default days a trashed asset waits before it may be purged.
DEFAULT_RETENTION_DAYS = 30

#: After the last hold is released, purge waits at least this long.
HOLD_RELEASE_GRACE_SECONDS = 24 * 3600

_DAY_SECONDS = 86_400


class LifecycleState(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    TRASHED = "trashed"
    PURGING = "purging"


#: States in which an asset is hidden from default listing and search.
HIDDEN_STATES: frozenset[str] = frozenset(
    {LifecycleState.ARCHIVED, LifecycleState.TRASHED, LifecycleState.PURGING}
)


class TrashCause(StrEnum):
    """Why an asset is in trash. A ``source_delete_marker`` and a ``source_removed`` trash
    are each undone automatically, and only by their own source event."""

    USER = "user"
    SOURCE_DELETED = "source_deleted"
    SOURCE_DELETE_MARKER = "source_delete_marker"
    #: The system the bytes were copied from removed the file (``domain.source_facts``).
    SOURCE_REMOVED = "source_removed"


#: Causes whose trash is reversible, so it sets no ``purge_after``.
REVERSIBLE_CAUSES: frozenset[TrashCause] = frozenset(
    {TrashCause.SOURCE_DELETE_MARKER, TrashCause.SOURCE_REMOVED}
)


class HoldKind(StrEnum):
    LEGAL = "legal"
    COMPLIANCE = "compliance"
    INVESTIGATION = "investigation"
    RETENTION = "retention"


class LifecycleRefused(ValueError):
    """The command is not allowed in the asset's current state (409 ``INVALID_STATE``).

    A ``ValueError`` so existing ``except ValueError`` callers keep working; carries
    ``state`` and ``command`` so a client can explain the refusal in its own words.
    """

    def __init__(self, command: str, state: str, message: str | None = None) -> None:
        self.command = command
        self.state = state
        super().__init__(message or f"Cannot {command} an asset that is {state}")


class RevisionConflict(Exception):
    """A command named a ``rev`` the asset no longer has (409 ``REVISION_CONFLICT``)."""

    def __init__(self, asset_id: str, expected_rev: int) -> None:
        self.asset_id = asset_id
        self.expected_rev = expected_rev
        super().__init__(
            f"Asset {asset_id} changed since revision {expected_rev}; re-read it and retry"
        )


class HoldLimitReached(LifecycleRefused):
    def __init__(self, state: str) -> None:
        super().__init__("place a hold on", state, f"An asset may carry at most {MAX_HOLDS} holds")


class HoldNotFound(LookupError):
    def __init__(self, hold_id: str) -> None:
        self.hold_id = hold_id
        super().__init__(f"Hold {hold_id} is not active on this asset")


@dataclass
class Transition:
    """A planned change: core updates, plus a hold history row to write with them."""

    command: str
    before: str
    after: str
    updates: dict[str, Any]
    hold_row: dict[str, Any] | None = None
    noop: bool = False
    details: dict[str, Any] = field(default_factory=dict)


def state_of(core: dict[str, Any]) -> LifecycleState:
    """The asset's lifecycle state. Unknown legacy values fail closed to ``archived``.

    Greenfield: every writer stores one of the four states. A value outside them (an
    item written by an older build) is treated as hidden and read-only rather than
    editable.
    """
    raw = str(core.get("status") or LifecycleState.ACTIVE)
    try:
        return LifecycleState(raw)
    except ValueError:
        return LifecycleState.ARCHIVED


def rev_of(core: dict[str, Any]) -> int:
    """The asset's command revision; an item written before ``rev`` existed is 0."""
    try:
        return int(core.get("rev") or 0)
    except (TypeError, ValueError):
        return 0


def holds_of(core: dict[str, Any]) -> dict[str, dict[str, Any]]:
    holds = core.get("holds") or {}
    return dict(holds) if isinstance(holds, dict) else {}


def lifecycle_of(core: dict[str, Any]) -> dict[str, Any]:
    details = core.get("lifecycle") or {}
    return dict(details) if isinstance(details, dict) else {}


def is_active(core: dict[str, Any]) -> bool:
    return state_of(core) is LifecycleState.ACTIVE


def purge_at_for(
    state: LifecycleState, holds: dict[str, Any], purge_after: int | None
) -> int | None:
    """The ``purge_at`` TTL the core must carry: set only for an unheld trashed asset.

    The single place the TTL is decided. Every command writes its result, so the TTL can
    never outlive a restore, an archive or a hold.
    """
    if state is LifecycleState.TRASHED and not holds and purge_after is not None:
        return int(purge_after)
    return None


def _details(
    *,
    before: LifecycleState,
    now_iso: str,
    actor: str,
    cause: str | None,
    reason: str | None,
    purge_after: int | None,
) -> dict[str, Any]:
    out: dict[str, Any] = {"from": before.value, "at": now_iso, "by": actor}
    if cause:
        out["cause"] = cause
    if reason:
        out["reason"] = reason
    if purge_after is not None:
        out["purge_after"] = int(purge_after)
    return out


def _move(
    core: dict[str, Any],
    command: str,
    target: LifecycleState,
    *,
    allowed_from: tuple[LifecycleState, ...],
    actor: str,
    now_iso: str,
    cause: str | None = None,
    reason: str | None = None,
    purge_after: int | None = None,
) -> Transition:
    before = state_of(core)
    if before is target:
        return Transition(command, before.value, target.value, {}, noop=True)
    if before not in allowed_from:
        raise LifecycleRefused(command, before.value)
    holds = holds_of(core)
    updates = {
        "status": target.value,
        "lifecycle": _details(
            before=before,
            now_iso=now_iso,
            actor=actor,
            cause=cause,
            reason=reason,
            purge_after=purge_after,
        ),
        "purge_at": purge_at_for(target, holds, purge_after),
        "updated_by": actor,
        "updated_at": now_iso,
    }
    return Transition(command, before.value, target.value, updates)


def plan_archive(core: dict[str, Any], *, actor: str, now_iso: str, reason: str | None = None):
    return _move(
        core,
        "archive",
        LifecycleState.ARCHIVED,
        allowed_from=(LifecycleState.ACTIVE,),
        actor=actor,
        now_iso=now_iso,
        reason=reason,
    )


def plan_unarchive(core: dict[str, Any], *, actor: str, now_iso: str):
    return _move(
        core,
        "unarchive",
        LifecycleState.ACTIVE,
        allowed_from=(LifecycleState.ARCHIVED,),
        actor=actor,
        now_iso=now_iso,
    )


def plan_trash(
    core: dict[str, Any],
    *,
    actor: str,
    now_iso: str,
    now_epoch: int,
    cause: TrashCause = TrashCause.USER,
    reason: str | None = None,
    retention_days: int = DEFAULT_RETENTION_DAYS,
) -> Transition:
    """Move an active or archived asset to trash.

    A source delete marker or a removal at the source is reversible, so it sets no
    ``purge_after``: the asset stays in trash until the source brings it back or a
    person trashes it themselves.
    """
    purge_after = (
        None if cause in REVERSIBLE_CAUSES else int(now_epoch) + int(retention_days) * _DAY_SECONDS
    )
    transition = _move(
        core,
        "trash",
        LifecycleState.TRASHED,
        allowed_from=(LifecycleState.ACTIVE, LifecycleState.ARCHIVED),
        actor=actor,
        now_iso=now_iso,
        cause=cause.value,
        reason=reason,
        purge_after=purge_after,
    )
    if transition.noop:
        # Already trashed: a user (or a definitive source delete) can upgrade a
        # reversible delete-marker trash to a purgeable one.
        current = lifecycle_of(core)
        if (
            current.get("cause") in {c.value for c in REVERSIBLE_CAUSES}
            and cause not in REVERSIBLE_CAUSES
        ):
            details = {**current, "cause": cause.value, "purge_after": purge_after}
            if reason:
                details["reason"] = reason
            return Transition(
                "trash",
                LifecycleState.TRASHED,
                LifecycleState.TRASHED,
                {
                    "lifecycle": details,
                    "purge_at": purge_at_for(LifecycleState.TRASHED, holds_of(core), purge_after),
                    "updated_by": actor,
                    "updated_at": now_iso,
                },
            )
    return transition


def plan_restore(
    core: dict[str, Any],
    *,
    actor: str,
    now_iso: str,
    only_cause: TrashCause | None = None,
) -> Transition:
    """Restore a trashed asset to the state it was trashed from (active or archived).

    ``only_cause`` restricts an automatic restore to one cause: a reappearing object
    undoes a delete-marker trash and nothing else.
    """
    before = state_of(core)
    if before is not LifecycleState.TRASHED:
        raise LifecycleRefused("restore", before.value)
    details = lifecycle_of(core)
    if only_cause is not None and details.get("cause") != only_cause.value:
        return Transition("restore", before.value, before.value, {}, noop=True)
    target_raw = details.get("from")
    target = (
        LifecycleState.ARCHIVED if target_raw == LifecycleState.ARCHIVED else LifecycleState.ACTIVE
    )
    return _move(
        core,
        "restore",
        target,
        allowed_from=(LifecycleState.TRASHED,),
        actor=actor,
        now_iso=now_iso,
    )


def plan_place_hold(
    core: dict[str, Any],
    *,
    hold_id: str,
    kind: HoldKind,
    reason: str,
    reference: str | None,
    actor: str,
    now_iso: str,
) -> Transition:
    """Place a named hold. A held asset is never purged; the purge TTL is cleared."""
    state = state_of(core)
    if state is LifecycleState.PURGING:
        raise LifecycleRefused("place a hold on", state.value)
    holds = holds_of(core)
    if hold_id in holds:
        return Transition("hold", state.value, state.value, {}, noop=True)
    if len(holds) >= MAX_HOLDS:
        raise HoldLimitReached(state.value)
    holds[hold_id] = {"kind": kind.value, "placed_at": now_iso}
    details = lifecycle_of(core)
    updates = {
        "holds": holds,
        "purge_at": purge_at_for(state, holds, details.get("purge_after")),
        "updated_by": actor,
        "updated_at": now_iso,
    }
    row = {
        "hold_id": hold_id,
        "kind": kind.value,
        "reason": reason,
        "reference": reference,
        "placed_by": actor,
        "placed_at": now_iso,
    }
    return Transition("hold", state.value, state.value, updates, hold_row=row)


def plan_release_hold(
    core: dict[str, Any],
    *,
    hold_id: str,
    actor: str,
    now_iso: str,
    now_epoch: int,
) -> Transition:
    """Release a hold. Releasing the last one re-arms purge no sooner than 24 hours on."""
    state = state_of(core)
    if state is LifecycleState.PURGING:
        raise LifecycleRefused("release a hold on", state.value)
    holds = holds_of(core)
    if hold_id not in holds:
        raise HoldNotFound(hold_id)
    released = holds.pop(hold_id)
    details = lifecycle_of(core)
    updates: dict[str, Any] = {"holds": holds, "updated_by": actor, "updated_at": now_iso}
    purge_after = details.get("purge_after")
    if state is LifecycleState.TRASHED and not holds and purge_after is not None:
        purge_after = max(int(purge_after), int(now_epoch) + HOLD_RELEASE_GRACE_SECONDS)
        updates["lifecycle"] = {**details, "purge_after": purge_after}
    updates["purge_at"] = purge_at_for(state, holds, purge_after)
    return Transition(
        "release_hold",
        state.value,
        state.value,
        updates,
        details={"kind": released.get("kind"), "released_by": actor, "released_at": now_iso},
    )


def lifecycle_view(
    core: dict[str, Any],
    *,
    include_hold_details: bool = False,
    hold_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The public ``lifecycle``/``holds``/``rev`` block of an asset response.

    Hold reasons and references are only returned to callers allowed to see them
    (``include_hold_details``), from the hold history rows.
    """
    state = state_of(core)
    details = lifecycle_of(core)
    lifecycle: dict[str, Any] = {"state": state.value}
    for key, out in (
        ("from", "from"),
        ("at", "at"),
        ("by", "by"),
        ("cause", "cause"),
        ("reason", "reason"),
    ):
        if details.get(key) is not None:
            lifecycle[out] = details[key]
    if details.get("purge_after") is not None:
        lifecycle["purgeAfter"] = int(details["purge_after"])
    by_id = {r.get("hold_id"): r for r in (hold_rows or [])}
    holds = []
    for hold_id, summary in sorted(holds_of(core).items()):
        item = {
            "holdId": hold_id,
            "kind": summary.get("kind"),
            "placedAt": summary.get("placed_at"),
        }
        if include_hold_details and hold_id in by_id:
            row = by_id[hold_id]
            item.update(
                {
                    "reason": row.get("reason"),
                    "reference": row.get("reference"),
                    "placedBy": row.get("placed_by"),
                }
            )
        holds.append(item)
    return {
        "lifecycle": lifecycle,
        "holds": holds,
        "purgeEligible": purge_at_for(state, holds_of(core), details.get("purge_after"))
        is not None,
        "rev": rev_of(core),
    }
