"""The structural co-occurrence check, and its wiring adapter.

The only gap that can invalidate **already-valid** data, because each profile is
individually valid and the conflict lives in the combination. The 7.3 impact report
that shared this file was deleted as unread.

Traceability: B3; story 7.4.
"""

from __future__ import annotations

import pytest
from domain.co_occurrence import (
    ConflictClass,
    CoOccurrenceVerdict,
    ProfileSelector,
    ProposedMount,
    assert_edit_accepted,
    assignable_sets,
    check_profile_edit,
    conflicting_sets,
)
from domain.errors import CoOccurringProfileConflictError

# --------------------------------------------------------------------------- #
# The B3 case, exactly as the AC states it
# --------------------------------------------------------------------------- #


class TestTheB3Case:
    def test_adding_a_mount_is_rejected_when_a_co_occurring_profile_claims_the_path(
        self,
    ) -> None:
        """Even though each profile is individually valid."""
        verdict = check_profile_edit(
            ProposedMount(
                profile_id="episodic", path="editorial.dateline", block_id="blk-A", pinned_major=1
            ),
            mounts_by_profile={"news": [("editorial.dateline", "blk-B", 1)]},
            assigned_sets=[{"episodic", "news"}],
        )
        assert verdict.accepted is False
        assert verdict.conflicts[0].conflict_class is (
            ConflictClass.PATH_CLAIMED_BY_DIFFERENT_BLOCK
        )

    def test_the_message_names_both_profiles_the_path_and_the_consequence(self) -> None:
        verdict = check_profile_edit(
            ProposedMount(
                profile_id="episodic", path="editorial.dateline", block_id="blk-A", pinned_major=1
            ),
            mounts_by_profile={"news": [("editorial.dateline", "blk-B", 1)]},
            assigned_sets=[{"episodic", "news"}],
        )
        message = verdict.messages[0]
        assert "episodic" in message and "news" in message
        assert "editorial.dateline" in message
        assert "individually valid" in message
        assert "invalidates data that is valid today" in message

    def test_the_witnessing_set_is_recorded(self) -> None:
        """A conflict with no witnessing set would mean the check ran over hypotheticals."""
        verdict = check_profile_edit(
            ProposedMount(profile_id="episodic", path="p", block_id="blk-A", pinned_major=1),
            mounts_by_profile={"news": [("p", "blk-B", 1)]},
            assigned_sets=[{"episodic", "news"}],
        )
        assert verdict.conflicts[0].witnessing_sets == (frozenset({"episodic", "news"}),)

    def test_a_different_path_is_no_conflict(self) -> None:
        verdict = check_profile_edit(
            ProposedMount(profile_id="episodic", path="a", block_id="blk-A", pinned_major=1),
            mounts_by_profile={"news": [("b", "blk-B", 1)]},
            assigned_sets=[{"episodic", "news"}],
        )
        assert verdict.accepted is True

    def test_the_same_block_at_the_same_major_is_no_conflict(self) -> None:
        """Composition unions, so two profiles agreeing on a mount is the normal shared
        case — refusing it would make sharing a block impossible."""
        verdict = check_profile_edit(
            ProposedMount(profile_id="episodic", path="p", block_id="blk-A", pinned_major=1),
            mounts_by_profile={"news": [("p", "blk-A", 1)]},
            assigned_sets=[{"episodic", "news"}],
        )
        assert verdict.accepted is True

    def test_the_same_block_at_a_different_major_is_its_own_conflict_class(self) -> None:
        """The remedy differs: telling someone to reconcile two blocks when they need to
        move a pin sends them to rewrite a profile that is fine."""
        verdict = check_profile_edit(
            ProposedMount(profile_id="episodic", path="p", block_id="blk-A", pinned_major=2),
            mounts_by_profile={"news": [("p", "blk-A", 1)]},
            assigned_sets=[{"episodic", "news"}],
        )
        assert verdict.conflicts[0].conflict_class is (
            ConflictClass.PATH_CLAIMED_AT_DIFFERENT_MAJOR
        )
        assert "Advance one of the pins" in verdict.messages[0]


class TestInUseIsLoadBearing:
    def test_a_profile_never_assigned_alongside_is_not_a_conflict(self) -> None:
        """A check over all POSSIBLE pairings refuses edits no asset can be affected by,
        and an authoring gate that refuses safe edits is one that gets bypassed."""
        verdict = check_profile_edit(
            ProposedMount(profile_id="episodic", path="p", block_id="blk-A", pinned_major=1),
            mounts_by_profile={"news": [("p", "blk-B", 1)]},
            assigned_sets=[{"episodic"}, {"news"}],
        )
        assert verdict.accepted is True

    def test_no_assignments_at_all_accepts_the_edit(self) -> None:
        verdict = check_profile_edit(
            ProposedMount(profile_id="episodic", path="p", block_id="blk-A", pinned_major=1),
            mounts_by_profile={"news": [("p", "blk-B", 1)]},
            assigned_sets=[],
        )
        assert verdict.accepted is True

    def test_conflicting_sets_finds_only_sets_with_both(self) -> None:
        found = conflicting_sets(
            "episodic",
            "news",
            [{"episodic", "news"}, {"episodic"}, {"news", "sports"}],
        )
        assert found == (frozenset({"episodic", "news"}),)


