# ruff: noqa: F811 — `env` and `handler_fn` are fixtures imported from the decisions suite
"""Regression tests for the decision-batch review findings.

- RV-038: a mixed segmented review routed the workflow on the LAST subject's verb.
"""

from __future__ import annotations

import pytest

from tests.reviews._subjects import key
from tests.reviews.test_api_decisions import (  # noqa: F401
    _decision_event,
    _seed_review,
    env,
    handler_fn,
)


@pytest.mark.parametrize(("first", "last"), [("reject", "approve"), ("approve", "reject")])
def test_a_mixed_review_routes_partially_approved_whatever_the_click_order(
    handler_fn, reviews_table, first, last
):
    handler, ctx, calls = handler_fn
    _seed_review(reviews_table, segments=["s1", "s2"], workflow=True)
    handler(_decision_event({"decision": first, "subjectKey": key("s1")}, idem="a"), ctx)
    handler(_decision_event({"decision": last, "subjectKey": key("s2")}, idem="b"), ctx)
    _, payload = calls["success"][-1]
    assert payload["status"] == "partially_approved"
    assert payload["decision"] == "partially_approved"


# --- Separation of duties --------------------------------------------------------


def _assign_creator(reviews_table):
    """Make the review's creator also an assignee, so only the separation-of-duties rule can refuse
    them."""
    from domain.models import AssignmentType

    from tests.reviews.test_api_decisions import _repo

    repo = _seed_review(reviews_table)
    review = repo.get_review("rev_1")
    repo.open_row_for(review, "creator", AssignmentType.USER, "creator")
    assert repo.update_review_metadata(
        "rev_1",
        expected_version=review.version,
        attrs={"assignees": ["reviewer-1", "creator"]},
        now_iso="t",
    )
    return _repo(reviews_table)


