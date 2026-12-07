"""Schema-profile-edit structural co-occurrence check.

This is **the only validation gap that can invalidate already-valid data**, and the
reason is that every other check is answerable from one artifact. Here, each profile is
individually valid and the conflict exists only in their *combination*: `episodic` mounts
block A at ``editorial.dateline``, `news` mounts block B at the same path, and neither
profile is wrong. An asset assigned both now has two different blocks claiming one path,
and the data that was valid a moment ago is not.

**Structural only.** There are three moments and this check owns exactly one:

============================================= ================================= =========
Moment                                        Answerable from                   Owner
============================================= ================================= =========
two profiles collide at a path                the profile records               here
attaching `news` to an asset whose `dateline` **that asset's values**, in a      assignment
is already empty                              different store                   -time
assets already assigned when the edit lands   a repair pass over instances      later
============================================= ================================= =========

The second moment is **not** answerable by a reverse-dependency query over profile sets,
however tempting the shape looks: it needs the asset's stored values, which live in a
different store from the schema records. Conflating them would produce a check that
appears to cover instance validity and silently does not — the worst of the three
outcomes, because it would be trusted.

**Necessary but not sufficient without the corrected cache key.** Before that key, a
*correct* edit passes this check and still does not take effect, because the compiled
artifact cache cannot see the mount-table change. So this check being green is not
evidence the edit is live.

"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from domain.errors import CoOccurringProfileConflictError

__all__ = [
    "CoOccurrenceConflict",
    "CoOccurrenceVerdict",
    "ConflictClass",
    "ProfileSelector",
    "ProposedMount",
    "assert_edit_accepted",
    "assignable_sets",
    "check_profile_edit",
    "conflicting_sets",
]


class ConflictClass(StrEnum):
    """Why a co-occurring pair cannot both be assigned.

    ``PATH_CLAIMED_BY_DIFFERENT_BLOCK`` is the structural case. The second is separated
    from it because the remedy differs: a different *block* at one path is an authoring
    decision to reconcile, while the same block at a *different major* is a pin to
    advance — and telling someone to reconcile two blocks when they actually need to
    move a pin sends them to rewrite a profile that is fine.
    """

    PATH_CLAIMED_BY_DIFFERENT_BLOCK = "pathClaimedByDifferentBlock"
    PATH_CLAIMED_AT_DIFFERENT_MAJOR = "pathClaimedAtDifferentMajor"


@dataclass(frozen=True)
class ProposedMount:
    """The mount being added or changed by the edit under review."""

    profile_id: str
    path: str
    block_id: str
    pinned_major: int


@dataclass(frozen=True)
class CoOccurrenceConflict:
    """One concrete collision, named down to the co-occurring profile and the path."""

    conflict_class: ConflictClass
    path: str
    editing_profile_id: str
    editing_block_id: str
    co_occurring_profile_id: str
    co_occurring_block_id: str
    #: The assigned sets that put the two together. Empty is impossible — a conflict
    #: with no witnessing set would mean the check ran over hypotheticals.
    witnessing_sets: tuple[frozenset[str], ...]

    @property
    def detail(self) -> str:
        if self.conflict_class is ConflictClass.PATH_CLAIMED_AT_DIFFERENT_MAJOR:
            return (
                f"profile {self.editing_profile_id!r} would mount "
                f"{self.editing_block_id!r} at {self.path!r}, and co-occurring profile "
                f"{self.co_occurring_profile_id!r} already mounts the same block at a "
                "different major there. Advance one of the pins rather than changing "
                "either profile's shape."
            )
        return (
            f"profile {self.editing_profile_id!r} would mount "
            f"{self.editing_block_id!r} at {self.path!r}, and co-occurring profile "
            f"{self.co_occurring_profile_id!r} already mounts "
            f"{self.co_occurring_block_id!r} there. Each profile is individually valid; "
            "an asset assigned both would have two blocks claiming one path, which "
            "invalidates data that is valid today."
        )


@dataclass(frozen=True)
class CoOccurrenceVerdict:
    """Whether the edit may be accepted.

    ``instance_validation_required`` is carried **True** whenever the edit is accepted,
    because passing the structural check is not passing instance validity. It exists so a caller cannot
    read `accepted` and conclude the edit is safe for existing assets — that is the
    second moment, and it is somebody else's check.
    """

    accepted: bool
    conflicts: tuple[CoOccurrenceConflict, ...] = ()
    instance_validation_required: bool = True
    #: Set when the co-occurrence data was incomplete. An accepted verdict computed from
    #: a partial set of assignments is not an acceptance; it is an unknown.
    truncated: bool = False

    def __post_init__(self) -> None:
        if self.truncated and self.accepted:
            raise ValueError(
                "an edit cannot be accepted from truncated co-occurrence data: the "
                "collision this check exists to find may be in the part that was not "
                "read, and a silent pass is indistinguishable from a real one."
            )

    @property
    def messages(self) -> tuple[str, ...]:
        return tuple(conflict.detail for conflict in self.conflicts)


def conflicting_sets(
    profile_id: str,
    co_occurring_profile_id: str,
    assigned_sets: Iterable[Iterable[str]],
) -> tuple[frozenset[str], ...]:
    """The in-use sets containing **both** profiles.

    "In use" is load-bearing. The question is which sets are *assigned to assets*, not
    which combinations are expressible: a check over all possible pairings refuses edits
    no asset can be affected by, and an authoring gate that refuses safe edits is one
    that gets bypassed.
    """
    seen: set[frozenset[str]] = set()
    for raw in assigned_sets:
        candidate = frozenset(raw)
        if {profile_id, co_occurring_profile_id} <= candidate:
            seen.add(candidate)
    return tuple(sorted(seen, key=lambda s: tuple(sorted(s))))


def check_profile_edit(
    proposed: ProposedMount,
    *,
    mounts_by_profile: dict[str, Iterable[tuple[str, str, int]]],
    assigned_sets: Iterable[Iterable[str]],
    truncated: bool = False,
) -> CoOccurrenceVerdict:
    """Whether ``proposed`` can be added without invalidating assigned assets.

    Args:
        proposed: the mount the edit would add.
        mounts_by_profile: profile id -> iterable of ``(path, block_id, pinned_major)``.
        assigned_sets: the profile sets actually assigned to assets.
        truncated: the caller could not read every assignment.

    Only profiles that **co-occur with the editing profile in an assigned set** are
    examined. A profile that mounts a different block at the same path and is never
    assigned alongside this one is not a conflict, and reporting it would be the
    over-strict failure described in :func:`conflicting_sets`.
    """
    assignments = [frozenset(raw) for raw in assigned_sets]
    co_occurring = {
        member
        for candidate in assignments
        if proposed.profile_id in candidate
        for member in candidate
        if member != proposed.profile_id
    }

    conflicts: list[CoOccurrenceConflict] = []
    for other_id in sorted(co_occurring):
        for path, block_id, major in mounts_by_profile.get(other_id, ()):
            if path != proposed.path:
                continue
            if block_id == proposed.block_id and major == proposed.pinned_major:
                # The same block at the same major is not a conflict: composition unions,
                # so two profiles agreeing on a mount is the normal shared case.
                continue
            conflict_class = (
                ConflictClass.PATH_CLAIMED_AT_DIFFERENT_MAJOR
                if block_id == proposed.block_id
                else ConflictClass.PATH_CLAIMED_BY_DIFFERENT_BLOCK
            )
            conflicts.append(
                CoOccurrenceConflict(
                    conflict_class=conflict_class,
                    path=path,
                    editing_profile_id=proposed.profile_id,
                    editing_block_id=proposed.block_id,
                    co_occurring_profile_id=other_id,
                    co_occurring_block_id=block_id,
                    witnessing_sets=conflicting_sets(proposed.profile_id, other_id, assignments),
                )
            )

    if truncated:
        return CoOccurrenceVerdict(accepted=False, conflicts=tuple(conflicts), truncated=True)
    return CoOccurrenceVerdict(accepted=not conflicts, conflicts=tuple(conflicts))


@dataclass(frozen=True)
class ProfileSelector:
    """What decides whether a profile can reach an instance: its axis binding."""

    profile_id: str
    axis_id: str = ""
    axis_value: str = ""


def assignable_sets(
    editing: ProfileSelector,
    others: Iterable[ProfileSelector],
    *,
    exclusive_axis_ids: frozenset[str],
) -> tuple[frozenset[str], ...]:
    """The two-profile sets the editing profile can share with an instance.

    **This stands in for "the sets assigned to assets", and it is broader on purpose.**
    The schema service has no store of which profile sets instances carry: assignment
    happens in the owning domain, and the reverse-dependency rows that were meant to record
    it were never written. What the profile records do
    answer is which pairs *can* meet. An exclusive axis carries one value per instance
    (class 6, ``SCHEMA-058``), so two profiles bound to different values of one exclusive
    axis never co-occur; every other pair can. Refusing an edit for a pair that could meet
    but has not yet is the safe side: the other side is the data-invalidating collision
    this check exists for.
    """
    sets: list[frozenset[str]] = []
    for other in others:
        if other.profile_id == editing.profile_id:
            continue
        mutually_exclusive = (
            bool(editing.axis_id)
            and editing.axis_id == other.axis_id
            and editing.axis_id in exclusive_axis_ids
            and editing.axis_value != other.axis_value
        )
        if not mutually_exclusive:
            sets.append(frozenset({editing.profile_id, other.profile_id}))
    return tuple(sorted(set(sets), key=lambda s: tuple(sorted(s))))


def assert_edit_accepted(verdicts: Iterable[CoOccurrenceVerdict]) -> None:
    """Raise ``SCHEMA-051`` for the first verdict that refuses the edit.

    The adapter between this module's verdicts and the HTTP error taxonomy: a route checks
    one verdict per mount it adds or changes, and every conflict is named in the message so
    an author sees both profiles and the contested path.
    """
    conflicts: list[CoOccurrenceConflict] = []
    truncated = False
    for verdict in verdicts:
        if verdict.accepted:
            continue
        conflicts.extend(verdict.conflicts)
        truncated = truncated or verdict.truncated
    if conflicts:
        raise CoOccurringProfileConflictError(
            "; ".join(conflict.detail for conflict in conflicts) + " (SCHEMA-051)."
        )
    if truncated:
        raise CoOccurringProfileConflictError(
            "The co-occurring profiles could not all be read, so the edit cannot be shown "
            "not to collide with one (SCHEMA-051)."
        )
