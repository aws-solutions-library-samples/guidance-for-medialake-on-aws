"""The workflow-existence projection's pure half.

Two subjects, and the second one is the whole reason this module exists separately:

1. **Event routing** — which `media-lake.pipelines` events change the projection, and how.
2. **What may be CONCLUDED** from it. The projection is event-fed with no backfill, so it
   holds three states rather than two: a live row (exists), a tombstone (deleted), and
   nothing at all (unknown). Every consumer question has to be answerable from positive
   evidence, because a design that read absence as "missing" would report every workflow
   in every tenant as gone on the day it shipped.
"""

from __future__ import annotations

import pytest
from domain.workflow_projection import (
    DETAIL_PIPELINE_CREATED,
    DETAIL_PIPELINE_CREATED_FROM_TEMPLATE,
    DETAIL_PIPELINE_DELETED,
    DETAIL_PIPELINE_DEPLOYED,
    DETAIL_PIPELINE_UPDATED,
    PIPELINE_DETAIL_TYPES,
    WORKFLOW_DELETE,
    WORKFLOW_NOOP,
    WORKFLOW_UPSERT,
    build_workflow_row,
    deleted_workflow_ids,
    known_workflow_ids,
    plan_workflow_delta,
)

_TENANT = "tenant-a"


def _detail(**kwargs):
    return {"tenant_id": _TENANT, "pipeline_id": "wf-1", **kwargs}


class TestTheEventsItSubscribesTo:
    def test_the_create_family_and_deploy_upsert(self):
        for detail_type in (
            DETAIL_PIPELINE_CREATED,
            DETAIL_PIPELINE_CREATED_FROM_TEMPLATE,
            DETAIL_PIPELINE_UPDATED,
            DETAIL_PIPELINE_DEPLOYED,
        ):
            delta = plan_workflow_delta(detail_type, _detail(name="Rebuild proxies"))
            assert delta.action == WORKFLOW_UPSERT, detail_type
            assert delta.workflow_id == "wf-1"

    def test_deleted_removes(self):
        delta = plan_workflow_delta(DETAIL_PIPELINE_DELETED, _detail())
        assert (delta.action, delta.workflow_id) == (WORKFLOW_DELETE, "wf-1")

    def test_a_FAILED_deploy_is_deliberately_not_subscribed(self):
        """A failed deploy does not unmake a pipeline.

        The row stays, the pipeline still exists, and a view binding it is not drifted.
        Subscribing would have produced a flag that appears and disappears with somebody
        else's build failures.
        """
        assert "PipelineDeploymentFailed" not in PIPELINE_DETAIL_TYPES
        assert plan_workflow_delta("PipelineDeploymentFailed", _detail()).action == WORKFLOW_NOOP

    def test_execution_events_are_not_existence(self):
        """A RUN is not the workflow. These are the busiest events in the platform and
        none of them changes whether a workflow exists."""
        for detail_type in ("ExecutionStarted", "ExecutionCompleted", "ExecutionFailed"):
            assert detail_type not in PIPELINE_DETAIL_TYPES
            assert plan_workflow_delta(detail_type, _detail()).action == WORKFLOW_NOOP

    @pytest.mark.parametrize(
        "detail", [None, {}, {"tenant_id": _TENANT}, {"pipeline_id": "wf-1"}, "nonsense"]
    )
    def test_a_detail_missing_its_ids_is_a_noop_not_a_raise(self, detail):
        """An event we cannot act on is not a failure. Raising would put it in a retry
        loop and fill a DLQ with records that will never become actionable."""
        assert plan_workflow_delta(DETAIL_PIPELINE_CREATED, detail).action == WORKFLOW_NOOP


class TestDeployedIsTriStateOnPurpose:
    """Events arrive out of order, and each one knows different things."""

    def test_deploy_asserts_deployed(self):
        assert plan_workflow_delta(DETAIL_PIPELINE_DEPLOYED, _detail()).deployed is True

    @pytest.mark.parametrize(
        "detail_type",
        [DETAIL_PIPELINE_CREATED, DETAIL_PIPELINE_CREATED_FROM_TEMPLATE, DETAIL_PIPELINE_UPDATED],
    )
    def test_every_other_upsert_asserts_NOTHING_about_deployment(self, detail_type):
        """``None``, never ``False``.

        ``PipelineUpdated`` arriving after ``PipelineDeployed`` is ordinary, and a coerced
        ``False`` would silently un-deploy a live workflow in the projection.
        """
        assert plan_workflow_delta(detail_type, _detail()).deployed is None

    def test_the_row_omits_what_the_event_did_not_state(self):
        """Omission is what lets the repository's merge leave a prior value alone. A row
        that always carried every key would make every upsert a full overwrite."""
        assert build_workflow_row(workflow_id="wf-1", name=None, deployed=None, now="t") == {
            "workflow_id": "wf-1",
            "updated_at": "t",
        }
        assert build_workflow_row(workflow_id="wf-1", name="N", deployed=True, now="t") == {
            "workflow_id": "wf-1",
            "updated_at": "t",
            "name": "N",
            "deployed": True,
        }


class TestTheNameIsSugarAndItsAbsenceNeverBlocksTheFact:
    def test_deploy_carries_pipeline_name_and_create_carries_name(self):
        """Two different attributes for the same thing, in the pipelines contract."""
        assert (
            plan_workflow_delta(
                DETAIL_PIPELINE_DEPLOYED, _detail(pipeline_name="Deployed name")
            ).name
            == "Deployed name"
        )
        assert plan_workflow_delta(DETAIL_PIPELINE_CREATED, _detail(name="Created name")).name == (
            "Created name"
        )

    def test_an_update_with_no_name_still_records_existence(self):
        delta = plan_workflow_delta(DETAIL_PIPELINE_UPDATED, _detail())
        assert delta.action == WORKFLOW_UPSERT
        assert delta.name is None


