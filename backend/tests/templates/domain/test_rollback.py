"""Tests for rollback ordering, the modification gate and the outcome.

Pure, because all three are decisions rather than plumbing, and all three have a wrong
answer that looks reasonable: forward order, "we could not check so proceed", and "were
all rows deleted".
"""

from __future__ import annotations

import pytest

from templates.domain.import_state import JobState, RollbackStatus
from templates.domain.rollback import (
    RETAINED_REASONS,
    deletion_order,
    destination_revision,
    destination_updated_at,
    modification_verdict,
    rollback_outcome_state,
    rollback_report,
)

PLAN = {"levels": [["prompt", "schema"], ["agent"], ["pipeline"]]}


class TestDeletionOrder:
    def test_deletion_runs_in_the_reverse_of_creation_order(self):
        # Deleting a dependency before the thing that references it turns a cleanup into a
        # second incident: the dependent's delete fails on integrity, and the debris left
        # behind is worse ordered than what we started with.
        assert deletion_order(PLAN, ["prompt", "schema", "agent", "pipeline"]) == (
            ("pipeline",),
            ("agent",),
            ("prompt", "schema"),
        )

    def test_only_the_candidate_set_is_ordered(self):
        # A rollback removes exactly what this job created and nothing else.
        assert deletion_order(PLAN, ["agent"]) == (("agent",),)

    def test_a_level_keeps_its_own_order(self):
        # Within a level nothing depends on anything, so the plan's order is preserved
        # rather than sorted — two runs over one job then delete identically.
        assert deletion_order(PLAN, ["schema", "prompt"]) == (("prompt", "schema"),)

    def test_a_candidate_the_plan_does_not_mention_goes_last(self):
        # A resource that exists and is not in the plan is exactly the debris a rollback is
        # for. Last, because nothing in the plan can depend on it.
        assert deletion_order(PLAN, ["pipeline", "orphan"]) == (("pipeline",), ("orphan",))

    def test_unplanned_candidates_are_ordered_deterministically(self):
        assert deletion_order({}, ["b", "a", "c"]) == (("a", "b", "c"),)

    def test_an_empty_candidate_set_produces_no_levels(self):
        assert deletion_order(PLAN, []) == ()

    def test_a_missing_plan_still_orders_everything(self):
        assert deletion_order(None, ["a"]) == (("a",),)


class TestModificationVerdict:
    IMPORTED = "2026-07-29T10:00:00Z"

    def test_an_untouched_resource_is_deletable(self):
        verdict = modification_verdict(
            import_wrote_at=self.IMPORTED, observed={"updatedAt": "2026-07-29T09:59:00Z"}
        )
        assert verdict.deletable is True
        assert verdict.retained is False

    def test_an_equal_timestamp_is_deletable(self):
        # The import wrote it, and when the baseline is the destination's own read-back
        # "equal" is the normal case for a resource nobody has touched since. Treating
        # equal as modified would retain everything and make rollback useless.
        verdict = modification_verdict(
            import_wrote_at=self.IMPORTED, observed={"updatedAt": self.IMPORTED}
        )
        assert verdict.deletable is True

    def test_a_later_timestamp_is_retained_and_says_why(self):
        verdict = modification_verdict(
            import_wrote_at=self.IMPORTED, observed={"updatedAt": "2026-07-30T00:00:00Z"}
        )
        assert verdict.retained is True
        assert verdict.reason == "modified_since_import"

    def test_no_observation_degrades_to_retention(self):
        # The clause that gets written the other way round by accident, because
        # "we could not check, so proceed" is the shape most error handling already has.
        verdict = modification_verdict(import_wrote_at=self.IMPORTED, observed=None)
        assert verdict.retained is True
        assert verdict.reason == "modification_unknown"

    def test_an_observation_with_no_timestamp_also_degrades_to_retention(self):
        # A destination that answered without saying when the resource last changed has
        # given us no signal, which is the same position as not answering.
        verdict = modification_verdict(import_wrote_at=self.IMPORTED, observed={"id": "p-1"})
        assert verdict.retained is True
        assert verdict.reason == "modification_unknown"

    def test_not_knowing_when_we_created_it_degrades_to_retention(self):
        verdict = modification_verdict(import_wrote_at="", observed={"updatedAt": self.IMPORTED})
        assert verdict.retained is True
        assert verdict.reason == "modification_unknown"

    @pytest.mark.parametrize("field", ["updatedAt", "updated_at", "modifiedAt", "modified_at"])
    def test_both_casings_and_both_spellings_are_read(self, field):
        # Five domains publish these bodies; a single accepted spelling would silently
        # retain every resource in the four that spell it differently.
        verdict = modification_verdict(
            import_wrote_at=self.IMPORTED, observed={field: "2026-07-29T09:00:00Z"}
        )
        assert verdict.deletable is True

    def test_an_enveloped_body_is_unwrapped(self):
        verdict = modification_verdict(
            import_wrote_at=self.IMPORTED, observed={"data": {"updatedAt": "2026-07-29T09:00:00Z"}}
        )
        assert verdict.deletable is True

    def test_every_retention_reason_has_text(self):
        # The row is the only place a user finds out their edit survived.
        for reason in ("modified_since_import", "modification_unknown"):
            assert RETAINED_REASONS[reason]


