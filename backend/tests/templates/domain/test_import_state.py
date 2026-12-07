"""Tests for the import job vocabulary and its read-model projections."""

from __future__ import annotations

import pytest

from templates.domain.import_state import (
    ALLOWED_TRANSITIONS,
    NON_TERMINAL_JOB_STATES,
    TERMINAL_JOB_STATES,
    ActiveAction,
    CreateStatus,
    JobKind,
    JobState,
    ResourceStatus,
    RollbackStatus,
    UpdateStatus,
    assert_transition,
    available_actions,
    is_terminal,
    job_envelope,
    reactivate_candidates,
    resource_counts,
    resource_status,
    terminal_state_for,
    update_retry_candidates,
    update_terminal_state_for,
)


class TestVocabularies:
    def test_there_are_exactly_eleven_job_states(self):
        assert len(list(JobState)) == 11

    def test_an_update_park_is_its_own_state_not_a_reuse_of_the_bindings_park(self):
        """The two park for different reasons and resume through different routes.

        A surface that could not tell them apart would ask a user for integration
        credentials when what is wanted is a decision about their own edit.
        """
        assert JobState.AWAITING_CONFLICT_RESOLUTION.value != JobState.AWAITING_BINDINGS.value
        # And like every park, it must never be classed terminal — `ttl` is written
        # only at terminal, so a parked job would expire out from under the person it
        # is waiting for.
        assert is_terminal(JobState.AWAITING_CONFLICT_RESOLUTION.value) is False

    def test_the_three_axes_are_disjoint_and_together_make_the_presentation_statuses(self):
        # Creation outcomes + rollback outcomes (excluding `none`) + update outcomes
        # (excluding `pending`, which the creation axis already spells) = the statuses
        # the UI names. Disjointness is what makes `resource_status` a projection
        # rather than a guess: one value can only have come from one axis.
        create = {s.value for s in CreateStatus}
        rollback = {s.value for s in RollbackStatus} - {RollbackStatus.NONE.value}
        update = {s.value for s in UpdateStatus} - {UpdateStatus.PENDING.value}
        assert create & rollback == set()
        # `failed` and `refused` are each shared by two axes, deliberately: they mean
        # the same thing wherever they appear ("the work did not happen" / "the
        # platform declined"), and splitting them would give the UI two words for one
        # fact. Every other value belongs to exactly one axis, which is what makes
        # `resource_status` a projection rather than a guess.
        assert rollback & update == {"refused"}
        assert create & update == {"failed"}
        assert create | rollback | update == {s.value for s in ResourceStatus}

    def test_reuse_is_its_own_creation_outcome(self):
        # Not a flag on `created`, because the difference decides whether a rollback may
        # delete the resource: an adopted resource was already running and this job did
        # not make it. Every predicate over the creation axis has to see the distinction.
        assert CreateStatus.REUSED.value in {s.value for s in CreateStatus}
        assert CreateStatus.REUSED.value != CreateStatus.CREATED.value

    def test_terminal_and_non_terminal_partition_the_job_states(self):
        assert frozenset() == TERMINAL_JOB_STATES & NON_TERMINAL_JOB_STATES
        assert {s.value for s in JobState} == TERMINAL_JOB_STATES | NON_TERMINAL_JOB_STATES

    def test_awaiting_bindings_is_not_terminal(self):
        # It is what protects an indefinite park: `ttl` is written only at
        # terminal, so a parked job must never be classed terminal.
        assert is_terminal(JobState.AWAITING_BINDINGS.value) is False

    def test_is_terminal_compares_by_value_not_identity(self):
        # These modules import two ways in this repo, producing two distinct enum
        # objects per member, so an identity comparison fails silently.
        assert is_terminal("completed") is True
        assert is_terminal(JobState.COMPLETED) is True


