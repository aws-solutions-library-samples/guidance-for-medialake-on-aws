# ruff: noqa: F811 — `env`, `handler_fn` and `api` are fixtures imported from the sibling API suites
"""Regression tests for the reviews-domain review findings (lifecycle batch).

Each test pins one defect from the design notes
and fails on the code that had it:

- RV-001: a TEAM decision closed a row keyed by the deciding USER, creating a phantom
  ``ASSIGNMENT#TEAM#{userId}`` item that broke every later row listing. Restated for
  queues: a claimant's decision closes the rows that exist and writes no new one.
- RV-002: a due-date edit replaced both schedules but discarded their new fencing refs.
- RV-003: resubmit had no status precondition and reopened terminal reviews.
- RV-026: a ``changes_requested`` review could still be decided.
- RV-027: resubmit reopened reassigned-away and skipped reviewers' rows.
- Invariant I3: a reviewer whose row was closed could still decide via ``assignees``.
"""

from __future__ import annotations

import json

import pytest
from domain.models import AssignmentType, Review, ReviewAsset, ReviewStatus, RowState

from tests.reviews import test_api_reviews as api_tests
from tests.reviews.conftest import TABLE_NAME
from tests.reviews.test_api_decisions import (
    _decision_event,
    _repo,
    _seed_review,
    env,  # noqa: F401
    handler_fn,  # noqa: F401
)
from tests.reviews.test_api_reviews import api  # noqa: F401


def _queued_review(reviews_table):
    """An unassigned review in General, as a producer that names no one creates it."""
    from domain.models import Priority, ReviewType

    repo = _repo(reviews_table)
    repo.put_review_type(ReviewType(type_id="general", tenant_id="tenant-A", name="General"))
    repo.create_review(
        Review(
            review_id="rev_1",
            tenant_id="tenant-A",
            title="t",
            type_id="general",
            queue_id="general",
            priority=Priority.NORMAL,
            assets=[ReviewAsset(asset_id="a1")],
            due_at="2026-09-01T00:00:00Z",
            version=1,
            created_by="creator",
            created_at="2026-07-22T00:00:00Z",
        )
    )
    return repo


def _raw_assignment_sks(reviews_table) -> list[str]:
    table = reviews_table.Table(TABLE_NAME)
    return sorted(
        item["SK"] for item in table.scan()["Items"] if item["SK"].startswith("ASSIGNMENT#")
    )


# --- RV-001 ------------------------------------------------------------------