class TestModificationVerdictPrecision:
    """The comparison is ordered by instant, not by byte.

    Lexical comparison of ISO-8601 looks safe and is not, because the two sides of this
    gate do not share a precision: destinations emit microseconds, our own clock emits
    whole seconds. `'.'` (46) sorts *below* `'Z'` (90), so a sub-second stamp compares as
    *less than* the same second without one — and "less than" is the deletable branch.
    """

    BASELINE = "2026-07-29T10:00:00Z"

    def test_a_sub_second_edit_in_the_same_second_is_retained(self):
        # The dangerous direction, and the one string comparison got wrong: a tenant edit
        # landing in the same second as the baseline read as untouched, and the resource
        # became deletable. Losing somebody's work is the only irreversible outcome here.
        verdict = modification_verdict(
            import_wrote_at="2026-07-29T22:51:52Z",
            observed={"updatedAt": "2026-07-29T22:51:52.635044Z"},
        )
        assert verdict.retained is True
        assert verdict.reason == "modified_since_import"

    def test_a_sub_second_baseline_is_not_beaten_by_a_whole_second_observation(self):
        # The mirror case: string comparison called this modified. The observation is
        # 0.6s *earlier* than the baseline, so the resource is untouched.
        verdict = modification_verdict(
            import_wrote_at="2026-07-29T22:51:52.635044Z",
            observed={"updatedAt": "2026-07-29T22:51:52Z"},
        )
        assert verdict.deletable is True

    def test_the_same_instant_spelled_two_ways_is_deletable(self):
        # `Z` and `+00:00` are the same instant. A resource nobody touched must not be
        # retained because its destination spells UTC differently than we do.
        verdict = modification_verdict(
            import_wrote_at="2026-07-29T10:00:00+00:00",
            observed={"updatedAt": "2026-07-29T10:00:00Z"},
        )
        assert verdict.deletable is True

    def test_a_naive_stamp_is_read_as_utc(self):
        # Older records carry no zone. Treating them as unparseable would strand every
        # row written before the read-back existed.
        verdict = modification_verdict(
            import_wrote_at="2026-07-29T10:00:00",
            observed={"updatedAt": "2026-07-29T09:00:00Z"},
        )
        assert verdict.deletable is True

    @pytest.mark.parametrize("junk", ["not-a-date", "2026-13-45T99:99:99Z", "1753"])
    def test_an_unparseable_observation_degrades_to_retention(self, junk):
        verdict = modification_verdict(import_wrote_at=self.BASELINE, observed={"updatedAt": junk})
        assert verdict.retained is True
        assert verdict.reason == "modification_unknown"

    @pytest.mark.parametrize("junk", ["not-a-date", "2026-13-45T99:99:99Z"])
    def test_an_unparseable_baseline_degrades_to_retention(self, junk):
        # We hold a string we cannot order. That is an absent signal, not a licence.
        verdict = modification_verdict(
            import_wrote_at=junk, observed={"updatedAt": "2026-07-29T10:00:00Z"}
        )
        assert verdict.retained is True
        assert verdict.reason == "modification_unknown"

    BASELINE = "2026-07-29T10:00:00Z"