class TestResourceStatusProjection:
    def test_with_no_rollback_the_creation_outcome_is_the_status(self):
        assert resource_status(CreateStatus.CREATED.value) == ResourceStatus.CREATED.value

    def test_an_explicit_none_rollback_is_the_same_as_omitting_it(self):
        assert resource_status("created", "none") == "created"

    def test_a_rollback_outcome_wins_over_the_creation_outcome(self):
        # The operator is reading the rollback result; showing `created` would
        # describe a state that no longer holds.
        assert resource_status("created", "deleted") == "deleted"

    def test_the_creation_outcome_is_not_destroyed_by_the_rollback_projection(self):
        # Two axes exist precisely so the rollback report can still show what was
        # created. The projection reads both; it does not overwrite either.
        entry = {"create_status": "created", "rollback_status": "refused"}
        assert resource_status(**entry) == "refused"
        assert entry["create_status"] == "created"

    def test_a_clean_rollback_of_a_never_created_row_reports_its_own_category(self):
        assert (
            resource_status("failed", "not_deleted_never_created")
            == ResourceStatus.NOT_DELETED_NEVER_CREATED.value
        )

    def test_an_unknown_value_falls_through_rather_than_raising(self):
        # A read-model projection over persisted data must stay readable when a
        # newer deployment writes a value this code does not know.
        assert resource_status("something_new") == "something_new"


class TestCounts:
    def test_counts_are_keyed_by_presentation_status_and_include_a_total(self):
        counts = resource_counts(
            {
                "a": {"create_status": "created", "rollback_status": "none"},
                "b": {"create_status": "created", "rollback_status": "none"},
                "c": {"create_status": "failed", "rollback_status": "none"},
            }
        )
        assert counts["created"] == 2
        assert counts["failed"] == 1
        assert counts["total"] == 3

    def test_every_status_is_present_even_at_zero(self):
        # The strip renders a fixed set of categories; a missing key and a zero are
        # different bugs to debug.
        counts = resource_counts({"a": {"create_status": "created"}})
        assert all(status.value in counts for status in ResourceStatus)

    def test_a_rolled_back_row_counts_under_its_rollback_status(self):
        counts = resource_counts({"a": {"create_status": "created", "rollback_status": "deleted"}})
        assert counts["deleted"] == 1
        assert counts["created"] == 0

    def test_an_empty_map_totals_zero(self):
        assert resource_counts({})["total"] == 0

    def test_a_missing_create_status_defaults_to_pending(self):
        assert resource_counts({"a": {}})["pending"] == 1


class TestJobEnvelope:
    def _states(self):
        return {
            "a": {"create_status": "created", "rollback_status": "none"},
            "b": {"create_status": "pending", "rollback_status": "none"},
        }

    def test_a_preview_envelope_carries_a_null_job_id_rather_than_omitting_it(self):
        # A client branching on key presence and one branching on null are two
        # clients; the renderer has to be one.
        envelope = job_envelope(plan={}, resource_states=self._states())
        assert "job_id" in envelope
        assert envelope["job_id"] is None

    def test_a_preview_offers_no_actions(self):
        envelope = job_envelope(plan={}, resource_states=self._states())
        assert envelope["available_actions"] == []

    def test_a_preview_is_not_settled(self):
        envelope = job_envelope(plan={}, resource_states=self._states())
        assert envelope["settled"] is False

    def test_each_row_carries_its_projected_status_alongside_both_axes(self):
        envelope = job_envelope(plan={}, resource_states=self._states())
        row = next(r for r in envelope["resource_states"] if r["resource_logical_id"] == "a")
        assert row["status"] == "created"
        assert row["create_status"] == "created"
        assert row["rollback_status"] == "none"

    def test_counts_are_derived_in_the_same_pass_as_the_rows(self):
        # A separately-summed strip is how "3 created, 1 not attempted" comes to
        # appear beside four created rows.
        envelope = job_envelope(plan={}, resource_states=self._states())
        rendered = [r["status"] for r in envelope["resource_states"]]
        assert envelope["counts"]["created"] == rendered.count("created")
        assert envelope["counts"]["pending"] == rendered.count("pending")
        assert envelope["counts"]["total"] == len(rendered)

    def test_a_job_read_uses_the_same_builder_with_its_persisted_values(self):
        envelope = job_envelope(
            plan={"resources": []},
            resource_states=self._states(),
            state=JobState.IN_PROGRESS.value,
            job_id="job-1",
            available_actions=["cancel"],
            settled=False,
        )
        assert envelope["job_id"] == "job-1"
        assert envelope["state"] == "in_progress"
        assert envelope["available_actions"] == ["cancel"]

    def test_the_preview_and_job_envelopes_have_identical_key_sets(self):
        # This is the single-renderer requirement made checkable: one renderer serves the
        # preview, the running job and the rollback confirmation.
        preview = job_envelope(plan={}, resource_states=self._states())
        job = job_envelope(
            plan={},
            resource_states=self._states(),
            state=JobState.COMPLETED.value,
            job_id="job-1",
            eligibility={"importable": True},
            available_actions=["rollback"],
            settled=True,
        )
        assert set(preview) == set(job)

    def test_eligibility_is_null_when_not_supplied_rather_than_absent(self):
        envelope = job_envelope(plan={}, resource_states={})
        assert envelope["eligibility"] is None


