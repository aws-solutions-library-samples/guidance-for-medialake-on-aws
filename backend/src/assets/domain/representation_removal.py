"""Remove one representation of an asset, for good.

``POST /assets/<id>/representations/<rep_id>/remove``. Final: the representation's catalog
rows are deleted, and the managed files only it named are deleted shortly after by the
trash purge worker (from the ``RepresentationRemoved`` event, which names them). There is no
restore and no trash.

Refused, with nothing changed:

* the asset is not active (trashed, purging or archived) or is under a hold;
* the representation is a ``source/original``;
* any of its files sits in a connector's own storage (a customer's bucket is never ours to
  delete from, and a removal that left those files would leave the catalog lying).

Every other purpose is allowed, ``master/mezzanine`` included.

Order: the caller's ``rev`` and every refusal are checked first. Then the representation's
child rows go, then ONE transaction bumps the asset's ``rev``, deletes the representation's
META row and records the ``RepresentationRemoved`` event. META goes last, so a failure part
way leaves a representation that still exists and the same request can be retried.
shortcut: a write that bumps ``rev`` between the read and that transaction leaves the
representation without its children and answers 409; retrying with the new ``rev``
finishes the removal. The file list survives that: it is written to the META row
(``removal_managed_files``) before the children go, and the committing try's removal record
names every file any try recorded. The committing transaction also writes the removal record
(``REPREMOVED#<rep>#<rev>``, one per committed remove, :func:`keys.sk_representation_removal`) with that list; the trash
purge worker deletes only what it lists. Upgrade to a single transaction if removals ever race.
"""

from __future__ import annotations

from dataclasses import dataclass

from domain.events import RepresentationRemoved
from domain.lifecycle import (
    LifecycleState,
    RevisionConflict,
    holds_of,
    rev_of,
    state_of,
)
from domain.purposes import SOURCE_ORIGINAL
from domain.services import AssetNotFoundForTrash, TrashResult
from domain.storage_roots import MANAGED_DERIVED, MANAGED_ROOT_IDS

from shared_utilities.time_utils import utc_iso

#: ``details.reason`` values of a refusal (contract C3).
REASON_SOURCE_ORIGINAL = "source_original"
REASON_CONNECTOR_STORAGE = "connector_storage"
REASON_ASSET_STATE = "asset_state"
#: ``state`` an asset under a hold reports, as ``link_as_version`` does.
STATE_HELD = "held"


class RepresentationNotFound(LookupError):
    """The asset has no such representation (an unknown id, another asset's id, or one
    already removed)."""

    def __init__(self, asset_id: str, representation_id: str) -> None:
        self.asset_id = asset_id
        self.representation_id = representation_id
        super().__init__(f"Representation {representation_id} not found on asset {asset_id}")


class RepresentationNotRemovable(ValueError):
    """The removal is refused (409 ``REPRESENTATION_NOT_REMOVABLE``)."""

    def __init__(self, reason: str, message: str, *, state: str | None = None) -> None:
        self.reason = reason
        self.state = state
        super().__init__(message)


class AssetHeld(ValueError):
    """The asset is under a hold (409 ``INVALID_STATE`` with ``state: held``, as a link)."""

    def __init__(self, asset_id: str) -> None:
        self.asset_id = asset_id
        super().__init__(f"asset {asset_id} is under a hold; a representation cannot be removed")


#: The managed files a removal in progress has recorded, kept on the representation's META
#: row from the first try until the try that commits deletes the row.
PENDING_MANAGED_FILES = "removal_managed_files"


@dataclass
class Removal(TrashResult):
    """A committed removal: the updated core, the outbox, and the managed files to delete."""

    representation_id: str = ""
    #: Managed ``(location rows)`` the removed rows named; the route deletes the files
    #: nothing else on the asset still names.
    locations: list[dict] | None = None


def _locations_of(rep_rows: list[dict], versions: list[dict], slots: list[dict]) -> list[dict]:
    """Every location the representation named: live rows, version snapshots, slots."""
    found = [r for r in rep_rows if r.get("entity_type") == "location"]
    for row in (*versions, *slots):
        found.extend(row.get("component_locations") or [])
    return found