class TestRevisionTier:
    """The destination's own edit counter, and why it outranks the timestamp.

    `updatedAt` moves for writes that are *ours*: the pipelines service finishes deploying
    ~31s after the import's state machine has already finished, so no read-back the import
    can take predates the destination's own last write. For example: created
    `17:18:47.104458Z`, read back `17:18:47.861550Z`, deploy landed `17:19:19.398496Z`.
    `currentVersion` does not move for that write — `update_pipeline` bumps it only when
    `configuration` is among the changed fields.
    """

    STALE = "2026-08-03T17:18:47.861550Z"
    LATER = "2026-08-03T17:19:19.398496Z"

    def test_an_unchanged_counter_is_deletable_despite_a_later_timestamp(self):
        # The F1 case exactly. The timestamp says modified, the counter says untouched,
        # and the counter is right.
        verdict = modification_verdict(
            import_wrote_at=self.STALE,
            observed={"updatedAt": self.LATER, "currentVersion": 1},
            revision_field="currentVersion",
            baseline_revision=1,
        )
        assert verdict.deletable is True

    def test_a_bumped_counter_is_retained_despite_an_equal_timestamp(self):
        # And the mirror: a tenant edit that somehow left the timestamp alone is still
        # caught, because the counter is the signal being trusted.
        verdict = modification_verdict(
            import_wrote_at=self.STALE,
            observed={"updatedAt": self.STALE, "currentVersion": 2},
            revision_field="currentVersion",
            baseline_revision=1,
        )
        assert verdict.retained is True
        assert verdict.reason == "modified_since_import"

    def test_with_no_recorded_baseline_it_compares_against_the_initial_revision(self):
        # A resource imported before baselines were recorded. A counter still at its creation value has not been edited, which is
        # a fact about the counter rather than an inference about time.
        verdict = modification_verdict(
            import_wrote_at="2026-08-02T22:51:21Z",
            observed={"updatedAt": "2026-08-02T22:51:52.635044Z", "currentVersion": 1},
            revision_field="currentVersion",
            baseline_revision=None,
        )
        assert verdict.deletable is True

    def test_an_edited_resource_with_no_recorded_baseline_is_still_retained(self):
        verdict = modification_verdict(
            import_wrote_at="2026-08-02T22:51:21Z",
            observed={"updatedAt": "2026-08-02T22:51:52.635044Z", "currentVersion": 3},
            revision_field="currentVersion",
            baseline_revision=None,
        )
        assert verdict.retained is True
        assert verdict.reason == "modified_since_import"

    def test_an_unreadable_counter_falls_through_to_the_timestamp(self):
        # Not defaulted to zero: that would make every unreadable counter look untouched,
        # which is the deletable branch.
        verdict = modification_verdict(
            import_wrote_at=self.STALE,
            observed={"updatedAt": self.LATER},
            revision_field="currentVersion",
            baseline_revision=1,
        )
        assert verdict.retained is True
        assert verdict.reason == "modified_since_import"

    def test_a_destination_with_no_counter_uses_the_timestamp(self):
        # Schemas and prompts publish none, and do not need one: all their writes land
        # inside the import, so the read-back stamp is accurate for them.
        verdict = modification_verdict(
            import_wrote_at=self.LATER,
            observed={"updatedAt": self.LATER, "currentVersion": 9},
            revision_field=None,
        )
        assert verdict.deletable is True

    def test_the_counter_is_read_through_an_envelope(self):
        verdict = modification_verdict(
            import_wrote_at=self.STALE,
            observed={"data": {"updatedAt": self.LATER, "currentVersion": 1}},
            revision_field="currentVersion",
            baseline_revision=1,
        )
        assert verdict.deletable is True