class TestTransitionTable:
    """The declared transition set — the expected prior value of every CAS write."""

    def test_every_job_state_has_an_entry(self):
        # A state missing from the table cannot be transitioned out of at all, which
        # would strand a job silently rather than loudly.
        assert set(ALLOWED_TRANSITIONS) == {s.value for s in JobState}

    def test_every_target_is_itself_a_known_state(self):
        for origin, targets in ALLOWED_TRANSITIONS.items():
            for target in targets:
                assert target in ALLOWED_TRANSITIONS, f"{origin} -> {target} is unknown"

    def test_no_transition_leaves_a_settled_rollback_outcome(self):
        # A rolled-back job is done: recovery afterward is a fresh import.
        for state in (
            JobState.ROLLED_BACK.value,
            JobState.PARTIAL_ROLLED_BACK.value,
        ):
            assert ALLOWED_TRANSITIONS[state] == frozenset()

    def test_completed_reopens_only_for_reactivation(self):
        # `completed` is not a dead end, and the one edge out of it is the whole of
        # the created-inactive recovery path: a completed job can carry `created_inactive` rows —
        # real resources that are not live — and with no edge here they had no
        # rendered path to becoming live at all (retry is not offered on `completed`,
        # rollback is excluded from it by policy).
        #
        # Exactly one target, and never a rollback one: reopening a completed job to
        # finish activating it is not an uninstall.
        assert ALLOWED_TRANSITIONS[JobState.COMPLETED.value] == frozenset(
            {JobState.IN_PROGRESS.value}
        )

    def test_a_failed_job_can_be_retried(self):
        # A user may retry "a failed or partially failed" job, and
        # a `failed` job has no rollback candidates so retry is its ONLY
        # recovery path. The architecture spine's state diagram omits this edge;
        # omitting it here would make retry unimplementable.
        assert JobState.IN_PROGRESS.value in ALLOWED_TRANSITIONS[JobState.FAILED.value]

    def test_a_resource_creating_cancelled_job_can_be_rolled_back(self):
        assert ALLOWED_TRANSITIONS[JobState.CANCELLED.value] >= {
            JobState.ROLLED_BACK.value,
            JobState.PARTIAL_ROLLED_BACK.value,
        }

    def test_a_completed_job_has_no_rollback_edge(self):
        # No uninstall in V1 — `completed` is excluded by policy, not by accident.
        assert JobState.ROLLED_BACK.value not in ALLOWED_TRANSITIONS[JobState.COMPLETED.value]

    def test_park_expiry_can_reach_either_terminal_state(self):
        # Expiry *derives* its terminal state rather than assuming `failed` —
        # a retry can park on a job that already created resources, and a flat
        # `failed` there would strand live resources behind the eligibility check.
        assert ALLOWED_TRANSITIONS[JobState.AWAITING_BINDINGS.value] >= {
            JobState.FAILED.value,
            JobState.PARTIAL_FAILED.value,
        }

    def test_rollback_has_no_intermediate_state(self):
        # Rollback leaves the job state unchanged while its rows tick, so its
        # only state write is the terminal one. An intermediate "rolling_back" state
        # would be an eleventh member of a closed set of ten.
        assert "rolling_back" not in ALLOWED_TRANSITIONS


