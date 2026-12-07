"""Index paths go, stored values stay.

The two halves of profile removal deliberately disagree, and the disagreement is the
design: retaining the index path leaves an asset matching filters for a profile it no
longer has, while deleting the stored values makes re-adding the profile silently lossy.
"""

from __future__ import annotations

import pytest
from domain.path_removal import (
    PathDisposition,
    plan_path_removal,
    reindex_required,
)


def _plan(paths, remaining=None):
    return plan_path_removal(
        "prf-removed",
        paths_of_profile=paths,
        paths_of_remaining_profiles=remaining or {},
    )


class TestPathsLeaveTheIndex:
    def test_an_exclusively_owned_path_is_removed(self) -> None:
        plan = _plan(["editorial.dateline"])
        assert plan.removed == ("editorial.dateline",)

    def test_the_disposition_says_removed(self) -> None:
        plan = _plan(["a"])
        assert plan.paths[0].disposition is PathDisposition.REMOVED
        assert plan.paths[0].stops_being_projected is True

    def test_duplicate_paths_collapse(self) -> None:
        assert _plan(["a", "a", "b"]).removed == ("a", "b")

    def test_a_profile_mounting_nothing_removes_nothing(self) -> None:
        assert _plan([]).removed == ()


class TestSharedPathsAreRetained:
    def test_a_path_a_remaining_profile_also_mounts_stays(self) -> None:
        """Composition unions, so two profiles legitimately mount the same path.

        Removing it because one of its two owners went away breaks the other one, and
        the symptom is a filter on a field the remaining profile still advertises,
        quietly returning nothing.
        """
        plan = _plan(["shared"], {"prf-other": ["shared"]})
        assert plan.removed == ()
        assert plan.retained == ("shared",)

    def test_the_retaining_profiles_are_named(self) -> None:
        plan = _plan(["shared"], {"prf-b": ["shared"], "prf-a": ["shared"]})
        assert plan.paths[0].retained_by == ("prf-a", "prf-b")

    def test_retained_by_is_empty_exactly_when_removed(self) -> None:
        plan = _plan(["gone", "shared"], {"prf-other": ["shared"]})
        for path in plan.paths:
            assert bool(path.retained_by) is (not path.stops_being_projected)

    def test_a_mixed_profile_splits_correctly(self) -> None:
        plan = _plan(["only-mine", "shared"], {"prf-other": ["shared", "theirs"]})
        assert plan.removed == ("only-mine",)
        assert plan.retained == ("shared",)

    def test_an_all_shared_profile_is_an_explicit_noop(self) -> None:
        """A real state — distinguishable from "nothing was computed", which is what a
        bare empty list would be."""
        plan = _plan(["a", "b"], {"prf-other": ["a", "b"]})
        assert plan.is_noop is True
        assert len(plan.paths) == 2

    def test_a_real_removal_is_not_a_noop(self) -> None:
        assert _plan(["a"]).is_noop is False


class TestTheRemovedProfileCannotBeItsOwnRetainer:
    def test_including_it_is_refused(self) -> None:
        """Otherwise every path looks shared and the removal silently becomes a no-op —
        a total failure of the story, so it is checked rather than trusted."""
        with pytest.raises(ValueError, match="being removed"):
            plan_path_removal(
                "prf-removed",
                paths_of_profile=["a"],
                paths_of_remaining_profiles={"prf-removed": ["a"]},
            )

    def test_other_profiles_are_fine(self) -> None:
        assert _plan(["a"], {"prf-other": ["a"]}).retained == ("a",)


class TestThePairingWith47IsStated:
    def test_stored_values_are_retained(self) -> None:
        """Removing a profile is an organisational act; the data was still true, and
        re-adding the profile must bring it back."""
        assert _plan(["a"]).stored_values_retained is True

    def test_the_mapping_is_not_reclaimed(self) -> None:
        """Same reason as 5.7's unpick: Lucene mappings are immutable, so "removing the
        path" means removing it from the PROJECTION and the OFFER, not the index."""
        assert _plan(["a"]).mapping_reclaimed is False

    def test_both_are_fields_not_documentation(self) -> None:
        """A caller rendering this plan has to handle the asymmetry, which is the
        difference between the pairing being STATED and being ASSUMED."""
        fields = set(_plan(["a"]).__dataclass_fields__)
        assert {"stored_values_retained", "mapping_reclaimed"} <= fields


class TestRemovalNeedsNoReindex:
    def test_it_does_not(self) -> None:
        """Existing documents keep the value until next written, and that is acceptable
        because the OFFER is withdrawn — nothing can filter on it, so a stale value is
        unreachable rather than wrong."""
        assert reindex_required(_plan(["a"])) is False