class TestDestinationRevision:
    def test_it_reads_a_whole_number(self):
        assert destination_revision({"currentVersion": 4}, "currentVersion") == 4

    def test_it_reads_a_numeric_string(self):
        # DynamoDB and JSON round-trips both turn counters into strings on occasion.
        assert destination_revision({"currentVersion": "4"}, "currentVersion") == 4

    def test_a_dotted_path_reads_a_nested_counter(self):
        # Entity views answer {entityTypeId, draft, active}; the counter is active.version.
        observed = {"entityTypeId": "interview", "draft": None, "active": {"version": 1}}
        assert destination_revision(observed, "active.version") == 1
        assert destination_revision({"active": None}, "active.version") is None
        assert destination_revision({"entityTypeId": "x"}, "active.version") is None

    def test_a_bool_is_not_a_revision(self):
        # `True` is an `int` in Python, so `{"currentVersion": true}` would read as
        # revision 1 and a resource would be judged untouched on a type confusion.
        assert destination_revision({"currentVersion": True}, "currentVersion") is None

    @pytest.mark.parametrize("value", [None, "", "v2", 1.5, [], {}])
    def test_anything_unreadable_is_none_not_zero(self, value):
        assert destination_revision({"currentVersion": value}, "currentVersion") is None

    def test_an_absent_field_is_none(self):
        assert destination_revision({"updatedAt": "x"}, "currentVersion") is None

    def test_an_absent_observation_is_none(self):
        assert destination_revision(None, "currentVersion") is None


class TestDestinationUpdatedAt:
    """One reader, because the gate and the baseline recorder must agree."""

    def test_it_reads_the_stamp(self):
        assert destination_updated_at({"updatedAt": "2026-07-29T10:00:00Z"}) == (
            "2026-07-29T10:00:00Z"
        )

    def test_it_unwraps_an_envelope(self):
        assert destination_updated_at({"data": {"updated_at": "2026-07-29T10:00:00Z"}}) == (
            "2026-07-29T10:00:00Z"
        )

    @pytest.mark.parametrize("field", ["updatedAt", "updated_at", "modifiedAt", "modified_at"])
    def test_it_accepts_every_spelling_the_gate_accepts(self, field):
        # If these two ever diverge, the recorder writes no baseline for exactly the
        # destinations the gate can read, and vice versa.
        assert destination_updated_at({field: "2026-07-29T10:00:00Z"})

    def test_an_absent_observation_is_empty_not_an_error(self):
        assert destination_updated_at(None) == ""

    def test_a_body_with_no_stamp_is_empty(self):
        assert destination_updated_at({"id": "p-1"}) == ""


class TestRollbackOutcome:
    def _states(self, **rows):
        return {logical_id: {"rollback_status": status} for logical_id, status in rows.items()}

    def test_every_candidate_deleted_is_rolled_back(self):
        states = self._states(a=RollbackStatus.DELETED.value, b=RollbackStatus.DELETED.value)
        assert rollback_outcome_state(states, ["a", "b"]) == JobState.ROLLED_BACK.value

    def test_a_retained_candidate_makes_it_partial(self):
        states = self._states(
            a=RollbackStatus.DELETED.value,
            b=RollbackStatus.RETAINED_MODIFIED_SINCE_IMPORT.value,
        )
        assert rollback_outcome_state(states, ["a", "b"]) == JobState.PARTIAL_ROLLED_BACK.value

    def test_a_refused_candidate_makes_it_partial(self):
        states = self._states(a=RollbackStatus.DELETED.value, b=RollbackStatus.REFUSED.value)
        assert rollback_outcome_state(states, ["a", "b"]) == JobState.PARTIAL_ROLLED_BACK.value

    def test_rows_outside_the_candidate_set_are_excluded_from_the_judgement(self):
        # A `partial_failed` job **always** carries a row that was never created. Asking
        # "were all rows deleted" would report `partial_rolled_back` for a rollback that
        # removed everything it could ever remove, and tell the user their cleanup was
        # incomplete when it was total.
        states = self._states(
            landed=RollbackStatus.DELETED.value,
            never_created=RollbackStatus.NONE.value,
        )
        assert rollback_outcome_state(states, ["landed"]) == JobState.ROLLED_BACK.value

    def test_an_empty_candidate_set_is_rolled_back(self):
        assert rollback_outcome_state({}, []) == JobState.ROLLED_BACK.value