class TestAssertTransition:
    def test_a_declared_transition_passes(self):
        # Returns None; the assertion is that it does not raise.
        assert assert_transition(JobState.PENDING.value, JobState.VALIDATING.value) is None

    def test_an_undeclared_transition_raises_and_names_what_is_legal(self):
        with pytest.raises(ValueError) as exc:
            assert_transition(JobState.PENDING.value, JobState.COMPLETED.value)
        assert "not declared" in str(exc.value)
        assert "validating" in str(exc.value)

    def test_an_unknown_origin_raises(self):
        with pytest.raises(ValueError) as exc:
            assert_transition("teleporting", JobState.FAILED.value)
        assert "unknown job state" in str(exc.value)

    def test_it_compares_by_value_so_enum_members_work_too(self):
        assert_transition(JobState.PENDING, JobState.VALIDATING)

    def test_a_terminal_origin_reports_that_it_is_terminal(self):
        with pytest.raises(ValueError) as exc:
            assert_transition(JobState.ROLLED_BACK.value, JobState.IN_PROGRESS.value)
        assert "terminal" in str(exc.value)


class TestActiveAction:
    def test_the_lock_vocabulary_is_closed_at_seven(self):
        assert {a.value for a in ActiveAction} == {
            "none",
            "import",
            "retry",
            "rollback",
            "reactivate",
            # An update shares the lock: a job may only be doing one thing, and an
            # update interleaved with a retry would have the two writing different
            # axes of the same rows from different plans.
            "update",
            # An uninstall: releasing an installation's resources.
            "uninstall",
        }

    def test_none_is_the_unlocked_value(self):
        assert ActiveAction.NONE.value == "none"


def _row(**overrides):
    """One resource_states entry, defaulting to the created-but-not-live shape."""
    row = {
        "create_status": CreateStatus.CREATED_INACTIVE.value,
        "rollback_status": RollbackStatus.NONE.value,
        "runtime_resource_id": "rt-1",
        "error_code": "TEMPLATE-014",
    }
    row.update(overrides)
    return row


class TestReactivateCandidates:
    """The created-inactive recovery predicate: which rows exist but are not live."""

    def test_an_inactive_addressable_row_is_a_candidate(self):
        assert reactivate_candidates({"app": _row()}) == ("app",)

    def test_a_created_row_is_not_a_candidate(self):
        # Already live. Re-publishing it is a 422 at a schema destination and a new
        # version at a prompt destination.
        assert reactivate_candidates({"app": _row(create_status=CreateStatus.CREATED.value)}) == ()

    def test_a_failed_row_is_not_a_candidate(self):
        # Nothing to activate — that is retry's business, and the asymmetry is the
        # point: the two actions do different work on the same record.
        assert reactivate_candidates({"app": _row(create_status=CreateStatus.FAILED.value)}) == ()

    def test_a_pending_or_skipped_row_is_not_a_candidate(self):
        for status in (CreateStatus.PENDING.value, CreateStatus.SKIPPED.value):
            assert reactivate_candidates({"app": _row(create_status=status)}) == ()

    def test_a_row_that_already_activated_is_not_a_candidate(self):
        # The third phase's own axis. Activation ran, so re-running it is the
        # double-publish the activate task guards against; not offering the action is
        # the same guard one layer earlier.
        assert reactivate_candidates({"app": _row(activated=True)}) == ()

    def test_a_row_with_no_runtime_id_is_not_a_candidate(self):
        # Activation addresses the runtime resource; there is nothing to call.
        assert reactivate_candidates({"app": _row(runtime_resource_id="")}) == ()
        assert reactivate_candidates({"app": _row(runtime_resource_id=None)}) == ()

    def test_a_possibly_created_row_is_not_a_candidate(self):
        # Activating a resource that may not exist is a create by another name.
        # Deliberately the opposite of rollback_candidates, which includes these.
        assert (
            reactivate_candidates(
                {"app": _row(create_status=CreateStatus.PENDING.value, possibly_created=True)}
            )
            == ()
        )

    def test_a_row_the_rollback_removed_is_never_revived(self):
        for removed in (
            RollbackStatus.DELETED.value,
            RollbackStatus.SUPERSEDED.value,
            RollbackStatus.RETAINED_MODIFIED_SINCE_IMPORT.value,
        ):
            assert reactivate_candidates({"app": _row(rollback_status=removed)}) == ()

    def test_candidates_are_sorted_for_a_stable_answer(self):
        rows = {"zeta": _row(), "alpha": _row(), "mid": _row(create_status="created")}
        assert reactivate_candidates(rows) == ("alpha", "zeta")