def test_a_claimants_decision_closes_existing_rows_and_writes_no_phantom(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    repo = _queued_review(reviews_table)
    # Claimed far in the future so the lease is live whatever the wall clock says.
    assert repo.claim(
        repo.get_review("rev_1"),
        "member-1",
        lease_minutes=30,
        now_iso="2999-01-01T00:00:00.000000Z",
    )
    resp = handler(_decision_event({"decision": "approve"}, claims={"sub": "member-1"}), ctx)
    assert resp["statusCode"] == 201, resp["body"]
    assert _raw_assignment_sks(reviews_table) == [
        "ASSIGNMENT#QUEUE#general",
        "ASSIGNMENT#USER#member-1",
    ]
    rows = {r.assignee_id: r for r in repo.list_assignment_rows("rev_1")}
    assert rows["member-1"].row_state == RowState.DONE and not rows["member-1"].is_open
    # The queue row closes in the indexer's finalizing sweep (SUP-2); until then the
    # decided review is filtered out of its queue by status.
    assert repo.list_queue_reviews("general")[0] == []


def test_admin_decision_without_an_assignment_writes_no_row(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table)
    resp = handler(
        _decision_event(
            {"decision": "approve"},
            claims={"sub": "an-admin", "custom:permissions": "reviews:admin,reviews:decide"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 201, resp["body"]
    assert _raw_assignment_sks(reviews_table) == [
        "ASSIGNMENT#QUEUE#general",
        "ASSIGNMENT#USER#reviewer-1",
    ]


def test_a_reviewer_whose_row_was_skipped_cannot_decide(handler_fn, reviews_table):
    """The open assignment row is the authority for acting this cycle (invariant I3)."""
    handler, ctx, _ = handler_fn
    repo = _seed_review(reviews_table)
    repo.close_row("rev_1", "reviewer-1", AssignmentType.USER, RowState.SKIPPED, closed_at="t")
    resp = handler(_decision_event({"decision": "approve"}), ctx)
    assert resp["statusCode"] == 403
    assert repo.get_review("rev_1").status == ReviewStatus.PENDING


# --- RV-026 ------------------------------------------------------------------


def test_a_changes_requested_review_cannot_be_decided(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    repo = _seed_review(reviews_table)
    first = handler(_decision_event({"decision": "request_changes", "notes": "fix"}, idem="a"), ctx)
    assert first["statusCode"] == 201
    second = handler(_decision_event({"decision": "approve"}, idem="b"), ctx)
    assert second["statusCode"] == 409
    assert repo.get_review("rev_1").status == ReviewStatus.CHANGES_REQUESTED


# --- RV-003 / RV-027 -----------------------------------------------------------


@pytest.mark.parametrize(
    "terminal",
    [ReviewStatus.APPROVED, ReviewStatus.REJECTED, ReviewStatus.CANCELLED, ReviewStatus.TIMED_OUT],
)
def test_repository_refuses_to_resubmit_a_terminal_review(reviews_table, terminal):
    from botocore.exceptions import ClientError

    repo = _seed_review(reviews_table)
    review = repo.get_review("rev_1")
    assert repo.transition_status(review, new_status=terminal, now_iso="2026-07-23T00:00:00Z")
    closed = repo.get_review("rev_1")
    with pytest.raises(ClientError):
        repo.resubmit_review(
            closed, expected_version=closed.version, now_iso="2026-07-24T00:00:00Z"
        )
    assert repo.get_review("rev_1").status == terminal


def test_resubmit_reopens_only_the_current_assignees(reviews_table):
    repo = _seed_review(reviews_table)
    # reviewer-1 was reassigned away to reviewer-2, then reviewer-2 requested changes.
    repo.close_row("rev_1", "reviewer-1", AssignmentType.USER, RowState.REASSIGNED, closed_at="t")
    review = repo.get_review("rev_1")
    repo.open_row_for(review, "reviewer-2", AssignmentType.USER, "creator")
    assert repo.update_review_metadata(
        "rev_1", expected_version=review.version, attrs={"assignees": ["reviewer-2"]}, now_iso="t"
    )
    review = repo.get_review("rev_1")
    repo.close_row("rev_1", "reviewer-2", AssignmentType.USER, RowState.DONE, closed_at="t")
    assert repo.transition_status(review, new_status=ReviewStatus.CHANGES_REQUESTED, now_iso="t")
    review = repo.get_review("rev_1")
    updated = repo.resubmit_review(review, expected_version=review.version, now_iso="t2")
    repo.reopen_rows(updated)
    rows = {r.assignee_id: r for r in repo.list_assignment_rows("rev_1")}
    assert rows["reviewer-2"].is_open
    assert not rows["reviewer-1"].is_open
    assert rows["reviewer-1"].row_state == RowState.REASSIGNED


# --- RV-002 ------------------------------------------------------------------


def test_a_due_date_edit_stores_the_new_fencing_refs(api, reviews_table):  # noqa: F811
    handler, ctx, sched = api
    api_tests._seed_type(reviews_table)
    created = handler(
        api_tests._event(
            "POST",
            "/reviews",
            body=api_tests._create_body(),
            claims=api_tests._perms("reviews:create"),
        ),
        ctx,
    )
    review_id = json.loads(created["body"])["data"]["reviewId"]
    resp = handler(
        api_tests._event(
            "PUT",
            f"/reviews/{review_id}",
            body={"dueAt": api_tests.FUTURE_DUE_AT},
            claims=api_tests._perms("reviews:update"),
            path_params={"review_id": review_id},
        ),
        ctx,
    )
    assert resp["statusCode"] == 200, resp["body"]
    from infra.repositories import ReviewRepository

    stored = ReviewRepository(TABLE_NAME, "tenant-A", dynamodb_resource=reviews_table).get_review(
        review_id
    )
    assert (stored.timeout_schedule_ref, stored.sla_schedule_ref) == sched.replace_both.return_value


# --- RV-045, RV-015, RV-052 ---------------------------------------------


def _changes_requested(api_handler, ctx, reviews_table, *, body=None, service=False):
    claims = api_tests._perms("reviews:create")
    if service:
        # Workflow fields are service-only (RV-010): a pipeline node creates these.
        claims["principalType"] = "service"
    created = api_handler(
        api_tests._event("POST", "/reviews", body=body or api_tests._create_body(), claims=claims),
        ctx,
    )
    review_id = json.loads(created["body"])["data"]["reviewId"]
    repo = api_tests._seed_type(reviews_table)
    review = repo.get_review(review_id)
    assert repo.transition_status(
        review,
        new_status=ReviewStatus.CHANGES_REQUESTED,
        now_iso="2026-07-22T00:00:00Z",
        extra_attrs={"sla_breached_at": "2026-07-21T00:00:00Z", "is_overdue": True},
    )
    return repo, review_id


def _resubmit(api_handler, ctx, review_id, perms="reviews:create"):
    return api_handler(
        api_tests._event(
            "POST",
            f"/reviews/{review_id}/resubmit",
            body={"notes": "fixed"},
            claims=api_tests._perms(perms),
            path_params={"review_id": review_id},
        ),
        ctx,
    )


def test_a_workflow_review_cannot_be_resubmitted(api, reviews_table):  # noqa: F811
    handler, ctx, _ = api
    api_tests._seed_type(reviews_table)
    body = api_tests._create_body()
    body.update(workflowExecutionId="exec-1", stepToken="tok-1")
    repo, review_id = _changes_requested(handler, ctx, reviews_table, body=body, service=True)
    # An admin passes the requester check, so the refusal is the workflow rule.
    resp = _resubmit(handler, ctx, review_id, perms="reviews:create,reviews:admin")
    assert resp["statusCode"] == 409
    assert repo.get_review(review_id).status == ReviewStatus.CHANGES_REQUESTED


def test_a_resubmitted_cycle_gets_a_fresh_deadline_and_clean_sla_state(api, reviews_table):  # noqa: F811
    handler, ctx, sched = api
    api_tests._seed_type(reviews_table)
    repo, review_id = _changes_requested(handler, ctx, reviews_table)
    # The previous cycle's deadline has passed.
    repo.table.update_item(
        Key={"PK": f"TENANT#tenant-A#REVIEW#{review_id}", "SK": "METADATA"},
        UpdateExpression="SET due_at = :d, timeout_at = :d",
        ExpressionAttributeValues={":d": "2020-01-01T00:00:00Z"},
    )
    resp = _resubmit(handler, ctx, review_id)
    assert resp["statusCode"] == 200, resp["body"]
    after = repo.get_review(review_id)
    from datetime import UTC, datetime, timedelta

    from shared_utilities.time_utils import from_iso

    assert from_iso(after.due_at) > datetime.now(UTC)
    # The timeout is the new deadline plus the overdue grace (review-queues).
    assert from_iso(after.timeout_at) - from_iso(after.due_at) == timedelta(
        hours=after.overdue_grace_hours
    )
    assert (after.timeout_schedule_ref, after.sla_schedule_ref) == sched.replace_both.return_value
    assert after.sla_breached_at is None and after.is_overdue is False


# --- RV-009 / RV-019: reassignment authorization -------------------------------


def _reassign(handler, ctx, *, user, perms="reviews:assign", teams=None, body):
    claims = {"sub": user, "custom:permissions": perms}
    if teams:
        claims["custom:teams"] = teams
    return handler(
        api_tests._event(
            "POST",
            "/reviews/rev_1/reassign",
            body=body,
            claims=claims,
            path_params={"review_id": "rev_1"},
        ),
        ctx,
    )


@pytest.mark.parametrize(
    ("user", "perms", "teams", "body", "expected"),
    [
        # An unrelated holder of reviews:assign cannot move the review.
        ("outsider", "reviews:assign", None, {"assignees": ["someone"]}, 403),
        # ... and cannot take it for themselves.
        ("outsider", "reviews:assign", None, {"assignees": ["outsider"]}, 403),
        # A current assignee may hand it on.
        ("reviewer-1", "reviews:assign", None, {"assignees": ["reviewer-2"]}, 200),
        # A member of its queue may hand it to someone...
        ("member-1", "reviews:assign", "qc", {"assignees": ["reviewer-2"]}, 200),
        # ... but takes it for themselves by claiming, which the lease bounds.
        ("member-1", "reviews:assign", "qc", {"assignees": ["member-1"]}, 403),
        # The creator may take it for themselves.
        ("creator", "reviews:assign", None, {"assignees": ["creator"]}, 200),
        # An admin may do anything.
        ("an-admin", "reviews:assign,reviews:admin", None, {"assignees": ["an-admin"]}, 200),
        # A read that is out of date is refused rather than overwriting.
        ("creator", "reviews:assign", None, {"assignees": ["x"], "expectedVersion": 0}, 409),
    ],
)
def test_reassignment_requires_a_stake_in_the_review(
    api,
    reviews_table,
    user,
    perms,
    teams,
    body,
    expected,  # noqa: F811
):
    from tests.reviews.test_api_reviews import _staff

    handler, ctx, _ = api
    _seed_review(reviews_table)
    _staff(reviews_table, "general", teams=["qc"])
    resp = _reassign(handler, ctx, user=user, perms=perms, teams=teams, body=body)
    assert resp["statusCode"] == expected, resp["body"]


def test_a_member_of_a_team_staffed_queue_may_claim_its_review(api, reviews_table):  # noqa: F811
    from tests.reviews.test_api_reviews import _staff

    handler, ctx, _ = api
    _queued_review(reviews_table)
    _staff(reviews_table, "general", teams=["team-1"])
    resp = handler(
        api_tests._event(
            "POST",
            "/reviews/rev_1/claim",
            claims={
                "sub": "member-1",
                "custom:teams": "team-1",
                "custom:permissions": "reviews:decide",
            },
            path_params={"review_id": "rev_1"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 200, resp["body"]


# --- RV-060: checklist ticks keep their attribution -----------------------------------


def _tick(handler, ctx, review_id, user, items):
    from tests.reviews.test_api_reviews import _event, _perms

    return handler(
        _event(
            "PUT",
            f"/reviews/{review_id}/checklist",
            body={"checklist": items},
            claims={"sub": user, **_perms("reviews:decide")},
            path_params={"review_id": review_id},
        ),
        ctx,
    )


def test_a_checklist_save_keeps_unchanged_ticks(api, reviews_table):
    from tests.reviews.test_api_reviews import _create_assigned_review

    handler, ctx, _ = api
    review_id = _create_assigned_review(handler, ctx, reviews_table)
    assert (
        _tick(handler, ctx, review_id, "reviewer-1", [{"itemId": "c1", "checked": True}])[
            "statusCode"
        ]
        == 200
    )
    # A second save sends the full list, as the UI does: c1 unchanged, c2 newly ticked.
    resp = _tick(
        handler,
        ctx,
        review_id,
        "reviewer-1",
        [{"itemId": "c1", "checked": True}, {"itemId": "c2", "checked": True}],
    )
    by_item = {e["itemId"]: e for e in json.loads(resp["body"])["data"]["checklist"]}
    first = by_item["c1"]["checkedAt"]
    assert by_item["c2"]["checkedBy"] == "reviewer-1"

    # Unchanged item: same attribution and time after another save.
    resp = _tick(handler, ctx, review_id, "reviewer-1", [{"itemId": "c1", "checked": True}])
    by_item = {e["itemId"]: e for e in json.loads(resp["body"])["data"]["checklist"]}
    assert by_item["c1"]["checkedAt"] == first
    assert by_item["c2"]["checked"] is True  # not mentioned, kept


def test_an_unknown_checklist_item_is_refused(api, reviews_table):
    from tests.reviews.test_api_reviews import _create_assigned_review

    handler, ctx, _ = api
    review_id = _create_assigned_review(handler, ctx, reviews_table)
    resp = _tick(handler, ctx, review_id, "reviewer-1", [{"itemId": "zzz", "checked": True}])
    assert resp["statusCode"] == 422, resp["body"]


# --- RV-010: workflow and agent provenance is service-only ----------------------------


@pytest.mark.parametrize(
    "field",
    [
        {"workflowExecutionId": "exec-1"},
        {"stepToken": "tok"},
        {"pipelineId": "p1"},
        {"agentId": "a1"},
        {"agentExecutionId": "ae1"},
    ],
)
def test_a_user_cannot_set_workflow_or_agent_provenance(api, reviews_table, field):  # noqa: F811
    handler, ctx, _ = api
    api_tests._seed_type(reviews_table)
    body = {**api_tests._create_body(), **field}
    resp = handler(
        api_tests._event("POST", "/reviews", body=body, claims=api_tests._perms("reviews:create")),
        ctx,
    )
    assert resp["statusCode"] == 403, resp["body"]


# --- RV-015 / RV-002: a schedule-first loser restores the winner's schedules ----------


class _FakeSchedulerClient:
    def __init__(self):
        self.updates = []

    def update_schedule(self, **params):
        self.updates.append(params)


def test_restore_reputs_the_stored_refs_and_refires_passed_instants(monkeypatch):
    import json as _json
    from datetime import UTC, datetime

    from domain.models import Review, ReviewAsset
    from infra import scheduler

    client = _FakeSchedulerClient()
    monkeypatch.setattr(scheduler, "_client", lambda: client)
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    review = Review(
        review_id="r1",
        tenant_id="t1",
        title="t",
        type_id="general",
        queue_id="general",
        assets=[ReviewAsset(asset_id="a1")],
        timeout_at="2026-12-01T00:00:00Z",
        timeout_schedule_ref="winner-timeout",
        due_at="2026-01-01T00:00:00Z",  # passed while overwritten: re-fired shortly
        sla_schedule_ref="winner-sla",
    )
    scheduler.ReviewScheduler(role_arn="role", target_arn="target").restore(
        review, now=datetime(2026, 11, 11, tzinfo=UTC)
    )
    by_name = {u["Name"]: u for u in client.updates}
    timeout = by_name["ml-dev-reviews-timeout-r1"]
    assert timeout["ScheduleExpression"] == "at(2026-12-01T00:00:00)"
    assert _json.loads(timeout["Target"]["Input"])["schedule_ref"] == "winner-timeout"
    # CodeRabbit run 1, finding 6: an elapsed stored instant may have been overwritten
    # before it fired; it is re-put a minute out with its stored ref.
    sla = by_name["ml-dev-reviews-sla-r1"]
    assert sla["ScheduleExpression"] == "at(2026-11-11T00:01:00)"
    assert _json.loads(sla["Target"]["Input"])["schedule_ref"] == "winner-sla"


def test_a_resubmit_that_loses_the_race_restores_the_schedules(api, reviews_table, monkeypatch):  # noqa: F811
    handler, ctx, sched = api
    api_tests._seed_type(reviews_table)
    repo, review_id = _changes_requested(handler, ctx, reviews_table)
    from infra.repositories import ReviewRepository

    real = ReviewRepository.resubmit_review

    def lose(self, review, **kwargs):
        # Another resubmit wins first with its own refs; this one's write then fails.
        real(
            self,
            review,
            **{
                **kwargs,
                "extra_attrs": {
                    **kwargs["extra_attrs"],
                    "timeout_schedule_ref": "winner-t",
                    "sla_schedule_ref": "winner-s",
                },
            },
        )
        raise self.table.meta.client.exceptions.ConditionalCheckFailedException(
            {"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem"
        )

    monkeypatch.setattr(ReviewRepository, "resubmit_review", lose)
    resp = _resubmit(handler, ctx, review_id)
    assert resp["statusCode"] == 409
    sched.restore.assert_called_once()
    restored = sched.restore.call_args.args[0]
    assert restored.timeout_schedule_ref == "winner-t"
    assert restored.sla_schedule_ref == "winner-s"


# --- RV-009: edit and skip need a stake in the review ---------------------------------


def _put(handler, ctx, review_id, *, user):
    return handler(
        api_tests._event(
            "PUT",
            f"/reviews/{review_id}",
            body={"title": "rewritten"},
            claims={"sub": user, **api_tests._perms("reviews:update")},
            path_params={"review_id": review_id},
        ),
        ctx,
    )


def _skip(handler, ctx, review_id, *, user, teams=None):
    claims = {"sub": user, **api_tests._perms("reviews:decide")}
    if teams:
        claims["custom:teams"] = teams
    return handler(
        api_tests._event(
            "POST",
            f"/reviews/{review_id}/skip",
            body={"reason": "not my area"},
            claims=claims,
            path_params={"review_id": review_id},
        ),
        ctx,
    )


def test_only_the_requester_may_edit_a_review(api, reviews_table):  # noqa: F811
    handler, ctx, _ = api
    review_id = api_tests._create_assigned_review(handler, ctx, reviews_table)
    assert _put(handler, ctx, review_id, user="someone-else")["statusCode"] == 403
    assert _put(handler, ctx, review_id, user="creator")["statusCode"] == 200


def test_only_an_assignee_may_skip(api, reviews_table):  # noqa: F811
    handler, ctx, _ = api
    review_id = api_tests._create_assigned_review(handler, ctx, reviews_table)
    assert _skip(handler, ctx, review_id, user="stranger")["statusCode"] == 403
    assert _skip(handler, ctx, review_id, user="reviewer-1")["statusCode"] == 204


def test_only_the_claimant_can_skip_a_queued_review(api, reviews_table):  # noqa: F811
    """Skip used to act for a whole team; now it gives up only the caller's own hold."""
    from tests.reviews.test_api_reviews import _staff

    handler, ctx, _ = api
    repo = _queued_review(reviews_table)
    _staff(reviews_table, "general", teams=["qc"])
    assert _skip(handler, ctx, "rev_1", user="member", teams="qc")["statusCode"] == 403
    assert repo.claim(
        repo.get_review("rev_1"), "member", lease_minutes=30, now_iso="2999-01-01T00:00:00.000000Z"
    )
    assert _skip(handler, ctx, "rev_1", user="outsider", teams="other")["statusCode"] == 403
    assert _skip(handler, ctx, "rev_1", user="member", teams="qc")["statusCode"] == 204
    assert repo.get_review("rev_1").is_unassigned


# --- Cancelling a workflow review whose token is spent --------------------------------


def test_a_spent_token_is_not_called_again(monkeypatch):
    """A changes_requested workflow review can be cancelled (S1); its token was spent by
    the request_changes callback, so cancel must not call Step Functions again."""
    from types import SimpleNamespace

    from infra import sfn_callback

    calls = []
    monkeypatch.setattr(
        sfn_callback,
        "_client",
        lambda: SimpleNamespace(send_task_failure=lambda **k: calls.append(k)),
    )
    spent = SimpleNamespace(
        review_id="r1", step_token="tok", callback_delivered_at="2026-11-01T00:00:00Z"
    )
    live = SimpleNamespace(review_id="r2", step_token="tok", callback_delivered_at=None)
    assert sfn_callback.send_failure(spent, error="ReviewCancelled", cause="x") is False
    assert sfn_callback.send_failure(live, error="ReviewCancelled", cause="x") is True
    assert len(calls) == 1


# --- A new deadline clears the old breach; an empty new cycle is flagged ---------------


def test_a_new_deadline_clears_the_previous_sla_breach(api, reviews_table):  # noqa: F811
    handler, ctx, _ = api
    review_id = api_tests._create_assigned_review(handler, ctx, reviews_table)
    repo = api_tests._seed_type(reviews_table)
    review = repo.get_review(review_id)
    assert repo.mark_sla_breached(review, breached_at="2026-11-01T00:00:00Z", needs_staffing=False)
    resp = handler(
        api_tests._event(
            "PUT",
            f"/reviews/{review_id}",
            body={"dueAt": api_tests.FUTURE_DUE_AT},
            claims=api_tests._perms("reviews:update"),
            path_params={"review_id": review_id},
        ),
        ctx,
    )
    assert resp["statusCode"] == 200, resp["body"]
    after = repo.get_review(review_id)
    assert after.sla_breached_at is None and after.is_overdue is False
    # The new deadline can be breached (and announced) again.
    assert repo.mark_sla_breached(after, breached_at="2027-01-01T00:00:00Z", needs_staffing=False)


def test_a_resubmit_with_no_reviewer_left_stays_reachable_in_its_queue(api, reviews_table):  # noqa: F811
    """Was: flagged needs_reassignment. Now the queue row always reopens, so the new cycle
    can be found and reassigned from its queue."""
    handler, ctx, _ = api
    api_tests._seed_type(reviews_table)
    repo, review_id = _changes_requested(handler, ctx, reviews_table)
    # The only reviewer had skipped; skipped rows are not reopened by a resubmit.
    repo.close_row(review_id, "reviewer-1", AssignmentType.USER, RowState.SKIPPED, closed_at="x")
    resp = _resubmit(handler, ctx, review_id)
    assert resp["statusCode"] == 200, resp["body"]
    assert [r.review_id for r in repo.list_queue_reviews("general")[0]] == [review_id]


def test_a_failed_schedule_replacement_restores_the_stored_schedules(api, reviews_table):  # noqa: F811
    """CodeRabbit run 1, finding 5: a partial replace raised before restoration ran."""
    handler, ctx, sched = api
    review_id = api_tests._create_assigned_review(handler, ctx, reviews_table)
    sched.replace_both.side_effect = RuntimeError("SLA replace throttled")
    with pytest.raises(RuntimeError):
        handler(
            api_tests._event(
                "PUT",
                f"/reviews/{review_id}",
                body={"dueAt": api_tests.FUTURE_DUE_AT},
                claims=api_tests._perms("reviews:update"),
                path_params={"review_id": review_id},
            ),
            ctx,
        )
    sched.restore.assert_called_once()
    assert sched.restore.call_args.args[0].review_id == review_id