class TestDeletionIsPositiveEvidenceAndAbsenceIsNot:
    """The asymmetry the whole projection is built on.

    A tombstone is something we OBSERVED (``PipelineDeleted`` arrived). An absence is
    something we never heard about, on a projection with no backfill. Only the first can
    support a conclusion, and keeping them distinct is what lets the drift plane flag a
    genuinely deleted workflow without flagging every workflow older than this worker.
    """

    def test_tombstones_answer_the_ids_they_carry(self):
        rows = [{"workflow_id": "wf-1"}, {"workflow_id": "wf-2"}]
        assert deleted_workflow_ids(rows) == frozenset({"wf-1", "wf-2"})

    def test_no_tombstones_means_nothing_is_known_deleted_not_that_nothing_exists(self):
        answer = deleted_workflow_ids([])
        assert answer == frozenset()
        assert answer is not None

    @pytest.mark.parametrize(
        "rows", [None, "nonsense", [None, {}, {"workflow_id": ""}, {"workflow_id": 7}]]
    )
    def test_malformed_rows_are_skipped_rather_than_crashing_the_read(self, rows):
        assert deleted_workflow_ids(rows) == frozenset()

    def test_the_completeness_question_answers_NONE_whatever_it_is_given(self):
        """``known_workflow_ids`` is a documented dead end, not an oversight.

        "Is this id absent from the set of workflows that exist" is the one workflow
        question a projection with no backfill cannot answer, so it answers ``None``
        rather than answering wrongly. Passing rows changes nothing — that is the point:
        an earlier version returned the accumulated ids behind a completeness marker,
        and the marker could only ever mean "events have been flowing".
        """
        for rows in (None, [], [{"workflow_id": "wf-1"}, {"workflow_id": "wf-2"}]):
            assert known_workflow_ids(rows) is None

    def test_the_marker_api_is_GONE_not_merely_unused(self):
        """A function nobody calls is a function somebody will call.

        The marker's failure mode was that it read like completeness at every call site,
        so removing the callers was not enough — the vocabulary had to go too, or the next
        author wires it back in.
        """
        import domain.workflow_projection as module

        for removed in (
            "build_workflow_sync_marker",
            "projection_is_authoritative",
        ):
            assert not hasattr(module, removed), removed


class TestTheWorkflowRuleStaysSilentAndSaysWhy:
    """The decision the workflow projection made against its predecessor's expectation.

    The semantic validator left ``WORKFLOW_RULE_IS_ADVISORY`` saying it would flip to False
    when the projection landed. Building the projection is what made the flip impossible for now:
    ENTITYVIEW-027 asks whether a bound id is absent from the set of workflows that exist,
    and that set is unknowable without a backfill route the pipelines domain does not
    expose. An id the rule cannot find might be deleted, or might merely predate the
    projection — and refusing a save on the second reading blocks correctly-authored work.

    So the rule is silent in every deployment today, the drift plane covers the case that
    actually matters (a workflow that was deleted, from a tombstone), and these rows pin
    both halves so a future flip is a deliberate change with tests to update.
    """

    _DEFINITION = {
        "entityTypeId": "person",
        "sections": [{"id": "s", "component": "metadata-table"}],
        "actions": [
            {"placement": "header", "actionType": "workflow-trigger", "workflowId": "wf-gone"}
        ],
    }

    def test_the_resolver_hands_the_rule_nothing_to_refute(self):
        """The seam is typed and centralized, so the flip is one function's return value."""
        from domain.view_semantics import ResolutionInputs, validate_semantics

        silent = validate_semantics(self._DEFINITION, ResolutionInputs(known_workflow_ids=None))
        assert [f.code for f in silent if f.code == "ENTITYVIEW-027"] == []

    def test_the_rule_itself_still_works_for_the_day_the_set_exists(self):
        """The silence is the RESOLVER's, not the rule's. Pinned separately so a future
        backfill only has to change where the set comes from."""
        from domain.view_semantics import ResolutionInputs, validate_semantics

        firing = validate_semantics(
            self._DEFINITION, ResolutionInputs(known_workflow_ids=frozenset({"wf-other"}))
        )
        assert [f.code for f in firing if f.code == "ENTITYVIEW-027"] == ["ENTITYVIEW-027"]

    def test_and_even_then_it_does_not_refuse_the_write(self):
        """A warning, so the save completes. The consequences live on the drift plane's flag
        and on the reader's fail-closed ``runWorkflow`` — neither of which costs a write."""
        from domain.view_semantics import (
            SEVERITY_WARNING,
            ResolutionInputs,
            blocking_findings,
            validate_semantics,
        )

        findings = validate_semantics(
            self._DEFINITION, ResolutionInputs(known_workflow_ids=frozenset())
        )
        workflow = [f for f in findings if f.code == "ENTITYVIEW-027"]
        assert [f.severity for f in workflow] == [SEVERITY_WARNING]
        assert blocking_findings(workflow) == []

    def test_the_seam_is_still_a_named_constant(self):
        """Kept as one so the flip stays a one-line change with a test pointed at it —
        which is what this class is."""
        from domain.view_semantics import WORKFLOW_RULE_IS_ADVISORY

        assert WORKFLOW_RULE_IS_ADVISORY is True
