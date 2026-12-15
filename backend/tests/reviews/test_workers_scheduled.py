"""reviews-scheduled worker tests.

Covers the untrusted-payload fencing and both fire kinds:
- stale/mismatched ref → no-op; wrong-kind ref → no-op; not-yet-elapsed → no-op;
- timeout actions produce correct statuses + SFN callbacks incl. E2 partial
  ``subjectDecisions[]``;
- SLA breach publishes ``ReviewSlaBreached`` once (idempotent);
- zero eligible actors → ``needs_reassignment`` + event flag.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from domain.models import (
    Priority,
    Review,
    ReviewAsset,
    ReviewStatus,
    TimeoutAction,
)

from tests.reviews._subjects import key, subject
from tests.reviews.conftest import TABLE_NAME

_PAST = "2000-01-01T00:00:00Z"
_FUTURE = "2999-01-01T00:00:00Z"


def _seed_review(reviews_table, **kw) -> Review:
    from infra.repositories import ReviewRepository

    base = {
        "review_id": "r1",
        "tenant_id": "t1",
        "title": "x",
        "type_id": "general",
        "queue_id": "general",
        "priority": Priority.NORMAL,
        "assignees": ["u1"],
        "due_at": _PAST,
        "timeout_at": _PAST,
        "timeout_action": TimeoutAction.FAIL,
        "version": 1,
        "created_by": "creator",
        "created_at": "2026-07-21T00:00:00Z",
        "assets": [ReviewAsset(asset_id="a1")],
        "timeout_schedule_ref": "tref",
        "sla_schedule_ref": "sref",
    }
    base.update(kw)
    review = Review(**base)
    repo = ReviewRepository(TABLE_NAME, review.tenant_id, dynamodb_resource=reviews_table)
    repo.create_review(review)
    return review


def _get(reviews_table, review_id, tenant_id="t1") -> Review:
    from infra.repositories import ReviewRepository

    repo = ReviewRepository(TABLE_NAME, tenant_id, dynamodb_resource=reviews_table)
    return repo.get_review(review_id)


def _raw(reviews_table, review_id, tenant_id="t1") -> dict:
    """Raw METADATA item — worker audit attrs (timed_out, is_overdue,
    needs_reassignment, sla_breached_at) are stored on the item but the Review
    model ignores them, so assert them here."""
    from infra import keys

    table = reviews_table.Table(TABLE_NAME)
    resp = table.get_item(Key={"PK": keys.review_pk(tenant_id, review_id), "SK": "METADATA"})
    return resp["Item"]


@pytest.fixture
def wired(monkeypatch, reviews_table):
    monkeypatch.setenv("REVIEWS_TABLE_NAME", TABLE_NAME)
    from infra import sfn_callback
    from infra.repositories import ReviewRepository
    from workers.reviews_scheduled import handler as sc

    published: list = []
    monkeypatch.setattr(sc, "publish_event", lambda e: published.append(e))

    def _repo_for(tenant_id):
        return ReviewRepository(TABLE_NAME, tenant_id, dynamodb_resource=reviews_table)

    monkeypatch.setattr(sc, "_repo_for", _repo_for)

    scheduler = MagicMock()
    monkeypatch.setattr("infra.scheduler.ReviewScheduler", lambda *a, **k: scheduler)

    successes: list = []
    failures: list = []
    monkeypatch.setattr(
        sfn_callback,
        "send_success",
        lambda review, payload, **kw: successes.append((review.review_id, payload)) or True,
    )
    monkeypatch.setattr(
        sfn_callback,
        "send_failure",
        lambda review, **kw: failures.append((review.review_id, kw)) or True,
    )

    sc._published = published  # type: ignore[attr-defined]
    sc._scheduler = scheduler  # type: ignore[attr-defined]
    sc._successes = successes  # type: ignore[attr-defined]
    sc._failures = failures  # type: ignore[attr-defined]
    return sc


def _payload(**kw) -> dict:
    base = {"kind": "timeout", "tenant_id": "t1", "review_id": "r1", "schedule_ref": "tref"}
    base.update(kw)
    return base


# ---------------------------------------------------------------------------
# Fencing (untrusted payload)
# ---------------------------------------------------------------------------


def test_stale_ref_is_noop(wired, reviews_table, lambda_ctx):
    _seed_review(reviews_table)
    wired.handler(_payload(schedule_ref="STALE"), lambda_ctx)
    assert _get(reviews_table, "r1").status == ReviewStatus.PENDING
    assert wired._published == []


def test_wrong_kind_ref_is_noop(wired, reviews_table, lambda_ctx):
    # Payload claims kind=timeout but carries the SLA ref → mismatch, no-op.
    _seed_review(reviews_table)
    wired.handler(_payload(kind="timeout", schedule_ref="sref"), lambda_ctx)
    assert _get(reviews_table, "r1").status == ReviewStatus.PENDING


def test_not_yet_elapsed_is_noop(wired, reviews_table, lambda_ctx):
    _seed_review(reviews_table, timeout_at=_FUTURE)
    wired.handler(_payload(), lambda_ctx)
    assert _get(reviews_table, "r1").status == ReviewStatus.PENDING


def test_unknown_review_is_noop(wired, reviews_table, lambda_ctx):
    wired.handler(_payload(review_id="ghost"), lambda_ctx)
    assert wired._published == []


def test_already_finalized_is_noop(wired, reviews_table, lambda_ctx):
    _seed_review(reviews_table, status=ReviewStatus.APPROVED)
    wired.handler(_payload(), lambda_ctx)
    assert wired._successes == []
    assert wired._failures == []


def test_malformed_payload_is_noop(wired, reviews_table, lambda_ctx):
    wired.handler({"kind": "bogus"}, lambda_ctx)
    assert wired._published == []


# ---------------------------------------------------------------------------
# Timeout actions
# ---------------------------------------------------------------------------


def test_timeout_fail_sets_timed_out_and_sends_failure(wired, reviews_table, lambda_ctx):
    _seed_review(reviews_table, timeout_action=TimeoutAction.FAIL, step_token="tok")
    wired.handler(_payload(), lambda_ctx)

    got = _get(reviews_table, "r1")
    assert got.status == ReviewStatus.TIMED_OUT
    assert _raw(reviews_table, "r1")["timed_out"] is True
    assert "r1" in [f[0] for f in wired._failures]
    # tenant_id is required, not incidental: it is what lets the runtime-resource
    # registry row for each schedule be dropped alongside the schedule itself.
    wired._scheduler.delete_both.assert_called_with(review_id="r1", tenant_id="t1")
    # ReviewDecisionSubmitted published with the timeout verb.
    evt = next(
        e for e in wired._published if getattr(e, "detail_type", "") == "ReviewDecisionSubmitted"
    )
    assert evt.decision == "timed_out"
    assert evt.decided_by == "system"
    # RV-049: the requester travels, or the outcome notification is dropped.
    assert evt.requested_by == "creator"
    assert evt.status == "timed_out"


def test_timeout_auto_approve_sets_approved_and_sends_success(wired, reviews_table, lambda_ctx):
    _seed_review(reviews_table, timeout_action=TimeoutAction.AUTO_APPROVE, step_token="tok")
    wired.handler(_payload(), lambda_ctx)

    got = _get(reviews_table, "r1")
    assert got.status == ReviewStatus.APPROVED
    rid, payload = wired._successes[0]
    assert rid == "r1"
    assert payload["decision"] == "approve"
    assert payload["decidedBy"] == "system"
    assert payload["timeoutResult"] == "auto_approve"


def test_timeout_auto_reject_sets_rejected(wired, reviews_table, lambda_ctx):
    _seed_review(reviews_table, timeout_action=TimeoutAction.AUTO_REJECT, step_token="tok")
    wired.handler(_payload(), lambda_ctx)
    assert _get(reviews_table, "r1").status == ReviewStatus.REJECTED
    _, payload = wired._successes[0]
    assert payload["decision"] == "reject"


def test_timeout_preserves_partial_subject_decisions(wired, reviews_table, lambda_ctx):
    from domain.models import SubjectDecision
    from infra.repositories import ReviewRepository

    _seed_review(
        reviews_table,
        timeout_action=TimeoutAction.FAIL,
        step_token="tok",
        assets=[ReviewAsset(asset_id="a1", subjects=[subject("s1"), subject("s2")])],
    )
    ReviewRepository(TABLE_NAME, "t1", dynamodb_resource=reviews_table).apply_subject_decision(
        "r1",
        subject_key=key("s1"),
        decision=SubjectDecision.APPROVED,
        decided_by="u1",
        expected_version=1,
        now_iso="2026-07-21T01:00:00Z",
    )
    wired.handler(_payload(), lambda_ctx)

    # E2: partial subjectDecisions[] ride the failure callback; the subject rows are
    # preserved as-is (undecided s2 not fabricated).
    _, kw = wired._failures[0]
    decided = kw["subject_decisions"]
    assert [d["subjectKey"] for d in decided] == [key("s1")]
    assert decided[0]["decision"] == "approved"
    assert decided[0]["ref"]["kind"] == "asset_segment"
    got = _get(reviews_table, "r1")
    assert key("s2") not in got.subject_states


def test_timeout_version_bumped_conditional(wired, reviews_table, lambda_ctx):
    _seed_review(reviews_table, timeout_action=TimeoutAction.FAIL, version=5)
    wired.handler(_payload(), lambda_ctx)
    assert _get(reviews_table, "r1").version == 6


def test_timeout_retry_uses_action_of_the_fresh_row(wired, reviews_table, lambda_ctx, monkeypatch):
    """A lost version race re-reads the row; the retry must apply ITS timeout_action."""
    from infra import keys
    from infra.repositories import ReviewRepository

    _seed_review(reviews_table, timeout_action=TimeoutAction.FAIL, version=1)
    real = ReviewRepository.transition
    calls = {"n": 0}

    def racing(self, review, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            # Another writer changes the action and bumps the version first.
            reviews_table.Table(TABLE_NAME).update_item(
                Key={"PK": keys.review_pk("t1", "r1"), "SK": "METADATA"},
                UpdateExpression="SET timeout_action = :a, version = :v",
                ExpressionAttributeValues={":a": "auto_approve", ":v": 2},
            )
        return real(self, review, **kw)

    monkeypatch.setattr(ReviewRepository, "transition", racing)
    wired.handler(_payload(), lambda_ctx)
    assert calls["n"] == 2
    assert _get(reviews_table, "r1").status == ReviewStatus.APPROVED
    raw = _raw(reviews_table, "r1")
    assert raw["timeout_result"] == "auto_approve"
    assert wired._failures == []
    assert len(wired._successes) == 1


# ---------------------------------------------------------------------------
# SLA breach
# ---------------------------------------------------------------------------


def _sla_payload(**kw) -> dict:
    base = {"kind": "sla", "tenant_id": "t1", "review_id": "r1", "schedule_ref": "sref"}
    base.update(kw)
    return base


def test_sla_breach_publishes_once(wired, reviews_table, lambda_ctx):
    _seed_review(reviews_table, due_at=_PAST)
    wired.handler(_sla_payload(), lambda_ctx)
    wired.handler(_sla_payload(), lambda_ctx)  # replay — idempotent

    breaches = [e for e in wired._published if getattr(e, "detail_type", "") == "ReviewSlaBreached"]
    assert len(breaches) == 1
    assert _raw(reviews_table, "r1")["is_overdue"] is True
    # Status is untouched by an SLA breach (still pending/actionable).
    assert _get(reviews_table, "r1").status == ReviewStatus.PENDING


def _breach(wired):
    return next(e for e in wired._published if getattr(e, "detail_type", "") == "ReviewSlaBreached")


def test_an_assigned_overdue_review_does_not_need_staffing(wired, reviews_table, lambda_ctx):
    _seed_review(reviews_table, due_at=_PAST, assignees=["u1"])
    wired.handler(_sla_payload(), lambda_ctx)
    breach = _breach(wired)
    assert breach.needs_staffing is False and breach.queue_id == "general"
    assert _raw(reviews_table, "r1").get("needs_staffing") is False


def test_an_unassigned_review_in_a_queue_with_no_members_needs_staffing(
    wired, reviews_table, lambda_ctx
):
    """Nobody can pick it up: tell the requester."""
    _seed_review(reviews_table, due_at=_PAST, assignees=[])
    wired.handler(_sla_payload(), lambda_ctx)
    assert _breach(wired).needs_staffing is True
    assert _raw(reviews_table, "r1")["needs_staffing"] is True


def test_an_unassigned_review_in_a_staffed_queue_does_not_need_staffing(
    wired, reviews_table, lambda_ctx
):
    from domain.models import Queue, QueueMember, QueueMemberKind
    from infra.repositories import ReviewRepository

    _seed_review(reviews_table, due_at=_PAST, assignees=[])
    repo = ReviewRepository(TABLE_NAME, "t1", dynamodb_resource=reviews_table)
    repo.create_queue(Queue(queue_id="general", tenant_id="t1", name="General"))
    repo.replace_queue_members(
        repo.get_queue("t1", "general"),
        [
            QueueMember(
                queue_id="general", tenant_id="t1", member_id="qc", kind=QueueMemberKind.TEAM
            )
        ],
        expected_version=0,
        now_iso="2026-07-21T00:00:00Z",
    )
    wired.handler(_sla_payload(), lambda_ctx)
    assert _breach(wired).needs_staffing is False
