"""Per-resource dispositions, not a job-level verb.

The single thing this design gets right that a naive one gets wrong: **update is not
one operation**. The four destinations have structurally different version models, so
"update the resource" is correct for exactly one of them — and the two consequences
(additive vs mutating, reversible vs not) have to be in the plan rather than
discovered at execution time.

These tests pin the disposition ladder (which is refuse-first on purpose), the verb
table, and what a user is allowed to choose about a conflict.

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.import_plan import EntryRef
from templates.domain.reconcile import reconcile
from templates.domain.update_plan import (
    REVERSIBLE_DESTINATIONS,
    Choice,
    Disposition,
    UpdatePlan,
    UpdateResourcePlan,
    UpdateVerb,
    choose_disposition,
    levels_for,
    update_verb_for,
    within_diff_budget,
)

_CLEAN = reconcile({"a": 1}, {"a": 1}, {"a": 2})
_CONFLICTED = reconcile({"a": 1}, {"a": 3}, {"a": 2})
_NOOP = reconcile({"a": 1}, {"a": 1}, {"a": 1})


def _decide(**over):
    base = {
        "in_source": True,
        "in_target": True,
        "runtime_resource_id": "pl-1",
        "live": True,
        "updatable": True,
        "reconciled": _CLEAN,
    }
    base.update(over)
    return choose_disposition(**base)


class TestDispositionLadder:
    """The order of the tests IS the policy, and it is refuse-first."""

    def test_a_clean_author_change_is_an_update(self) -> None:
        assert _decide()[0] == Disposition.UPDATE.value

    def test_a_resource_missing_from_the_target_is_never_deleted(self) -> None:
        """Deleting would make the planner an uninstall path and would
        destroy a resource the tenant may now depend on."""
        disposition, reason = _decide(in_target=False)
        assert disposition == Disposition.REMOVED_FROM_TEMPLATE.value
        assert "keeps running" in reason

    def test_removal_outranks_every_other_test(self) -> None:
        """Not a failure and not an update — so it is decided before the refusals.

        A resource absent from the target has no reconcile result and no live copy to
        speak of; letting a later test claim it would report a genuine, expected
        outcome as a refusal.
        """
        assert (
            _decide(in_target=False, live=False, updatable=False, reconciled=None)[0]
            == Disposition.REMOVED_FROM_TEMPLATE.value
        )

    def test_a_resource_new_in_the_target_is_added(self) -> None:
        disposition, _ = _decide(in_source=False, runtime_resource_id=None, reconciled=None)
        assert disposition == Disposition.ADD.value

    def test_a_resource_the_tenant_deleted_is_refused_not_recreated(self) -> None:
        """Same rule the retry predicate already applies: a resource deliberately
        deleted is never resurrected."""
        disposition, reason = _decide(live=False)
        assert disposition == Disposition.REFUSED.value
        assert "never re-creates" in reason

    def test_a_missing_runtime_id_is_refused(self) -> None:
        assert _decide(runtime_resource_id=None)[0] == Disposition.REFUSED.value

    def test_a_destination_with_no_update_route_is_refused_not_guessed(self) -> None:
        """Fail closed. Inventing "PATCH the item, it usually works" is how an
        import engine silently destroys tenant content."""
        disposition, reason = _decide(updatable=False)
        assert disposition == Disposition.REFUSED.value
        assert "no update route" in reason

    def test_an_unverifiable_base_is_refused_never_merged(self) -> None:
        """A wrong base makes every field verdict wrong in a *plausible* way — the
        author's changes read as tenant drift and the tenant's read as converged. That
        is worse than a visible refusal."""
        disposition, reason = _decide(reconciled=None)
        assert disposition == Disposition.REFUSED.value
        assert "could not be reconstructed and verified" in reason

    def test_colliding_edits_park_rather_than_resolving(self) -> None:
        disposition, reason = _decide(reconciled=_CONFLICTED)
        assert disposition == Disposition.CONFLICT.value
        assert "both by the template" in reason

    def test_a_target_that_changes_nothing_here_is_unchanged(self) -> None:
        assert _decide(reconciled=_NOOP)[0] == Disposition.UNCHANGED.value

    def test_a_converged_change_is_unchanged_not_an_update(self) -> None:
        """Both sides moved to the same value, so there is nothing left to send."""
        converged = reconcile({"a": 1}, {"a": 2}, {"a": 2})
        assert _decide(reconciled=converged)[0] == Disposition.UNCHANGED.value


class TestVerbTable:
    """Which verb, per destination — a row, never a branch in the executor."""

    @pytest.mark.parametrize(
        ("destination", "verb"),
        [
            ("schemas", UpdateVerb.NEW_VERSION.value),
            ("prompts", UpdateVerb.NEW_VERSION.value),
            ("pipelines", UpdateVerb.PATCH_AND_REDEPLOY.value),
            # Agents and skills republish a new version rather than
            # patching in place, the same NEW_VERSION shape as schemas and prompts.
            ("agents", UpdateVerb.NEW_VERSION.value),
            ("skills", UpdateVerb.NEW_VERSION.value),
        ],
    )
    def test_each_destination_updates_by_its_own_version_model(self, destination, verb) -> None:
        assert update_verb_for(destination, Disposition.UPDATE.value) == verb

    def test_an_added_resource_gets_no_update_verb(self) -> None:
        """It goes through the CREATE path. An update verb would invite an executor to
        patch a resource that does not exist yet."""
        assert update_verb_for("pipelines", Disposition.ADD.value) == UpdateVerb.NONE.value

    @pytest.mark.parametrize(
        "disposition",
        [
            Disposition.UNCHANGED.value,
            Disposition.REMOVED_FROM_TEMPLATE.value,
            Disposition.REFUSED.value,
        ],
    )
    def test_no_destination_call_is_planned_for_a_non_acting_disposition(self, disposition) -> None:
        assert update_verb_for("schemas", disposition) == UpdateVerb.NONE.value

    def test_a_conflict_reports_how_it_would_land_if_resolved(self) -> None:
        """A conflict is a decision *pending*, not a decision made.

        `take_theirs` and `merge` both go down the update path, so reporting `none` would
        describe the one outcome — `keep_mine` — that has not been chosen yet.
        """
        assert (
            update_verb_for("schemas", Disposition.CONFLICT.value) == UpdateVerb.NEW_VERSION.value
        )

    def test_an_unknown_destination_gets_no_verb_rather_than_a_default(self) -> None:
        assert update_verb_for("spaceship", Disposition.UPDATE.value) == UpdateVerb.NONE.value


class TestReversibility:
    """The agent problem."""

    def test_every_updatable_destination_is_reversible_by_republish(self) -> None:
        """The agents API removed the one irreversible update: an agent now republishes a
        new `AgentVersion` and re-points the default, so the prior version stays and a
        revert is re-pointing it — the same reversibility schemas, prompts and pipelines
        already had. Skills gained the same republish update. `nodes` has no update route
        at all, so the question does not arise.
        """
        for destination in ("schemas", "prompts", "pipelines", "agents", "skills"):
            assert REVERSIBLE_DESTINATIONS[destination] is True, destination
        assert REVERSIBLE_DESTINATIONS["nodes"] is False

    def test_the_plan_surfaces_irreversible_resources_at_the_top_level(self) -> None:
        """A user must be told before approving the whole update, not while reading
        down a list. "We changed your agent and cannot undo it" is not an acceptable
        outcome of clicking a chip."""
        plan = UpdatePlan(
            from_entry=EntryRef(plane="package", entry_id="pkg", version="1.0.0"),
            to_version="1.1.0",
            resources=(
                UpdateResourcePlan(
                    resource_logical_id="agent.a",
                    kind="agent",
                    destination="agents",
                    disposition=Disposition.UPDATE.value,
                    reversible=False,
                ),
                UpdateResourcePlan(
                    resource_logical_id="prompt.p",
                    kind="prompt",
                    destination="prompts",
                    disposition=Disposition.UPDATE.value,
                    reversible=True,
                ),
            ),
        )
        assert plan.irreversible == ("agent.a",)

    def test_a_resource_that_does_nothing_is_not_reported_as_irreversible(self) -> None:
        plan = UpdatePlan(
            from_entry=EntryRef(plane="package", entry_id="pkg", version="1.0.0"),
            resources=(
                UpdateResourcePlan(
                    resource_logical_id="agent.a",
                    kind="agent",
                    destination="agents",
                    disposition=Disposition.UNCHANGED.value,
                    reversible=False,
                ),
            ),
        )
        assert plan.irreversible == ()


class TestConflictChoices:
    """A conflict is never auto-resolved and never silently overwritten."""

    def _conflicted(self, **over) -> UpdateResourcePlan:
        base = {
            "resource_logical_id": "r",
            "kind": "pipeline",
            "destination": "pipelines",
            "disposition": Disposition.CONFLICT.value,
            "reversible": True,
        }
        base.update(over)
        return UpdateResourcePlan(**base)

    def test_keep_mine_is_always_available(self) -> None:
        """Skipping is the one answer that can never destroy anything."""
        assert Choice.KEEP_MINE.value in self._conflicted(reversible=False).available_choices

    def test_take_theirs_requires_the_update_to_be_reversible(self) -> None:
        """ "Discard your edit" is only an acceptable offer when it can be undone."""
        assert Choice.TAKE_THEIRS.value in self._conflicted().available_choices
        assert Choice.TAKE_THEIRS.value not in self._conflicted(reversible=False).available_choices

    def test_merge_requires_the_drift_to_have_been_fully_observable(self) -> None:
        """A merge writes field-by-field and cannot write over a field nobody read."""
        assert Choice.MERGE.value in self._conflicted().available_choices
        assert Choice.MERGE.value not in self._conflicted(unobservable=("body",)).available_choices

    def test_no_choices_are_offered_where_there_is_nothing_to_choose(self) -> None:
        assert self._conflicted(disposition=Disposition.UPDATE.value).available_choices == ()
        assert self._conflicted(disposition=Disposition.REFUSED.value).available_choices == ()


class TestPlanLevel:
    def _plan(self, *resources, **over) -> UpdatePlan:
        base = {
            "from_entry": EntryRef(plane="package", entry_id="pkg", version="1.0.0"),
            "to_version": "1.1.0",
            "resources": resources,
        }
        base.update(over)
        return UpdatePlan(**base)

    def _row(self, logical_id, disposition) -> UpdateResourcePlan:
        return UpdateResourcePlan(
            resource_logical_id=logical_id,
            kind="prompt",
            destination="prompts",
            disposition=disposition,
        )

    def test_a_conflict_blocks_submission(self) -> None:
        """Same shape as the import preview's `would_park`: the preview says so before
        the user commits, rather than the user finding out from a job that stopped."""
        plan = self._plan(self._row("a", Disposition.CONFLICT.value))
        assert plan.blocked
        assert plan.conflicted == ("a",)

    def test_a_refusal_blocks_submission(self) -> None:
        assert self._plan(self._row("a", Disposition.REFUSED.value)).blocked

    def test_an_orphaned_resource_does_not_block(self) -> None:
        """It is reported, not fixed — and there is nothing for a user to decide."""
        plan = self._plan(self._row("a", Disposition.REMOVED_FROM_TEMPLATE.value))
        assert plan.blocked is False
        assert plan.orphaned == ("a",)

    def test_a_plan_of_unchanged_resources_is_a_noop(self) -> None:
        plan = self._plan(
            self._row("a", Disposition.UNCHANGED.value),
            self._row("b", Disposition.UNCHANGED.value),
        )
        assert plan.is_noop

    def test_a_release_and_an_adopt_count_as_acting(self) -> None:
        # Shared installations: releasing a resource removes this installation's use
        # (and may delete it); adopting attaches the installation. Both change things.
        assert self._plan(self._row("a", Disposition.REMOVED_FROM_TEMPLATE.value)).is_noop is False
        assert self._plan(self._row("a", Disposition.ADOPT.value)).is_noop is False

    def test_an_add_counts_as_acting(self) -> None:
        assert self._plan(self._row("a", Disposition.ADD.value)).is_noop is False

    def test_the_api_response_carries_the_blocking_facts(self) -> None:
        plan = self._plan(
            self._row("a", Disposition.CONFLICT.value),
            self._row("b", Disposition.REMOVED_FROM_TEMPLATE.value),
        )
        body = plan.to_api_response()
        assert body["blocked"] is True
        assert body["conflicted"] == ["a"]
        assert body["orphaned"] == ["b"]
        assert body["to_version"] == "1.1.0"


class TestLevels:
    """Dependency order is reused from the source job, never recomputed.

    An update has the same ordering problem as an import — a prompt that pins a schema
    must be updated after it — and deriving it from anything other than the structure
    creation walked lets the two drift.
    """

    def _row(self, logical_id) -> UpdateResourcePlan:
        return UpdateResourcePlan(
            resource_logical_id=logical_id,
            kind="prompt",
            destination="prompts",
            disposition=Disposition.UPDATE.value,
        )

    def test_it_follows_the_source_plans_order(self) -> None:
        assert levels_for(
            [self._row("pipeline"), self._row("schema"), self._row("prompt")],
            [["schema"], ["prompt"], ["pipeline"]],
        ) == (("schema",), ("prompt",), ("pipeline",))

    def test_a_level_with_nothing_wanted_is_dropped_not_left_empty(self) -> None:
        assert levels_for([self._row("a")], [["a"], ["b"]]) == (("a",),)

    def test_an_added_resource_goes_last(self) -> None:
        """Nothing existing can depend on it, and it may depend on existing ones."""
        assert levels_for([self._row("a"), self._row("new")], [["a"]]) == (("a",), ("new",))

    def test_the_tail_is_deterministic(self) -> None:
        """Two previews of the same update must order identically."""
        assert levels_for([self._row("z"), self._row("y")], []) == (("y", "z"),)


class TestWithinDiffBudget:
    """The frozen plan lives in one DynamoDB item. 400 KB, hard, shared.

    Bounded at preview, because the alternative is discovering the oversize inside
    ``transact_write_items`` at submit — an unmapped 500 on a click the user was told
    would work, and a plan parked at the ceiling that ``set_update_choices`` can then
    never resolve.
    """

    @staticmethod
    def _row(logical_id: str, *, conflict_chars: int = 0) -> UpdateResourcePlan:
        from templates.domain.reconcile import FieldConflict

        conflicts = ()
        if conflict_chars:
            blob = "x" * conflict_chars
            conflicts = (FieldConflict(path="content", base=blob, theirs=blob, target=blob),)
        return UpdateResourcePlan(
            resource_logical_id=logical_id,
            kind="prompt",
            destination="prompts",
            disposition=(
                Disposition.CONFLICT.value if conflict_chars else Disposition.UPDATE.value
            ),
            reversible=True,
            conflicts=conflicts,
        )

    def test_a_plan_under_budget_is_returned_untouched(self) -> None:
        rows = [self._row("a", conflict_chars=10), self._row("b")]
        assert within_diff_budget(rows, budget=100_000) == tuple(rows)

    def test_the_largest_resource_is_refused_and_the_rest_survive(self) -> None:
        """The fewest resources lost, and the outcome does not depend on union order."""
        out = within_diff_budget(
            [self._row("small", conflict_chars=50), self._row("huge", conflict_chars=5_000)],
            budget=1_000,
        )
        by_id = {row.resource_logical_id: row for row in out}
        assert by_id["huge"].disposition == Disposition.REFUSED.value
        assert by_id["small"].disposition == Disposition.CONFLICT.value

    def test_a_refused_row_carries_no_diff_at_all(self) -> None:
        """Clearing it is what reclaims the bytes — the refusal is not cosmetic."""
        (row,) = within_diff_budget([self._row("huge", conflict_chars=5_000)], budget=100)
        assert row.conflicts == ()
        assert row.template_changes == ()
        assert row.tenant_drift == ()
        assert "too large" in row.reason

    def test_a_refused_row_has_no_verb_and_offers_no_choices(self) -> None:
        """Nothing will be sent for it, so advertising an update verb would invite an
        executor to patch it, and offering ``take_theirs`` would offer a decision that
        cannot be carried out."""
        (row,) = within_diff_budget([self._row("huge", conflict_chars=5_000)], budget=100)
        assert row.update_verb == UpdateVerb.NONE.value
        assert row.available_choices == ()

    def test_a_refusal_blocks_the_plan_rather_than_shrinking_it_silently(self) -> None:
        """A refused resource is not quietly dropped: ``blocked`` is what stops the
        submit, so the user is told before committing."""
        rows = within_diff_budget([self._row("huge", conflict_chars=5_000)], budget=100)
        plan = UpdatePlan(
            from_entry=EntryRef(plane="package", entry_id="p", version="1.0.0"), resources=rows
        )
        assert plan.refused == ("huge",)
        assert plan.blocked is True

    def test_it_is_deterministic_across_equal_sizes(self) -> None:
        """Ties break on logical id, so two previews of one update cannot refuse
        different resources."""
        rows = [self._row(name, conflict_chars=2_000) for name in ("b", "a", "c")]
        first = within_diff_budget(rows, budget=3_000)
        second = within_diff_budget(list(reversed(rows)), budget=3_000)
        refused_first = {r.resource_logical_id for r in first if r.disposition == "refused"}
        refused_second = {r.resource_logical_id for r in second if r.disposition == "refused"}
        assert refused_first == refused_second


class TestIsNoopGivenChoices:
    """A conflict the user answered with ``take_theirs`` or ``merge`` is work.

    ``is_noop`` reads dispositions only, so a ``CONFLICT`` row counts as no work. Judging
    the submit with it refused a plan whose only rows were conflicts with "would change
    nothing" — the moment after the user had chosen to take the template's version. That
    made ``take_theirs`` unreachable for any resource whose plan carried nothing else.
    """

    @staticmethod
    def _conflicted(logical_id: str = "prompt.system") -> UpdatePlan:
        from templates.domain.reconcile import FieldConflict

        row = UpdateResourcePlan(
            resource_logical_id=logical_id,
            kind="prompt",
            destination="prompts",
            disposition=Disposition.CONFLICT.value,
            reversible=True,
            conflicts=(FieldConflict(path="content", base="a", theirs="b", target="c"),),
        )
        return UpdatePlan(
            from_entry=EntryRef(plane="package", entry_id="p", version="1.0.0"),
            to_version="2.0.0",
            resources=(row,),
        )

    def test_an_unanswered_conflict_is_work_because_the_job_will_park_and_ask(self) -> None:
        """Something happens — the run starts, stops and asks. Calling it a no-op refused
        the submit with "would change nothing" and left no way to reach the decision."""
        assert self._conflicted().is_noop_given({}) is False

    def test_take_theirs_makes_it_work(self) -> None:
        assert self._conflicted().is_noop_given({"prompt.system": "take_theirs"}) is False

    def test_merge_makes_it_work(self) -> None:
        assert self._conflicted().is_noop_given({"prompt.system": "merge"}) is False

    def test_keep_mine_leaves_it_a_noop(self) -> None:
        """`keep_mine` is the answer that leaves the resource alone, so a plan answered
        entirely that way really does change nothing."""
        assert self._conflicted().is_noop_given({"prompt.system": "keep_mine"}) is True

    def test_a_choice_for_a_resource_not_in_the_plan_leaves_the_conflict_undecided(self) -> None:
        """So the plan is still work: the real conflict has no answer and will park."""
        assert self._conflicted().is_noop_given({"someone.else": "take_theirs"}) is False

    def test_only_keep_mine_everywhere_is_a_real_noop(self) -> None:
        """The one answer that leaves the resource alone."""
        assert self._conflicted().is_noop_given({"prompt.system": "keep_mine"}) is True

    def test_the_disposition_only_reading_is_unchanged(self) -> None:
        """`is_noop` keeps its old meaning — callers holding no choices still need it."""
        assert self._conflicted().is_noop is True