class TestReactivateIsOffered:
    @staticmethod
    def _actions(state, rows, **kwargs):
        return available_actions(state=state, resource_states=rows, **kwargs)

    def test_it_is_offered_on_a_completed_job_with_an_inactive_row(self):
        # The defect: before this, a `completed` job carrying a live-but-unusable
        # resource offered nothing at all.
        assert self._actions(JobState.COMPLETED.value, {"app": _row()}) == ["reactivate"]

    def test_it_is_not_offered_on_a_cleanly_completed_job(self):
        rows = {"app": _row(create_status=CreateStatus.CREATED.value, activated=True)}
        assert self._actions(JobState.COMPLETED.value, rows) == []

    def test_it_is_offered_alongside_retry_on_a_partly_failed_job(self):
        rows = {"app": _row(), "greeting": _row(create_status=CreateStatus.FAILED.value)}
        assert set(self._actions(JobState.PARTIAL_FAILED.value, rows)) >= {"retry", "reactivate"}

    def test_it_is_withheld_from_a_cancelled_job(self):
        # Not an oversight and not symmetry for its own sake: a cancelled job's rows are
        # landed plus never-attempted, which `terminal_state_for` reads as `completed` —
        # so reactivating one would relabel a job a user stopped as one that finished.
        rows = {"app": _row(), "greeting": _row(create_status=CreateStatus.PENDING.value)}
        assert "reactivate" not in self._actions(JobState.CANCELLED.value, rows)

    def test_it_is_withheld_from_a_rolled_back_job(self):
        # Recovery after a rollback is a fresh import.
        for state in (JobState.ROLLED_BACK.value, JobState.PARTIAL_ROLLED_BACK.value):
            assert "reactivate" not in self._actions(state, {"app": _row()})

    def test_it_is_withheld_from_a_running_job(self):
        assert self._actions(JobState.IN_PROGRESS.value, {"app": _row()}) == ["cancel"]

    def test_it_is_withheld_while_a_task_is_still_in_flight(self):
        # Terminal is not settled, and activation started against a moving
        # record races the straggler's write.
        assert self._actions(JobState.COMPLETED.value, {"app": _row()}, in_flight_tasks=1) == []

    def test_it_is_withheld_while_another_action_holds_the_lock(self):
        assert (
            self._actions(JobState.COMPLETED.value, {"app": _row()}, active_action="rollback") == []
        )

    def test_every_state_that_offers_it_re_derives_itself(self):
        """The invariant that makes reopening a terminal job safe.

        An activation-only run still ends in ``finalize``, and finalize re-derives the
        job outcome from the rows. Reactivation can only move a row from
        `created_inactive` to `created` — both landed — so on the states where the action
        is offered the derived outcome is a **fixpoint** and the job settles back to the
        pill it already had. This is the whole reason `cancelled` is excluded, and it is
        asserted rather than argued because the failure mode is a job silently relabelled.
        """
        cases = {
            JobState.COMPLETED.value: {
                "app": _row(),
                "greeting": _row(create_status=CreateStatus.CREATED.value, activated=True),
            },
            JobState.PARTIAL_FAILED.value: {
                "app": _row(),
                "greeting": _row(create_status=CreateStatus.FAILED.value),
            },
        }
        for state, rows in cases.items():
            assert "reactivate" in self._actions(state, rows), state
            # Before: the rows as they stand.
            assert terminal_state_for(dict(rows)) == state
            # After: every candidate became live.
            after = {
                logical_id: (
                    {**row, "create_status": CreateStatus.CREATED.value, "activated": True}
                    if logical_id in reactivate_candidates(rows)
                    else row
                )
                for logical_id, row in rows.items()
            }
            assert terminal_state_for(after) == state, state

    def test_a_cancelled_job_would_not_be_a_fixpoint(self):
        # The counter-example the exclusion above rests on, stated so the asymmetry
        # cannot be "tidied up" later.
        rows = {"app": _row(), "greeting": _row(create_status=CreateStatus.PENDING.value)}
        assert terminal_state_for(dict(rows)) == JobState.COMPLETED.value
        assert JobState.COMPLETED.value != JobState.CANCELLED.value