def test_the_creator_cannot_decide_their_own_review(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    repo = _assign_creator(reviews_table)
    resp = handler(_decision_event({"decision": "approve"}, claims={"sub": "creator"}), ctx)
    assert resp["statusCode"] == 422
    assert "SELF_REVIEW_FORBIDDEN" in resp["body"]
    assert repo.get_review("rev_1").status.value == "pending"


def test_an_admin_creator_may_decide(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _assign_creator(reviews_table)
    resp = handler(
        _decision_event(
            {"decision": "approve"},
            claims={"sub": "creator", "custom:permissions": "reviews:decide,reviews:admin"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 201, resp["body"]


# --- RV-039: the last subject and the aggregate status commit together ---------------


def _fail_once_on_finalize(monkeypatch):
    """Make the next transaction that finalizes a review fail, as a crash would."""
    from infra.repositories import ReviewRepository

    real = ReviewRepository.finalize_decision
    state = {"armed": True}

    def flaky(self, *args, **kwargs):
        if state["armed"]:
            state["armed"] = False
            raise RuntimeError("lambda timed out mid-finalization")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(ReviewRepository, "finalize_decision", flaky)


def test_a_failed_finalize_leaves_the_last_subject_decidable(
    handler_fn, reviews_table, monkeypatch
):
    from infra.repositories import ReviewRepository

    from tests.reviews.conftest import TABLE_NAME

    handler, ctx, calls = handler_fn
    _seed_review(reviews_table, segments=["s1", "s2"], workflow=True)
    first = handler(
        _decision_event({"decision": "approve", "subjectKey": key("s1")}, idem="a"), ctx
    )
    assert first["statusCode"] == 201, first["body"]

    _fail_once_on_finalize(monkeypatch)
    with pytest.raises(RuntimeError):
        handler(_decision_event({"decision": "approve", "subjectKey": key("s2")}, idem="b"), ctx)
    repo = ReviewRepository(TABLE_NAME, "tenant-A", dynamodb_resource=reviews_table)
    review = repo.get_review("rev_1")
    # Nothing of the last subject committed: it is still undecided and the review open.
    assert key("s2") not in review.subject_states
    assert review.status.value in ("pending", "in_progress")

    retried = handler(
        _decision_event({"decision": "approve", "subjectKey": key("s2")}, idem="b"), ctx
    )
    assert retried["statusCode"] == 201, retried["body"]
    review = repo.get_review("rev_1")
    assert review.status.value == "approved"
    assert set(review.subject_states) == {key("s1"), key("s2")}
    assert calls["success"][-1][1]["status"] == "approved"


def test_a_non_final_subject_replay_returns_the_stored_response(handler_fn, reviews_table):
    import json

    handler, ctx, _ = handler_fn
    _seed_review(reviews_table, segments=["s1", "s2"])
    event = {"decision": "approve", "subjectKey": key("s1")}
    first = handler(_decision_event(event, idem="a"), ctx)
    replay = handler(_decision_event(event, idem="a"), ctx)
    assert first["statusCode"] == 201
    assert replay["statusCode"] in (200, 201), replay["body"]
    assert json.loads(replay["body"])["data"] == json.loads(first["body"])["data"]


# --- RV-024: decision housekeeping ---------------------------------------------------


def test_two_decision_records_at_the_same_instant_are_both_kept():
    from infra import keys

    assert keys.decision_sk("u1", "2026-11-11T00:00:00Z") != keys.decision_sk(
        "u1", "2026-11-11T00:00:00Z"
    )


def test_a_final_decision_deletes_both_schedules(handler_fn, reviews_table, monkeypatch):
    import deps

    handler, ctx, _ = handler_fn
    deleted = []

    class _Sched:
        def delete_both(self, **kw):
            deleted.append(kw)

    monkeypatch.setattr(deps, "get_scheduler", lambda: _Sched())
    _seed_review(reviews_table)
    resp = handler(_decision_event({"decision": "approve"}, idem="x"), ctx)
    assert resp["statusCode"] == 201, resp["body"]
    assert deleted == [{"review_id": "rev_1", "tenant_id": "tenant-A"}]


def test_the_decision_history_reads_every_page(reviews_table):
    from domain.models import Decision, DecisionVerb, Principal
    from infra import keys
    from infra.repositories import _to_dynamo

    repo = _seed_review(reviews_table)
    pk = keys.review_pk("tenant-A", "rev_1")
    filler = "x" * 15_000  # ~70 records > the 1 MB query page
    for i in range(80):
        decision = Decision(
            review_id="rev_1",
            tenant_id="tenant-A",
            decided_by="u1",
            decided_by_principal=Principal(id="u1"),
            verb=DecisionVerb.APPROVE,
            notes=filler,
            decided_at=f"2026-11-11T00:00:{i:02d}Z"
            if i < 60
            else f"2026-11-11T00:01:{i - 60:02d}Z",
        )
        repo.table.put_item(
            Item=_to_dynamo(
                {
                    "PK": pk,
                    "SK": keys.decision_sk("u1", decision.decided_at),
                    "entity_type": "DECISION",
                    **decision.model_dump(mode="json", exclude_none=True),
                }
            )
        )
    assert len(repo.list_decisions("rev_1")) == 80


# --- RV-060 at decision time: the checklist snapshot is an audit record --------------


def test_a_decision_with_an_unknown_checklist_item_is_refused(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table, requires_checklist=True)
    body = {
        "decision": "approve",
        "checklist": [{"itemId": "c1", "checked": True}, {"itemId": "zzz", "checked": True}],
    }
    resp = handler(_decision_event(body, idem="x"), ctx)
    assert resp["statusCode"] == 422, resp["body"]


def test_the_decision_snapshot_keeps_who_ticked_each_item(handler_fn, reviews_table):
    from domain.models import ChecklistItemState

    handler, ctx, _ = handler_fn
    repo = _seed_review(reviews_table, requires_checklist=True)
    repo.update_review_metadata(
        "rev_1",
        expected_version=repo.get_review("rev_1").version,
        attrs={
            "checklist": [
                ChecklistItemState(
                    item_id="c1",
                    checked=True,
                    checked_by="reviewer-2",
                    checked_at="2026-11-01T00:00:00Z",
                ).model_dump(mode="json")
            ]
        },
        now_iso="2026-11-01T00:00:00Z",
    )
    body = {"decision": "approve", "checklist": [{"itemId": "c1", "checked": True}]}
    resp = handler(_decision_event(body, idem="y"), ctx)
    assert resp["statusCode"] == 201, resp["body"]
    snapshot = repo.latest_decision("rev_1").checklist_snapshot
    assert [(c.item_id, c.checked_by) for c in snapshot] == [("c1", "reviewer-2")]


# --- A non-final subject decision still needs the decider's open row ------------------


def test_a_reviewer_skipped_mid_request_cannot_decide_a_subject(
    handler_fn, reviews_table, monkeypatch
):
    from domain.models import AssignmentType, RowState
    from infra.repositories import ReviewRepository

    handler, ctx, _ = handler_fn
    repo = _seed_review(reviews_table, segments=["s1", "s2"])
    real = ReviewRepository.apply_subject_decision

    def skipped_meanwhile(self, review_id, **kwargs):
        # The reviewer's row closes between the route's assignment check and the write.
        self.close_row(
            review_id, "reviewer-1", AssignmentType.USER, RowState.SKIPPED, closed_at="x"
        )
        return real(self, review_id, **kwargs)

    monkeypatch.setattr(ReviewRepository, "apply_subject_decision", skipped_meanwhile)
    resp = handler(_decision_event({"decision": "approve", "subjectKey": key("s1")}, idem="a"), ctx)
    assert resp["statusCode"] == 403, resp["body"]
    assert key("s1") not in repo.get_review("rev_1").subject_states


# --- A retry only re-applies what was validated -------------------------------------


def _race_once(monkeypatch, attrs):
    """Commit ``attrs`` (bumping the version) just before the first subject write."""
    from infra.repositories import ReviewRepository

    real = ReviewRepository.apply_subject_decision
    state = {"armed": True}

    def racing(self, review_id, **kwargs):
        if state["armed"]:
            state["armed"] = False
            current = self.get_review(review_id)
            self.update_review_metadata(
                review_id,
                expected_version=current.version,
                attrs=attrs,
                now_iso="2026-11-11T00:00:00Z",
            )
        return real(self, review_id, **kwargs)

    monkeypatch.setattr(ReviewRepository, "apply_subject_decision", racing)


def test_a_subject_retry_stops_when_the_cycle_moved(handler_fn, reviews_table, monkeypatch):
    handler, ctx, _ = handler_fn
    repo = _seed_review(reviews_table, segments=["s1", "s2"])
    _race_once(monkeypatch, {"revision_cycle": 1})
    resp = handler(_decision_event({"decision": "approve", "subjectKey": key("s1")}, idem="a"), ctx)
    assert resp["statusCode"] == 409, resp["body"]
    assert key("s1") not in repo.get_review("rev_1").subject_states


def test_a_subject_retry_stops_when_the_checklist_changed(handler_fn, reviews_table, monkeypatch):
    handler, ctx, _ = handler_fn
    repo = _seed_review(reviews_table, segments=["s1", "s2"], requires_checklist=True)
    current = repo.get_review("rev_1")
    repo.update_review_metadata(
        "rev_1",
        expected_version=current.version,
        attrs={"checklist": [{"item_id": "c1", "checked": True, "checked_by": "reviewer-1"}]},
        now_iso="2026-11-11T00:00:00Z",
    )
    # A concurrent save un-ticks the required item while the approval is in flight.
    _race_once(monkeypatch, {"checklist": [{"item_id": "c1", "checked": False}]})
    resp = handler(_decision_event({"decision": "approve", "subjectKey": key("s1")}, idem="b"), ctx)
    assert resp["statusCode"] == 409, resp["body"]
    assert "STALE_WRITE" in resp["body"]
    assert key("s1") not in repo.get_review("rev_1").subject_states


def test_a_reused_idempotency_key_cannot_overwrite_the_first_decision(
    handler_fn, reviews_table, monkeypatch
):
    """Two requests with one key both saw it unused."""
    import json

    from infra.repositories import ReviewRepository

    handler, ctx, _ = handler_fn
    repo = _seed_review(reviews_table, segments=["s1", "s2", "s3"])
    first = handler(
        _decision_event({"decision": "approve", "subjectKey": key("s1")}, idem="k"), ctx
    )
    assert first["statusCode"] == 201, first["body"]

    # The second request's lookup ran before the first committed: it saw no record.
    real = ReviewRepository.get_idempotency
    misses = {"left": 1}

    def stale_once(self, review_id, idem_key):
        if misses["left"]:
            misses["left"] -= 1
            return None
        return real(self, review_id, idem_key)

    monkeypatch.setattr(ReviewRepository, "get_idempotency", stale_once)
    second = handler(
        _decision_event({"decision": "reject", "subjectKey": key("s2")}, idem="k"), ctx
    )
    assert second["statusCode"] == 409, second["body"]
    assert "IDEMPOTENCY_CONFLICT" in second["body"]
    assert real(repo, "rev_1", "k").response == json.loads(first["body"])["data"]
    assert key("s2") not in repo.get_review("rev_1").subject_states


def test_request_changes_leaves_the_schedules_for_resubmit(handler_fn, reviews_table, monkeypatch):
    """A late delete would remove the next cycle's schedules."""
    import deps

    handler, ctx, _ = handler_fn
    deleted = []

    class _Sched:
        def delete_both(self, **kw):
            deleted.append(kw)

    monkeypatch.setattr(deps, "get_scheduler", lambda: _Sched())
    _seed_review(reviews_table)
    resp = handler(
        _decision_event({"decision": "request_changes", "notes": "fix the audio"}, idem="rc"), ctx
    )
    assert resp["statusCode"] == 201, resp["body"]
    assert deleted == []


# --- Idempotency-key races and deferral deadlines ---


def test_a_concurrent_identical_request_replays_with_recovery(
    handler_fn, reviews_table, monkeypatch
):
    """The loser of a key race replays the winner's response
    (read consistently) and runs the same recovery as an ordinary cache hit."""
    import json

    import routes.decisions as decisions
    from infra.repositories import ReviewRepository

    handler, ctx, _ = handler_fn
    _seed_review(reviews_table, segments=["s1", "s2", "s3"])
    event = {"decision": "approve", "subjectKey": key("s1")}
    first = handler(_decision_event(event, idem="k"), ctx)
    assert first["statusCode"] == 201, first["body"]

    real = ReviewRepository.get_idempotency
    calls = {"lookups": [], "recovered": 0}

    def stale_once(self, review_id, idem_key):
        calls["lookups"].append(review_id)
        return None if len(calls["lookups"]) == 1 else real(self, review_id, idem_key)

    real_recover = decisions._recover_change_request_if_needed

    def recover(repo, ctx_, cached):
        calls["recovered"] += 1
        return real_recover(repo, ctx_, cached)

    monkeypatch.setattr(ReviewRepository, "get_idempotency", stale_once)
    monkeypatch.setattr(decisions, "_recover_change_request_if_needed", recover)
    second = handler(_decision_event(event, idem="k"), ctx)
    assert second["statusCode"] == 200, second["body"]
    assert json.loads(second["body"])["data"] == json.loads(first["body"])["data"]
    assert calls["recovered"] == 1


def test_authorization_and_replay_reads_are_consistent(reviews_table, monkeypatch):
    repo = _seed_review(reviews_table)
    seen = []
    real_query, real_get = repo.table.query, repo.table.get_item
    monkeypatch.setattr(repo.table, "query", lambda **k: seen.append(("q", k)) or real_query(**k))
    monkeypatch.setattr(repo.table, "get_item", lambda **k: seen.append(("g", k)) or real_get(**k))
    repo.list_assignment_rows("rev_1")
    repo.get_idempotency("rev_1", "k")
    assert all(k.get("ConsistentRead") is True for _, k in seen)


def test_a_stale_sla_worker_cannot_flag_a_moved_deadline(reviews_table):
    """The worker read the old deadline; a deferral moved it."""
    repo = _seed_review(reviews_table)
    stale = repo.get_review("rev_1")
    repo.update_review_metadata(
        "rev_1",
        expected_version=stale.version,
        attrs={"due_at": "2099-01-01T00:00:00Z"},
        now_iso="2026-11-11T00:00:00Z",
    )
    assert (
        repo.mark_sla_breached(stale, breached_at="2026-11-11T00:00:00Z", needs_staffing=False)
        is False
    )
    assert repo.get_review("rev_1").sla_breached_at is None