class TestStructuralOnly:
    """E5 has three moments and this story owns exactly one."""

    def test_an_accepted_verdict_still_requires_instance_validation(self) -> None:
        """Passing the structural check is not passing E5. The flag exists so a caller
        cannot read `accepted` and conclude the edit is safe for existing assets."""
        verdict = check_profile_edit(
            ProposedMount(profile_id="episodic", path="p", block_id="blk-A", pinned_major=1),
            mounts_by_profile={},
            assigned_sets=[],
        )
        assert verdict.accepted is True
        assert verdict.instance_validation_required is True

    def test_the_check_takes_no_instance_values_as_input(self) -> None:
        """ "Attaching `news` to an asset whose `dateline` is empty" needs that asset's
        VALUES, from a different store. A check that appeared to cover instance validity
        and silently did not would be the worst outcome, because it would be trusted.

        Asserted on the SIGNATURE rather than the source text: what makes the check
        structural is that the instance values are not available to it, and a parameter
        is the only way they could arrive.
        """
        import inspect

        from domain import co_occurrence

        parameters = set(inspect.signature(co_occurrence.check_profile_edit).parameters)
        assert parameters == {
            "proposed",
            "mounts_by_profile",
            "assigned_sets",
            "truncated",
        }
        # `assigned_sets` is which profile sets are assigned — set membership, never a
        # field value. Nothing here can reach an asset's stored metadata.
        assert not {p for p in parameters if "value" in p or "instance" in p}


class TestTruncationCannotAccept:
    def test_a_truncated_check_is_never_accepted(self) -> None:
        verdict = check_profile_edit(
            ProposedMount(profile_id="episodic", path="p", block_id="blk-A", pinned_major=1),
            mounts_by_profile={},
            assigned_sets=[],
            truncated=True,
        )
        assert verdict.accepted is False

    def test_constructing_an_accepted_truncated_verdict_is_refused(self) -> None:
        """The collision this check exists to find may be in the part that was not read,
        and a silent pass is indistinguishable from a real one."""
        with pytest.raises(ValueError, match="truncated"):
            CoOccurrenceVerdict(accepted=True, truncated=True)

    def test_a_non_truncated_acceptance_is_fine(self) -> None:
        assert CoOccurrenceVerdict(accepted=True).accepted is True


# --------------------------------------------------------------------------- #
# The wiring: which pairs can meet, and the SCHEMA-051 adapter
# --------------------------------------------------------------------------- #


class TestAssignableSets:
    def test_two_values_of_one_exclusive_axis_never_meet(self) -> None:
        video = ProfileSelector("video", axis_id="axs-media", axis_value="video")
        audio = ProfileSelector("audio", axis_id="axs-media", axis_value="audio")
        assert assignable_sets(video, [audio], exclusive_axis_ids=frozenset({"axs-media"})) == ()

    def test_a_profile_with_no_axis_meets_every_other(self) -> None:
        news = ProfileSelector("news")
        video = ProfileSelector("video", axis_id="axs-media", axis_value="video")
        assert assignable_sets(news, [video], exclusive_axis_ids=frozenset({"axs-media"})) == (
            frozenset({"news", "video"}),
        )

    def test_a_non_exclusive_axis_does_not_separate_its_values(self) -> None:
        a = ProfileSelector("a", axis_id="axs-genre", axis_value="drama")
        b = ProfileSelector("b", axis_id="axs-genre", axis_value="comedy")
        assert assignable_sets(a, [b], exclusive_axis_ids=frozenset()) == (frozenset({"a", "b"}),)

    def test_two_profiles_on_one_exclusive_value_meet(self) -> None:
        """Both are selected by the same instance, which is exactly the co-occurrence."""
        a = ProfileSelector("a", axis_id="axs-media", axis_value="video")
        b = ProfileSelector("b", axis_id="axs-media", axis_value="video")
        assert assignable_sets(a, [b], exclusive_axis_ids=frozenset({"axs-media"})) == (
            frozenset({"a", "b"}),
        )

    def test_the_editing_profile_is_not_paired_with_itself(self) -> None:
        a = ProfileSelector("a")
        assert assignable_sets(a, [a], exclusive_axis_ids=frozenset()) == ()


class TestTheAdapterRaisesSchema051:
    def _conflicting_verdict(self) -> CoOccurrenceVerdict:
        return check_profile_edit(
            ProposedMount("episodic", "editorial.dateline", "blk-a", 1),
            mounts_by_profile={"news": [("editorial.dateline", "blk-b", 1)]},
            assigned_sets=[{"episodic", "news"}],
        )

    def test_a_conflict_is_schema_051_naming_both_profiles_and_the_path(self) -> None:
        with pytest.raises(CoOccurringProfileConflictError) as exc:
            assert_edit_accepted([self._conflicting_verdict()])
        assert exc.value.error_code == "SCHEMA-051"
        message = str(exc.value)
        assert "episodic" in message and "news" in message and "editorial.dateline" in message

    def test_accepted_verdicts_pass(self) -> None:
        assert_edit_accepted([CoOccurrenceVerdict(accepted=True)])
        assert_edit_accepted([])

    def test_a_truncated_read_is_refused_rather_than_passed(self) -> None:
        with pytest.raises(CoOccurringProfileConflictError):
            assert_edit_accepted([CoOccurrenceVerdict(accepted=False, truncated=True)])