class TestRollbackReport:
    def test_candidates_are_grouped_by_their_recorded_outcome(self):
        states = {
            "a": {"rollback_status": RollbackStatus.DELETED.value},
            "b": {"rollback_status": RollbackStatus.DELETED.value},
            "c": {"rollback_status": RollbackStatus.REFUSED.value},
            "outside": {"rollback_status": RollbackStatus.DELETED.value},
        }
        assert rollback_report(states, ["a", "b", "c"]) == {
            RollbackStatus.DELETED.value: ["a", "b"],
            RollbackStatus.REFUSED.value: ["c"],
        }

    def test_the_report_vocabulary_is_the_persisted_vocabulary(self):
        # A report with its own labels is a report that can disagree with the rows it
        # summarises.
        states = {"a": {"rollback_status": RollbackStatus.RETAINED_MODIFIED_SINCE_IMPORT.value}}
        assert set(rollback_report(states, ["a"])) <= {status.value for status in RollbackStatus}

    def test_a_candidate_with_no_recorded_outcome_is_reported_as_none(self):
        assert rollback_report({}, ["a"]) == {RollbackStatus.NONE.value: ["a"]}


class TestUpgradeBaselineMayAdvance:
    """When an in-place upgrade may move the modification baseline past its own write.

    Moving it over a tenant edit makes that resource read as untouched — deletable — so
    every uncertain case must answer False.
    """

    @staticmethod
    def _row(**overrides):
        row = {
            "disposition": "update",
            "tenant_drift": [],
            "conflicts": [],
            "unobservable": [],
            "converged": [],
            "precondition": {"revision_field": "currentVersion", "revision": "1"},
        }
        row.update(overrides)
        return row

    @staticmethod
    def _may(row, *, choice="", revision=1, updated_at=""):
        from templates.domain.rollback import upgrade_baseline_may_advance

        return upgrade_baseline_may_advance(
            plan_row=row, choice=choice, baseline_revision=revision, baseline_updated_at=updated_at
        )

    def test_a_clean_upgrade_of_an_untouched_resource_advances(self):
        assert self._may(self._row()) is True

    def test_keep_mine_never_advances(self):
        assert self._may(self._row(), choice="keep_mine") is False

    def test_merge_never_advances(self):
        # The tenant's values were written back onto the collided paths.
        assert self._may(self._row(), choice="merge") is False

    def test_tenant_drift_the_upgrade_preserved_blocks(self):
        drift = [{"path": "description", "before": "a", "after": "b"}]
        assert self._may(self._row(tenant_drift=drift)) is False

    def test_drift_the_template_converged_on_does_not_block(self):
        # Both moved to the same value: the resource now holds the template's value.
        drift = [{"path": "name", "before": "a", "after": "b"}]
        assert self._may(self._row(tenant_drift=drift, converged=["name"])) is True

    def test_conflicts_or_unobservable_paths_block(self):
        assert self._may(self._row(conflicts=[{"path": "x"}])) is False
        assert self._may(self._row(unobservable=["x"])) is False

    def test_a_counter_that_moved_since_the_import_blocks(self):
        # An edit to an ungoverned field moves the counter without showing as drift.
        assert self._may(self._row(precondition={"revision": "3"}), revision=1) is False

    def test_a_counter_with_no_baseline_to_compare_blocks(self):
        assert self._may(self._row(), revision=None) is False

    def test_an_unparseable_counter_blocks(self):
        assert self._may(self._row(precondition={"revision": "x"})) is False

    def test_timestamp_destinations_compare_the_preview_stamp_to_the_baseline(self):
        row = self._row(precondition={"expected_updated_at": "2099-01-01T00:00:00Z"})
        assert self._may(row, revision=None, updated_at="2099-01-01T00:00:00.000Z") is True
        assert self._may(row, revision=None, updated_at="2098-12-31T23:59:59Z") is False

    def test_no_precondition_at_all_blocks(self):
        assert self._may(self._row(precondition={}), revision=None, updated_at="") is False