def _in_connector_storage(location: dict) -> bool:
    """True unless the location is in a platform-owned bucket (``managed:*`` roots)."""
    root_id = location.get("root_id")
    if root_id:
        return root_id not in MANAGED_ROOT_IDS
    # shortcut: a location row with no root id (never written by this build) is judged by
    # its delivery origin; upgrade by dropping this branch once every writer stamps a root.
    return location.get("origin") != "managed"


def remove_representation(
    repo,
    tenant_id: str,
    asset_id: str,
    representation_id: str,
    user_id: str,
    *,
    expected_rev: int,
    reason: str | None = None,
) -> Removal:
    """Remove one representation. ``repo`` is the :class:`AssetRepository`.

    Raises:
        AssetNotFoundForTrash: the asset does not exist.
        RevisionConflict: ``expected_rev`` is not the asset's revision.
        RepresentationNotRemovable: asset state, source/original or connector storage.
        AssetHeld: the asset is under a hold.
        RepresentationNotFound: the asset has no such representation.
    """
    core = repo.find_meta_core(tenant_id, asset_id)
    if core is None:
        raise AssetNotFoundForTrash(asset_id)
    if rev_of(core) != int(expected_rev):
        raise RevisionConflict(asset_id, int(expected_rev))
    state = state_of(core)
    if state is not LifecycleState.ACTIVE:
        raise RepresentationNotRemovable(
            REASON_ASSET_STATE,
            f"Cannot remove a representation of an asset that is {state.value}",
            state=state.value,
        )
    if holds_of(core):
        raise AssetHeld(asset_id)

    rep = repo.get_representation(tenant_id, asset_id, representation_id)
    if rep is None:
        raise RepresentationNotFound(asset_id, representation_id)
    purposes = [str(p) for p in rep.get("purposes") or []]
    if SOURCE_ORIGINAL in purposes:
        raise RepresentationNotRemovable(
            REASON_SOURCE_ORIGINAL, "The source/original representation cannot be removed"
        )
    locations = _locations_of(
        repo.get_representation_subtree(tenant_id, asset_id, representation_id),
        repo.list_representation_versions(tenant_id, asset_id, representation_id),
        repo.list_derivative_slots(tenant_id, asset_id, representation_id),
    )
    if any(_in_connector_storage(loc) for loc in locations):
        raise RepresentationNotRemovable(
            REASON_CONNECTOR_STORAGE,
            "A representation with files in a connector's storage cannot be removed",
        )

    managed = [loc for loc in locations if loc.get("root_id") == MANAGED_DERIVED]
    # The child rows go before the transaction that checks rev, so after a conflict a retry
    # cannot read them again. The file list is kept on the META row first (it is deleted
    # last), and every try adds to it, so the event of the try that commits names them all.
    managed_files = sorted(
        {str(loc["uri"]) for loc in managed if loc.get("uri")}
        | {str(u) for u in rep.get(PENDING_MANAGED_FILES) or [] if u}
    )
    if managed_files != sorted(rep.get(PENDING_MANAGED_FILES) or []):
        repo.update_representation(
            tenant_id, asset_id, representation_id, {PENDING_MANAGED_FILES: managed_files}
        )
    now_iso = utc_iso()
    event = RepresentationRemoved(
        asset_id=asset_id,
        tenant_id=tenant_id,
        representation_id=representation_id,
        purposes=purposes,
        removed_by=user_id,
        reason=reason or "",
        rev=rev_of(core) + 1,
    )
    outbox = repo.record_events([event])
    repo.delete_representation_rows(tenant_id, asset_id, representation_id, keep_meta=True)
    updated = repo.apply_lifecycle(
        tenant_id,
        asset_id,
        expected_rev=rev_of(core),
        updates={"updated_by": user_id, "updated_at": now_iso},
        outbox=outbox,
        extra_items=[
            repo.representation_meta_delete(tenant_id, asset_id, representation_id),
            # The proof the remove committed, and the only list the purge worker deletes.
            *(
                [
                    repo.representation_removal_put(
                        tenant_id, asset_id, representation_id, event.rev, managed_files, now_iso
                    )
                ]
                if managed_files
                else []
            ),
        ],
    )
    return Removal(
        core=updated,
        events=[event],
        outbox=list(outbox or []),
        representation_id=representation_id,
        locations=managed,
    )
