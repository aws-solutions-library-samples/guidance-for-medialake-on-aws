"""Index path removal when a schema profile is removed.

This is the **search-plane half** of profile removal, and it pairs with the
value retention. The two halves deliberately disagree, and the disagreement is the
design:

=========== ============================ ==================================
Plane       On profile removal           Why
=========== ============================ ==================================
Stored      values are **retained**      removing a profile is an
            (4.7, inactive namespace)    organisational act; the data was
                                         still true, and re-adding the
                                         profile must bring it back
Indexed     paths are **removed**        a retained value at a live search
                                         path is a filter hit on a field
                                         the asset no longer declares
=========== ============================ ==================================

Getting this pairing wrong in either direction produces a specific, quiet failure:

* **Retaining the index path** leaves the asset matching facets and filters for a
  profile it no longer has. The row comes back, the UI cannot explain why, and nothing
  errors.
* **Deleting the stored values** makes re-adding the profile silently lossy. The tenant
  removed a profile, put it back, and their data is gone — with no event that says so.

**The mapping is not reclaimed.** Same reason as for the unpick: Lucene mappings are
immutable, so "removing the path" means removing it from the **projection** (nothing
writes it any more) and from the **offer** (the search profile stops exposing it). The
mapping entry stays. That is a cost that never comes back, which is why it is returned
explicitly rather than left for someone to discover from an index-size graph.

"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "PathDisposition",
    "PathRemovalPlan",
    "RemovedPath",
    "plan_path_removal",
    "reindex_required",
]


class PathDisposition(StrEnum):
    """What happens to one indexed path when a profile is removed."""

    #: Stop projecting it, withdraw the offer, keep the mapping.
    REMOVED = "removed"
    #: Another still-assigned profile also mounts this path, so it stays live. This is
    #: the case that makes removal a **set** operation rather than a per-profile one.
    RETAINED_SHARED = "retained_shared"


@dataclass(frozen=True)
class RemovedPath:
    """One path leaving the search plane."""

    path: str
    disposition: PathDisposition
    #: The profiles still mounting it. Non-empty exactly when ``RETAINED_SHARED``.
    retained_by: tuple[str, ...] = ()

    @property
    def stops_being_projected(self) -> bool:
        return self.disposition is PathDisposition.REMOVED


@dataclass(frozen=True)
class PathRemovalPlan:
    """The full search-plane consequence of removing one profile.

    ``stored_values_retained`` is carried as an always-``True`` field for the same
    reason the unpick's ``mapping_reclaimed`` is always ``False``: a caller rendering
    this plan has to handle the asymmetry, which is the difference between the pairing
    with 4.7 being *stated* and being *assumed*.
    """

    profile_id: str
    paths: tuple[RemovedPath, ...]
    #: Always True. The stored plane retains (4.7); only the index path goes.
    stored_values_retained: bool = True
    #: Always False. Lucene mappings are immutable — the entry stays forever.
    mapping_reclaimed: bool = False

    @property
    def removed(self) -> tuple[str, ...]:
        return tuple(p.path for p in self.paths if p.stops_being_projected)

    @property
    def retained(self) -> tuple[str, ...]:
        return tuple(p.path for p in self.paths if not p.stops_being_projected)

    @property
    def is_noop(self) -> bool:
        """Whether removal changes nothing in the search plane.

        A real state: every path the profile mounted is also mounted by a profile that
        is still assigned. Distinguishable from "nothing was computed", which is what a
        bare empty list would be.
        """
        return not self.removed


def plan_path_removal(
    profile_id: str,
    *,
    paths_of_profile: Iterable[str],
    paths_of_remaining_profiles: dict[str, Iterable[str]],
) -> PathRemovalPlan:
    """Which of a removed profile's paths actually leave the index.

    Args:
        profile_id: the profile being removed.
        paths_of_profile: the paths it mounts.
        paths_of_remaining_profiles: profile id -> paths, for every profile **still
            assigned** after the removal.

    A path mounted by a remaining profile is **retained**, not removed. Composition
    unions, so two profiles legitimately mount the same path; removing it because one
    of its two owners went away would break the other one — and the symptom is a filter
    on a field the remaining profile still advertises, quietly returning nothing.

    ``paths_of_remaining_profiles`` must exclude ``profile_id`` itself. If it does not,
    every path looks shared and the removal becomes a no-op — a silent, total failure
    of the story, so it is checked rather than trusted.
    """
    if profile_id in paths_of_remaining_profiles:
        raise ValueError(
            f"{profile_id!r} appears in paths_of_remaining_profiles. It is the profile "
            "being removed, so every one of its paths would look shared and the removal "
            "would silently become a no-op."
        )

    holders: dict[str, list[str]] = {}
    for other_id, other_paths in paths_of_remaining_profiles.items():
        for path in other_paths:
            holders.setdefault(path, []).append(other_id)

    dispositions: list[RemovedPath] = []
    for path in dict.fromkeys(paths_of_profile):
        retained_by = tuple(sorted(holders.get(path, ())))
        dispositions.append(
            RemovedPath(
                path=path,
                disposition=(
                    PathDisposition.RETAINED_SHARED if retained_by else PathDisposition.REMOVED
                ),
                retained_by=retained_by,
            )
        )

    return PathRemovalPlan(profile_id=profile_id, paths=tuple(dispositions))


def reindex_required(plan: PathRemovalPlan) -> bool:  # noqa: ARG001 - see below
    """Whether removal needs a reindex.

    **No.** Removing a path means the projection stops writing it; existing documents
    keep the value in the index until they are next written, and that is acceptable
    because the *offer* is withdrawn — nothing can filter on it, so a stale value is
    unreachable rather than wrong.

    This is the mirror of the unpick, where promotion **does** need a reindex: adding a
    typed path leaves it mapped-but-empty and a filter on it silently matches nothing.
    Removal has no such window, because the direction of the asymmetry is that stale
    data behind a withdrawn offer is harmless while missing data behind a live offer is
    not.

    ``plan`` is accepted and deliberately unread (hence the ``ARG001`` suppression):
    the answer is a property of *removal*, not of any particular plan, and taking the
    plan keeps the call site honest about what is being asked. A bare constant would be
    imported into contexts where it reads as a global "reindexing is off".
    """
    return False
