"""Asset lifecycle domain services — pure Python, no AWS imports.

Archive / trash / restore / holds / rename over the ``META#CORE`` row, built on
:mod:`domain.lifecycle`: a function plans the change from the current core, the
events describing it are built from the core it will produce, and the repository
applies the change conditioned on ``rev`` with the events recorded in the same
transaction (the transactional outbox). Route handlers stay thin: parse request ->
call service -> ``publish_committed(result)``, which publishes the recorded events and
clears them; anything left is published by the outbox sweeper.

User commands pass the ``expected_rev`` the caller read; a mismatch is a
:class:`~infra.repositories.RevisionConflict` (409). System commands (connector
storage reconciliation, connector deletion) pass none: they plan against the
current core and retry once on a conflict.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from domain.deletion_reconcile import ChangeKind, ReconcileAction, reconcile
from domain.events import (
    AssetHoldPlaced,
    AssetHoldReleased,
    AssetMovedToTrash,
    AssetRestoredFromTrash,
    AssetStatusChanged,
    AssetUpdated,
)
from domain.lifecycle import (
    DEFAULT_RETENTION_DAYS,
    HoldKind,
    LifecycleRefused,
    LifecycleState,
    RevisionConflict,
    Transition,
    TrashCause,
    lifecycle_of,
    plan_archive,
    plan_place_hold,
    plan_release_hold,
    plan_restore,
    plan_trash,
    plan_unarchive,
    rev_of,
    state_of,
)

from shared_utilities.time_utils import utc_iso

#: How long a trashed asset (and a removed source rendition) is held before it is
#: purged. One constant for both, so the asset trash and the renditions route can never
#: disagree; any hold on the core suspends both purges.
ASSET_TRASH_RETENTION_DAYS = DEFAULT_RETENTION_DAYS
_DAY_SECONDS = 86_400


def trash_hold_elapsed(
    removed_at: str | None,
    *,
    now_epoch: float,
    legal_hold: bool,
    retention_days: int = ASSET_TRASH_RETENTION_DAYS,
) -> bool:
    """Whether something removed at ``removed_at`` (ISO) has served the trash hold.

    The purge rule the asset trash applies (``purge_at = removed + retention``), for
    rows the table's TTL does not expire: never while ``legal_hold`` (any hold on the
    core) is set, and never for a time that does not parse (nothing is purged on a
    guess). A hold of 0 days has always elapsed.
    """
    if legal_hold:
        return False
    if retention_days <= 0:
        return True
    if not removed_at:
        return False
    try:
        removed = datetime.fromisoformat(str(removed_at).replace("Z", "+00:00"))
    except ValueError:
        return False
    if removed.tzinfo is None:
        return False
    return removed.timestamp() + retention_days * _DAY_SECONDS <= now_epoch


class AssetCoreRepository(Protocol):
    """Port for the asset-core persistence operations these services need."""

    def find_meta_core(self, tenant_id: str, asset_id: str) -> dict[str, Any] | None: ...

    def apply_lifecycle(
        self,
        tenant_id: str,
        asset_id: str,
        *,
        expected_rev: int,
        updates: dict[str, Any],
        hold_row: dict[str, Any] | None = ...,
        release_hold: tuple[str, dict[str, Any]] | None = ...,
        outbox: list[Any] | None = ...,
    ) -> dict[str, Any]: ...

    def record_events(self, events: list[Any]) -> list[Any]:
        """Envelope events for the outbox (opaque entries passed back to ``apply_lifecycle``)."""
        ...


class AssetNotFoundForTrash(ValueError):
    """The asset does not exist in this tenant. A ``ValueError`` for existing callers."""

    def __init__(self, asset_id: str) -> None:
        super().__init__(f"Asset {asset_id} not found")
        self.asset_id = asset_id


class AssetNotDeletable(LifecycleRefused):
    """The asset's lifecycle state does not allow moving it to trash.

    Carries ``status`` (the current state) so a caller can say WHY in its own words.
    """

    def __init__(self, asset_id: str, status: str) -> None:
        super().__init__("trash", status, f"Cannot delete asset in {status} status")
        self.asset_id = asset_id
        self.status = status


@dataclass
class TrashResult:
    core: dict[str, Any]
    events: list[Any] = field(default_factory=list)
    changed: bool = True
    #: The outbox entries recorded with the change, for ``publish_committed``.
    outbox: list[Any] = field(default_factory=list)


EventBuilder = Callable[[dict[str, Any], dict[str, Any], "Transition"], list[Any]]


def projected_core(core: dict[str, Any], transition: Transition) -> dict[str, Any]:
    """The core ``apply_lifecycle`` will write: updates applied, ``rev`` incremented.

    A ``None`` update removes the attribute, as the repository does. Events are built
    from this before the write so they can be recorded in the same transaction.
    """
    out = {**core}
    for key, value in transition.updates.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = value
    out["rev"] = rev_of(core) + 1
    return out


#: Lifecycle commands a conflict is retried for when the caller named no ``rev``.
_SYSTEM_RETRIES = 1


def _run(
    repo: AssetCoreRepository,
    tenant_id: str,
    asset_id: str,
    plan: Callable[[dict[str, Any]], Transition],
    *,
    expected_rev: int | None,
    events: EventBuilder,
) -> TrashResult:
    """Read, plan and apply one lifecycle change with its events recorded in the write.

    With ``expected_rev`` the caller's revision must match the stored one; a
    mismatch raises ``RevisionConflict`` before or at the write. Without it the
    command plans against the current core and retries once on a conflict. A no-op
    writes nothing and records no event.
    """
    attempts = 0
    while True:
        core = repo.find_meta_core(tenant_id, asset_id)
        if core is None:
            raise AssetNotFoundForTrash(asset_id)
        if expected_rev is not None and rev_of(core) != int(expected_rev):
            raise RevisionConflict(asset_id, int(expected_rev))
        transition = plan(core)
        if transition.noop:
            return TrashResult(core=core, events=[], changed=False)
        built = events(core, projected_core(core, transition), transition)
        entries = repo.record_events(built) if built else []
        release = None
        if transition.command == "release_hold":
            release = (
                transition.details.get("hold_id"),
                {
                    "released_by": transition.details.get("released_by"),
                    "released_at": transition.details.get("released_at"),
                },
            )
        try:
            updated = repo.apply_lifecycle(
                tenant_id,
                asset_id,
                expected_rev=rev_of(core),
                updates=transition.updates,
                hold_row=transition.hold_row,
                release_hold=release,
                outbox=entries,
            )
        except RevisionConflict:
            if expected_rev is not None or attempts >= _SYSTEM_RETRIES:
                raise
            attempts += 1
            continue
        return TrashResult(core=updated, events=built, outbox=list(entries or []))


def _state_event(asset_id, tenant_id, transition: Transition, actor: str, rev: int, reason=""):
    return AssetStatusChanged(
        asset_id=asset_id,
        tenant_id=tenant_id,
        before=transition.before,
        after=transition.after,
        reason=reason or "",
        changed_by=actor,
        rev=rev,
    )


def move_to_trash(
    repo: AssetCoreRepository,
    tenant_id: str,
    asset_id: str,
    user_id: str,
    *,
    reason: str | None = None,
    retention_days: int = ASSET_TRASH_RETENTION_DAYS,
    cause: TrashCause = TrashCause.USER,
    expected_rev: int | None = None,
) -> TrashResult:
    """Move an active or archived asset to trash. Idempotent if already trashed.

    ``purge_after`` is ``now + retention_days`` except for a source delete marker,
    which is reversible and never scheduled. The purge TTL is derived from the state,
    the holds and ``purge_after`` in the same write, so a held asset is never armed.

    Raises:
        AssetNotFoundForTrash: asset not found.
        AssetNotDeletable: the asset is purging (or otherwise not trashable).
        RevisionConflict: ``expected_rev`` no longer matches.
    """
    now_iso, now_epoch = utc_iso(), int(time.time())

    def plan(core):
        try:
            return plan_trash(
                core,
                actor=user_id,
                now_iso=now_iso,
                now_epoch=now_epoch,
                cause=cause,
                reason=reason,
                retention_days=retention_days,
            )
        except LifecycleRefused as exc:
            raise AssetNotDeletable(asset_id, exc.state) from exc

    def events(_core, after, t):
        details = lifecycle_of(after)
        return [
            AssetMovedToTrash(
                asset_id=asset_id,
                tenant_id=tenant_id,
                previous_status=t.before,
                scheduled_purge_at=str(details.get("purge_after") or ""),
                deleted_by=user_id,
                cause=str(details.get("cause") or ""),
                rev=rev_of(after),
            )
        ]

    return _run(repo, tenant_id, asset_id, plan, expected_rev=expected_rev, events=events)


def restore_from_trash(
    repo: AssetCoreRepository,
    tenant_id: str,
    asset_id: str,
    user_id: str,
    *,
    expected_rev: int | None = None,
    only_cause: TrashCause | None = None,
) -> TrashResult:
    """Restore a trashed asset to the state it was trashed from; clears the purge TTL.

    Raises:
        AssetNotFoundForTrash: asset not found.
        LifecycleRefused: the asset is not trashed.
        RevisionConflict: ``expected_rev`` no longer matches.
    """
    now_iso = utc_iso()
    return _run(
        repo,
        tenant_id,
        asset_id,
        lambda core: plan_restore(core, actor=user_id, now_iso=now_iso, only_cause=only_cause),
        expected_rev=expected_rev,
        events=lambda _core, after, t: [
            AssetRestoredFromTrash(
                asset_id=asset_id,
                tenant_id=tenant_id,
                restored_status=t.after,
                restored_by=user_id,
                rev=rev_of(after),
            )
        ],
    )


def archive_asset(
    repo: AssetCoreRepository,
    tenant_id: str,
    asset_id: str,
    user_id: str,
    *,
    reason: str | None = None,
    expected_rev: int | None = None,
) -> TrashResult:
    now_iso = utc_iso()
    return _run(
        repo,
        tenant_id,
        asset_id,
        lambda core: plan_archive(core, actor=user_id, now_iso=now_iso, reason=reason),
        expected_rev=expected_rev,
        events=lambda _core, after, t: [
            _state_event(asset_id, tenant_id, t, user_id, rev_of(after), reason or "")
        ],
    )


def unarchive_asset(
    repo: AssetCoreRepository,
    tenant_id: str,
    asset_id: str,
    user_id: str,
    *,
    expected_rev: int | None = None,
) -> TrashResult:
    now_iso = utc_iso()
    return _run(
        repo,
        tenant_id,
        asset_id,
        lambda core: plan_unarchive(core, actor=user_id, now_iso=now_iso),
        expected_rev=expected_rev,
        events=lambda _core, after, t: [
            _state_event(asset_id, tenant_id, t, user_id, rev_of(after))
        ],
    )


def place_hold(
    repo: AssetCoreRepository,
    tenant_id: str,
    asset_id: str,
    user_id: str,
    *,
    hold_id: str,
    kind: HoldKind,
    reason: str,
    reference: str | None,
    expected_rev: int | None = None,
) -> TrashResult:
    """Place a named hold (idempotent by ``hold_id``). Clears any armed purge."""
    now_iso = utc_iso()
    return _run(
        repo,
        tenant_id,
        asset_id,
        lambda core: plan_place_hold(
            core,
            hold_id=hold_id,
            kind=kind,
            reason=reason,
            reference=reference,
            actor=user_id,
            now_iso=now_iso,
        ),
        expected_rev=expected_rev,
        events=lambda _core, after, _t: [
            AssetHoldPlaced(
                asset_id=asset_id,
                tenant_id=tenant_id,
                hold_id=hold_id,
                kind=kind.value,
                placed_by=user_id,
                rev=rev_of(after),
            )
        ],
    )


def release_hold(
    repo: AssetCoreRepository,
    tenant_id: str,
    asset_id: str,
    user_id: str,
    *,
    hold_id: str,
    expected_rev: int | None = None,
) -> TrashResult:
    """Release a hold. Releasing the last one re-arms purge no sooner than 24 h on."""
    now_iso, now_epoch = utc_iso(), int(time.time())

    def plan(core):
        t = plan_release_hold(
            core, hold_id=hold_id, actor=user_id, now_iso=now_iso, now_epoch=now_epoch
        )
        t.details["hold_id"] = hold_id
        return t

    return _run(
        repo,
        tenant_id,
        asset_id,
        plan,
        expected_rev=expected_rev,
        events=lambda _core, after, t: [
            AssetHoldReleased(
                asset_id=asset_id,
                tenant_id=tenant_id,
                hold_id=hold_id,
                kind=str(t.details.get("kind") or ""),
                released_by=user_id,
                rev=rev_of(after),
            )
        ],
    )


def rename_asset(
    repo: AssetCoreRepository,
    tenant_id: str,
    asset_id: str,
    user_id: str,
    *,
    expected_rev: int | None,
    title: str,
) -> TrashResult:
    """Change the asset's title. Allowed only while the asset is active; bumps ``rev``.

    Description and tags are ``descriptive.base`` metadata, written through the
    metadata plane (``domain.base_metadata``), not here.
    """
    now_iso = utc_iso()

    def plan(core):
        state = state_of(core)
        if state is not LifecycleState.ACTIVE:
            raise LifecycleRefused("edit", state.value)
        updates: dict[str, Any] = {"title": title, "updated_by": user_id, "updated_at": now_iso}
        return Transition(
            "rename", state.value, state.value, updates, noop=core.get("title") == title
        )

    # The title is core identity, not a metadata namespace: AssetUpdated is what the
    # graph and read-plane projections (and the search rebuild) refresh from.
    return _run(
        repo,
        tenant_id,
        asset_id,
        plan,
        expected_rev=expected_rev,
        events=lambda _core, after, _t: [
            AssetUpdated(
                asset_id=asset_id,
                tenant_id=tenant_id,
                title=after.get("title") or "",
                updated_fields=["title"],
                updated_by=user_id,
            )
        ],
    )


def reconcile_source_deletion(
    repo: AssetCoreRepository,
    tenant_id: str,
    asset_id: str,
    user_id: str,
    *,
    representations: list[dict],
    locations: list[dict],
    change_kind: ChangeKind,
) -> TrashResult:
    """Apply the event-driven trash/restore effect of a per-Location storage change.

    Given the POST-change tree it trashes the asset when its last ``source/original``
    Location's bytes are gone (reversibly for a delete marker, purgeably for byte
    removal) or restores it when a delete-marker'd object reappears — and only a
    trash whose cause was that delete marker. Returns an empty result on no-op.
    """
    core = repo.find_meta_core(tenant_id, asset_id)
    if core is None:
        return TrashResult(core={}, events=[], changed=False)

    action = reconcile(
        representations=representations,
        locations=locations,
        change_kind=change_kind,
        asset_status=state_of(core).value,
        tombstone_cause=lifecycle_of(core).get("cause"),
    )
    if action is ReconcileAction.TOMBSTONE_REVERSIBLE:
        return move_to_trash(
            repo,
            tenant_id,
            asset_id,
            user_id,
            reason="source_delete_marker",
            cause=TrashCause.SOURCE_DELETE_MARKER,
        )
    if action is ReconcileAction.TOMBSTONE_PURGEABLE:
        return move_to_trash(
            repo,
            tenant_id,
            asset_id,
            user_id,
            reason="source_bytes_removed",
            cause=TrashCause.SOURCE_DELETED,
        )
    if action is ReconcileAction.RESTORE:
        return restore_from_trash(
            repo, tenant_id, asset_id, user_id, only_cause=TrashCause.SOURCE_DELETE_MARKER
        )
    return TrashResult(core=core, events=[], changed=False)