class TestUpdateAxis:
    """``update_status`` is a THIRD axis, not a reuse of ``create_status``.

    The design freezes ``create_status`` once a job is terminal precisely so the creation
    record stays true. Writing an update outcome into it would mean an update
    **overwrites the record of the creation** — the exact bug that freeze was tightened to
    prevent.

    """

    def test_the_update_axis_wins_over_the_creation_axis_on_presentation(self):
        """An update job's row exists to report what the update did."""
        assert (
            resource_status(CreateStatus.CREATED.value, RollbackStatus.NONE.value, "updated")
            == "updated"
        )

    def test_a_rolled_back_resource_still_reports_its_removal_first(self):
        """Once a resource is gone, that is the fact — an update outcome would
        describe a state that no longer holds."""
        assert (
            resource_status(CreateStatus.CREATED.value, RollbackStatus.DELETED.value, "updated")
            == RollbackStatus.DELETED.value
        )

    def test_an_import_job_is_unaffected_by_the_new_axis(self):
        """An import never writes this axis, and an absent value falls straight
        through — which is what makes the addition free of a migration."""
        assert resource_status(CreateStatus.CREATED.value) == CreateStatus.CREATED.value
        assert resource_status(CreateStatus.CREATED.value, update_status="") == "created"
        assert resource_status(CreateStatus.CREATED.value, update_status="pending") == "created"

    def test_the_counts_and_the_rows_are_derived_in_one_pass(self):
        """A separately-summed strip is how "3 updated" appears beside four rows."""
        states = {
            "a": {"create_status": "created", "update_status": "updated"},
            "b": {"create_status": "created", "update_status": "skipped_kept_mine"},
        }
        envelope = job_envelope(plan={}, resource_states=states)
        assert [row["status"] for row in envelope["resource_states"]] == [
            "updated",
            "skipped_kept_mine",
        ]
        assert resource_counts(states)["updated"] == 1
        assert resource_counts(states)["skipped_kept_mine"] == 1


class TestUpdateOutcome:
    def _states(self, *statuses):
        return {f"r{i}": {"update_status": s} for i, s in enumerate(statuses)}

    def test_the_import_rule_would_report_a_perfect_update_as_failed(self):
        """Why this needs its own function at all.

        ``terminal_state_for`` reads ``create_status``, and an update's UPDATE rows
        have no creation of their own — so every row reads as unsatisfied and the job
        reports ``failed`` having succeeded completely.
        """
        states = self._states("updated", "updated")
        assert terminal_state_for(states) == JobState.FAILED.value
        assert update_terminal_state_for(states) == JobState.COMPLETED.value

    def test_all_updated_is_completed(self):
        assert update_terminal_state_for(self._states("updated")) == JobState.COMPLETED.value

    def test_keeping_your_own_version_is_a_success_not_a_failure(self):
        """A job that reported failure because the user chose the safe option would
        make the safe option look like breakage — the same mistake ``reused``
        corrected on the import side."""
        assert (
            update_terminal_state_for(self._states("skipped_kept_mine", "updated"))
            == JobState.COMPLETED.value
        )

    def test_an_orphaned_resource_does_not_fail_the_job(self):
        """The template stopped shipping it. Nothing went wrong."""
        assert (
            update_terminal_state_for(self._states("orphaned", "unchanged"))
            == JobState.COMPLETED.value
        )

    def test_a_failure_beside_a_success_is_partial(self):
        assert (
            update_terminal_state_for(self._states("failed", "updated"))
            == JobState.PARTIAL_FAILED.value
        )

    def test_a_failure_with_nothing_done_is_failed(self):
        assert update_terminal_state_for(self._states("failed")) == JobState.FAILED.value

    def test_a_row_still_conflicted_at_finalize_is_a_failure(self):
        """A plan can only be submitted once its conflicts are resolved, so a row
        still carrying one means something changed under the run."""
        assert update_terminal_state_for(self._states("conflict")) == JobState.FAILED.value

    def test_an_empty_plan_is_failed_not_completed(self):
        assert update_terminal_state_for({}) == JobState.FAILED.value


class TestUpdateRetryCandidates:
    def test_a_failed_row_is_retryable(self):
        assert update_retry_candidates({"a": {"update_status": "failed"}}) == ("a",)

    def test_a_row_the_run_never_reached_is_retryable(self):
        assert update_retry_candidates({"a": {"update_status": "pending"}}) == ("a",)

    def test_a_conflicted_row_is_never_retryable(self):
        """**The most destructive action available, if it were offered.**

        A precondition failure means an edit arrived during the run. Retrying applies a
        diff computed against a base that no longer describes the resource, silently
        discarding that edit. Not a transient, re-preview instead.
        """
        assert update_retry_candidates({"a": {"update_status": "conflict"}}) == ()

    def test_a_refused_row_is_not_retryable(self):
        """The resource is gone, or its destination has no update route. Neither
        changes on a retry, so offering one would just fail again."""
        assert update_retry_candidates({"a": {"update_status": "refused"}}) == ()

    def test_a_succeeded_row_is_not_retried(self):
        for status in ("updated", "added", "unchanged", "skipped_kept_mine", "orphaned"):
            assert update_retry_candidates({"a": {"update_status": status}}) == (), status


class TestUpdateActions:
    """An update offers a strict subset, and the two omissions are the point."""

    def test_a_parked_update_offers_resolve_conflicts_and_cancel(self):
        actions = available_actions(
            state=JobState.AWAITING_CONFLICT_RESOLUTION.value,
            resource_states={"a": {"update_status": "conflict"}},
            kind=JobKind.UPDATE.value,
        )
        assert actions == ["cancel", "resolve_conflicts"]

    def test_an_update_never_offers_rollback(self):
        """`rollback_candidates` reads the CREATION axis. Pointed at an update's rows
        it would offer to delete whatever the update happened to ADD while leaving
        everything it updated untouched — not a rollback of anything a user asked
        about. And the product rules out removal outright.
        """
        states = {
            "added": {
                "create_status": "created",
                "runtime_resource_id": "x",
                "update_status": "added",
            },
            "updated": {"update_status": "failed"},
        }
        actions = available_actions(
            state=JobState.PARTIAL_FAILED.value,
            resource_states=states,
            kind=JobKind.UPDATE.value,
        )
        assert "rollback" not in actions
        assert "retry" in actions
        # The same rows on an IMPORT job do offer rollback — which is what shows the
        # omission is the `kind` branch and not an accident of the fixture.
        assert "rollback" in available_actions(
            state=JobState.PARTIAL_FAILED.value, resource_states=states
        )

    def test_an_update_never_offers_reactivate(self):
        """Activation is part of the update's own verb (`post_update_activate`), so an
        inactive row after an update means the update failed, and the answer is retry.
        """
        states = {
            "a": {
                "create_status": "created_inactive",
                "runtime_resource_id": "x",
                "activated": False,
                "rollback_status": "none",
                "update_status": "failed",
            }
        }
        assert "reactivate" not in available_actions(
            state=JobState.COMPLETED.value,
            resource_states=states,
            kind=JobKind.UPDATE.value,
        )
        assert "reactivate" in available_actions(
            state=JobState.COMPLETED.value, resource_states=states
        )

    def test_an_import_job_may_still_cancel_from_a_bindings_park(self):
        assert "cancel" in available_actions(
            state=JobState.AWAITING_BINDINGS.value, resource_states={}
        )

    def test_the_lock_withholds_resolve_conflicts(self):
        """Someone else is already resuming it.

        This is only reachable because **parking releases the lock** (the plan phase
        transitions with ``active_action=none``). Held through the park — which is what
        happened, since release otherwise occurs only on a terminal transition — a parked
        update offered nothing but ``cancel`` and the state had no exit at all.
        """
        assert available_actions(
            state=JobState.AWAITING_CONFLICT_RESOLUTION.value,
            resource_states={"a": {"update_status": "conflict"}},
            active_action=ActiveAction.UPDATE.value,
            kind=JobKind.UPDATE.value,
        ) == ["cancel"]

    def test_an_in_flight_task_withholds_retry_on_an_update_too(self):
        """A dispatched task can still write, and retrying against a moving
        record races it."""
        assert "retry" not in available_actions(
            state=JobState.FAILED.value,
            resource_states={"a": {"update_status": "failed"}},
            in_flight_tasks=1,
            kind=JobKind.UPDATE.value,
        )


class TestUpdateTransitions:
    def test_validating_may_park_on_conflicts(self):
        assert_transition(JobState.VALIDATING.value, JobState.AWAITING_CONFLICT_RESOLUTION.value)

    def test_a_conflict_park_resumes_cancels_or_expires(self):
        for target in (
            JobState.IN_PROGRESS.value,
            JobState.CANCELLED.value,
            JobState.FAILED.value,
            JobState.PARTIAL_FAILED.value,
        ):
            assert_transition(JobState.AWAITING_CONFLICT_RESOLUTION.value, target)

    def test_a_run_in_progress_cannot_park_on_conflicts(self):
        """A precondition failure mid-run means the plan is STALE.

        Re-parking to ask about a diff computed against a base that no longer describes
        the resource would invite a decision on stale information. Such a row is
        recorded ``conflict`` and the job finalizes.
        """
        with pytest.raises(ValueError):
            assert_transition(
                JobState.IN_PROGRESS.value, JobState.AWAITING_CONFLICT_RESOLUTION.value
            )


class TestAPendingUpdateRowIsOutstandingWork:
    """A row the run never reached must not let the job report success.

    ``pending`` was in neither the satisfied nor the unsatisfied set, so a job carrying one
    beside satisfied rows returned ``completed`` — at which point ``available_actions``
    offers no retry and the row can never be driven. ``update_retry_candidates`` already
    admitted ``pending`` as retryable, so the two functions contradicted each other and
    the retry candidate was unreachable by construction.
    """

    @staticmethod
    def _rows(*statuses: str) -> dict[str, dict[str, str]]:
        return {f"r{i}": {"update_status": s} for i, s in enumerate(statuses)}

    def test_pending_beside_satisfied_is_partial_not_completed(self) -> None:
        from templates.domain.import_state import JobState, update_terminal_state_for

        assert (
            update_terminal_state_for(self._rows("updated", "pending"))
            == JobState.PARTIAL_FAILED.value
        )

    def test_pending_alone_is_failed(self) -> None:
        from templates.domain.import_state import JobState, update_terminal_state_for

        assert update_terminal_state_for(self._rows("pending")) == JobState.FAILED.value

    def test_a_wholly_satisfied_job_still_completes(self) -> None:
        from templates.domain.import_state import JobState, update_terminal_state_for

        assert (
            update_terminal_state_for(
                self._rows("updated", "unchanged", "skipped_kept_mine", "orphaned")
            )
            == JobState.COMPLETED.value
        )

    def test_the_state_it_returns_is_one_that_offers_the_retry(self) -> None:
        """The point of the fix: the row `update_retry_candidates` names is now reachable."""
        from templates.domain.import_state import (
            JobAction,
            available_actions,
            update_retry_candidates,
            update_terminal_state_for,
        )

        rows = self._rows("updated", "pending")
        assert update_retry_candidates(rows) == ("r1",)
        state = update_terminal_state_for(rows)
        assert JobAction.RETRY.value in available_actions(
            state=state,
            resource_states=rows,
            active_action="none",
            in_flight_tasks=0,
            kind="update",
        )
