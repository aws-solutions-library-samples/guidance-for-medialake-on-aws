"""Repository tests — sparse-row lifecycle, decision transaction, idempotency,
actor-loop read (moto-backed)."""

from __future__ import annotations

import json

import pytest
from botocore.exceptions import ClientError
from domain.models import (
    AssignmentType,
    Decision,
    DecisionVerb,
    IdempotencyRecord,
    Priority,
    Review,
    ReviewAsset,
    ReviewStatus,
    RowState,
    SubjectDecision,
)

from tests.reviews._subjects import key, subject
from tests.reviews.conftest import TABLE_NAME


@pytest.fixture
def repo(reviews_table):
    from infra.repositories import ReviewRepository

    return ReviewRepository(TABLE_NAME, "t1", dynamodb_resource=reviews_table)


def _review(**kw) -> Review:
    base = {
        "review_id": "r1",
        "tenant_id": "t1",
        "title": "x",
        "type_id": "general",
        "queue_id": "general",
        "priority": Priority.NORMAL,
        "assignees": ["u1", "u2"],
        "due_at": "2026-08-01T00:00:00Z",
        "version": 1,
        "created_by": "creator",
        "created_at": "2026-07-21T00:00:00Z",
        "assets": [ReviewAsset(asset_id="a1")],
    }
    base.update(kw)
    return Review(**base)


# --- create + rows -----------------------------------------------------------


def test_create_review_writes_metadata_and_open_rows(repo):
    review = _review()
    repo.create_review(review)

    got = repo.get_review("r1")
    assert got is not None
    assert got.status == ReviewStatus.PENDING

    rows = repo.list_assignment_rows("r1")
    users = [r for r in rows if r.assignee_type == AssignmentType.USER]
    queues = [r for r in rows if r.assignee_type == AssignmentType.QUEUE]
    assert {r.assignee_id for r in users} == {"u1", "u2"}
    assert [r.assignee_id for r in queues] == ["general"], "every review has one queue row"
    assert all(r.is_open for r in rows)
    assert all(r.gsi2_pk.startswith("TENANT#t1#ASSIGNEE#USER#") for r in users)
    assert queues[0].gsi2_pk == "TENANT#t1#QUEUE#general"


def test_open_rows_appear_in_actor_candidates(repo):
    repo.create_review(_review())
    candidates, cursor = repo.list_actor_candidates("u1")
    assert [c.review_id for c in candidates] == ["r1"]


# --- sparse-row close / monotonic / anti-resurrection ------------------------


def test_close_row_drops_gsi2_and_is_monotonic(repo):
    repo.create_review(_review())
    assert repo.close_row(
        "r1", "u1", AssignmentType.USER, RowState.DONE, closed_at="2026-07-21T01:00:00Z"
    )
    # Second close is a no-op (monotonic, idempotent).
    assert not repo.close_row(
        "r1", "u1", AssignmentType.USER, RowState.DONE, closed_at="2026-07-21T02:00:00Z"
    )

    rows = {r.assignee_id: r for r in repo.list_assignment_rows("r1")}
    assert rows["u1"].row_state == RowState.DONE
    assert not rows["u1"].is_open
    assert rows["u1"].gsi2_pk is None

    # Closed row no longer surfaces in the actor loop.
    candidates, _ = repo.list_actor_candidates("u1")
    assert candidates == []


def test_rewrite_row_gsi2_no_op_on_closed_row(repo):
    """F2 anti-resurrection: a membership rewrite on a closed row is a no-op."""
    review = _review()
    repo.create_review(review)
    repo.close_row(
        "r1", "u1", AssignmentType.USER, RowState.SUPERSEDED, closed_at="2026-07-21T01:00:00Z"
    )

    rows = {r.assignee_id: r for r in repo.list_assignment_rows("r1")}
    closed = rows["u1"]
    # Attempt to rewrite the closed row's GSI2 keys (e.g. a racing priority edit).
    review.priority = Priority.URGENT
    assert repo.rewrite_row_gsi2(review, closed) is False

    # Row stays closed — never resurrected into the index.
    rows2 = {r.assignee_id: r for r in repo.list_assignment_rows("r1")}
    assert rows2["u1"].gsi2_pk is None


def test_reopen_rows_on_resubmit(repo):
    """Resubmit is the sole re-open path (SUP-2)."""
    review = _review()
    repo.create_review(review)
    for uid in ("u1", "u2"):
        repo.close_row(
            "r1", uid, AssignmentType.USER, RowState.SUPERSEDED, closed_at="2026-07-21T01:00:00Z"
        )

    # New revision cycle → reopen.
    review.revision_cycle = 1
    repo.reopen_rows(review)

    rows = repo.list_assignment_rows("r1")
    assert all(r.is_open for r in rows)
    assert all(r.revision_cycle == 1 for r in rows)

    # Idempotent — a second reopen for the same cycle is a no-op.
    repo.reopen_rows(review)
    rows2 = repo.list_assignment_rows("r1")
    assert all(r.is_open for r in rows2)


def test_close_open_rows_except_decider(repo):
    repo.create_review(_review())
    closed = repo.close_open_rows_except(
        _review(),
        except_assignee="u1",
        except_type=AssignmentType.USER,
        new_state=RowState.SUPERSEDED,
        closed_at="2026-07-21T01:00:00Z",
    )
    # The other assignee's row and the queue row: a decided review leaves its queue.
    assert closed == 2
    rows = {r.assignee_id: r for r in repo.list_assignment_rows("r1")}
    assert rows["u1"].is_open
    assert not rows["u2"].is_open
    assert not rows["general"].is_open


# --- four-item decision transaction ----------------------------------


def test_finalize_decision_transaction(repo):
    repo.create_review(_review())
    decision = Decision(
        review_id="r1",
        tenant_id="t1",
        decided_by="u1",
        verb=DecisionVerb.APPROVE,
        decided_at="2026-07-21T03:00:00Z",
    )
    idem = IdempotencyRecord(
        idempotency_key="k1",
        review_id="r1",
        tenant_id="t1",
        caller_principal="u1",
        request_hash="h1",
        ttl=9999999999,
    )
    repo.finalize_decision(
        _review(),
        decision,
        new_status=ReviewStatus.APPROVED,
        expected_version=1,
        idempotency=idem,
        decider_assignee_type=AssignmentType.USER,
        decider_assignee_id="u1",
        routed_decision="approve",
        now_iso="2026-07-21T03:00:00Z",
    )
    got = repo.get_review("r1")
    assert got.status == ReviewStatus.APPROVED
    assert got.version == 2
    # Decider's own row closed inside the transaction (4th item).
    rows = {r.assignee_id: r for r in repo.list_assignment_rows("r1")}
    assert rows["u1"].row_state == RowState.DONE
    assert not rows["u1"].is_open
    # Idempotency record persisted.
    assert repo.get_idempotency("r1", "k1") is not None


def test_finalize_decision_version_conflict_is_first_wins(repo):
    repo.create_review(_review())
    decision = Decision(
        review_id="r1",
        tenant_id="t1",
        decided_by="u1",
        verb=DecisionVerb.APPROVE,
        decided_at="2026-07-21T03:00:00Z",
    )
    idem = IdempotencyRecord(
        idempotency_key="k1",
        review_id="r1",
        tenant_id="t1",
        caller_principal="u1",
        request_hash="h1",
        ttl=9999999999,
    )
    # First decision wins.
    repo.finalize_decision(
        _review(),
        decision,
        new_status=ReviewStatus.APPROVED,
        expected_version=1,
        idempotency=idem,
        decider_assignee_type=AssignmentType.USER,
        decider_assignee_id="u1",
        routed_decision="approve",
        now_iso="2026-07-21T03:00:00Z",
    )
    # A late decision at the stale version fails the transaction (409 mapping).
    idem2 = IdempotencyRecord(
        idempotency_key="k2",
        review_id="r1",
        tenant_id="t1",
        caller_principal="u2",
        request_hash="h2",
        ttl=9999999999,
    )
    with pytest.raises(ClientError):  # TransactionCanceledException
        repo.finalize_decision(
            _review(),
            decision,
            new_status=ReviewStatus.REJECTED,
            expected_version=1,
            idempotency=idem2,
            decider_assignee_type=AssignmentType.USER,
            decider_assignee_id="u1",
            routed_decision="approve",
            now_iso="2026-07-21T04:00:00Z",
        )


# --- per-segment conditional write --------------------------------


def _segmented_review() -> Review:
    return _review(assets=[ReviewAsset(asset_id="a1", subjects=[subject("s1"), subject("s2")])])


def test_apply_subject_decision_first_wins(repo):
    """One SUBJECT# row per decision, written once, counts on the item."""
    repo.create_review(_segmented_review())
    repo.apply_subject_decision(
        "r1",
        subject_key=key("s1"),
        decision=SubjectDecision.APPROVED,
        decided_by="u1",
        expected_version=1,
        now_iso="2026-07-21T03:00:00Z",
    )
    got = repo.get_review("r1")
    assert got.subject_states[key("s1")].decision == SubjectDecision.APPROVED
    assert got.subject_states[key("s1")].decided_by == "u1"
    assert got.version == 2
    assert got.subject_counts.model_dump() == {
        "total": 2,
        "decided": 1,
        "approved": 1,
        "rejected": 0,
    }
    # The decision is its OWN row, not a map on the review item.
    item = repo.table.get_item(Key={"PK": "TENANT#t1#REVIEW#r1", "SK": f"SUBJECT#{key('s1')}"})[
        "Item"
    ]
    assert item["decision"] == "approved" and item["entity_type"] == "REVIEW_SUBJECT"
    meta = repo.table.get_item(Key={"PK": "TENANT#t1#REVIEW#r1", "SK": "METADATA"})["Item"]
    assert "subject_states" not in meta

    # A second decision on the already-decided subject fails (409 mapping).
    with pytest.raises(repo.SubjectAlreadyDecided):
        repo.apply_subject_decision(
            "r1",
            subject_key=key("s1"),
            decision=SubjectDecision.REJECTED,
            decided_by="u2",
            expected_version=2,
            now_iso="2026-07-21T04:00:00Z",
        )
    # And nothing moved: the row, the version and the counts are untouched.
    got = repo.get_review("r1")
    assert got.subject_states[key("s1")].decision == SubjectDecision.APPROVED
    assert got.version == 2
    assert got.subject_counts.decided == 1


def test_apply_subject_decision_other_subject_untouched(repo):
    repo.create_review(_segmented_review())
    repo.apply_subject_decision(
        "r1",
        subject_key=key("s1"),
        decision=SubjectDecision.APPROVED,
        decided_by="u1",
        expected_version=1,
        now_iso="2026-07-21T03:00:00Z",
    )
    got = repo.get_review("r1")
    assert key("s2") not in got.subject_states, "an undecided subject has no row"


def test_a_stale_version_is_refused_without_writing_the_row(repo):
    repo.create_review(_segmented_review())
    with pytest.raises(repo.SubjectAlreadyDecided):
        repo.apply_subject_decision(
            "r1",
            subject_key=key("s1"),
            decision=SubjectDecision.APPROVED,
            decided_by="u1",
            expected_version=7,
            now_iso="2026-07-21T03:00:00Z",
        )
    assert repo.get_review("r1").subject_states == {}


def _to_changes_requested(repo, review_id):
    """Resubmission is only legal from ``changes_requested`` (RV-003)."""
    review = repo.get_review(review_id)
    assert repo.transition_status(
        review, new_status=ReviewStatus.CHANGES_REQUESTED, now_iso="2026-07-21T04:00:00Z"
    )
    return repo.get_review(review_id)


def test_new_cycle_clears_subject_rows(repo):
    repo.create_review(_segmented_review())
    repo.apply_subject_decision(
        "r1",
        subject_key=key("s1"),
        decision=SubjectDecision.APPROVED,
        decided_by="u1",
        expected_version=1,
        now_iso="2026-07-21T03:00:00Z",
    )
    review = _to_changes_requested(repo, "r1")
    cycle_before = review.revision_cycle
    repo.resubmit_review(review, expected_version=review.version, now_iso="2026-07-21T05:00:00Z")
    got = repo.get_review("r1")
    assert got.subject_states == {}
    assert got.subject_counts.model_dump() == {
        "total": 2,
        "decided": 0,
        "approved": 0,
        "rejected": 0,
    }
    assert got.revision_cycle == cycle_before + 1


# --- idempotency ----------------------------------------------------


def test_idempotency_get_put_roundtrip(repo):
    repo.create_review(_review())
    rec = IdempotencyRecord(
        idempotency_key="k9",
        review_id="r1",
        tenant_id="t1",
        caller_principal="u1",
        request_hash="hash-1",
        response={"ok": True},
        ttl=9999999999,
    )
    repo.put_idempotency(rec)
    got = repo.get_idempotency("r1", "k9")
    assert got is not None
    assert got.caller_principal == "u1"
    assert got.request_hash == "hash-1"


def test_stamp_callback_delivered(repo):
    repo.create_review(_review())
    repo.stamp_callback_delivered("r1", "2026-07-21T05:00:00Z")
    assert repo.get_review("r1").callback_delivered_at == "2026-07-21T05:00:00Z"


# --- GSI4 duplicate / fan-out ------------------------------------------------


def test_find_active_reviews_for_asset(repo):
    repo.create_review(_review())
    matches = repo.find_active_reviews_for_asset("t1", "a1", "general")
    assert [m.review_id for m in matches] == ["r1"]


def test_find_active_excludes_terminal(repo):
    repo.create_review(_review(status=ReviewStatus.APPROVED))
    assert repo.find_active_reviews_for_asset("t1", "a1", "general") == []


def test_find_reviews_referencing_asset(repo):
    repo.create_review(_review())
    reviews = repo.find_reviews_referencing_asset("a1")
    assert [r.review_id for r in reviews] == ["r1"]


# --- actor-loop team merge ---------------------------------------------------


def test_a_queue_lists_assigned_and_unassigned_reviews_and_my_reviews_only_mine(repo):
    repo.create_review(_review(review_id="r1", assignees=["u1"]))
    repo.create_review(_review(review_id="r2", assignees=[]))
    in_queue, _ = repo.list_queue_reviews("general")
    assert {c.review_id for c in in_queue} == {"r1", "r2"}
    mine, _ = repo.list_actor_candidates("u1")
    assert [c.review_id for c in mine] == ["r1"]
    waiting, _ = repo.list_queue_reviews("general", accept=lambda r: r.is_unassigned)
    assert [c.review_id for c in waiting] == ["r2"]


def test_a_moved_version_is_distinguished_from_an_already_decided_subject(repo):
    """The route retries only when the subject is still undecided."""
    repo.create_review(_segmented_review())
    with pytest.raises(repo.ReviewVersionMoved):
        repo.apply_subject_decision(
            "r1",
            subject_key=key("s1"),
            decision=SubjectDecision.APPROVED,
            decided_by="u1",
            expected_version=7,
            now_iso="2026-07-21T03:00:00Z",
        )
    repo.apply_subject_decision(
        "r1",
        subject_key=key("s1"),
        decision=SubjectDecision.APPROVED,
        decided_by="u1",
        expected_version=1,
        now_iso="2026-07-21T03:00:00Z",
    )
    with pytest.raises(repo.SubjectAlreadyDecided) as caught:
        repo.apply_subject_decision(
            "r1",
            subject_key=key("s1"),
            decision=SubjectDecision.REJECTED,
            decided_by="u2",
            expected_version=2,
            now_iso="2026-07-21T04:00:00Z",
        )
    assert not isinstance(caught.value, repo.ReviewVersionMoved)


# --- subject rows hold the definitions too --------------------------


def _many_subject_review(n: int) -> Review:
    subjects = [subject(f"s{i}", label=f"Shot {i} — " + "x" * 80) for i in reversed(range(n))]
    return _review(assets=[ReviewAsset(asset_id="a1", subjects=subjects)])


def test_the_review_item_carries_counts_not_subjects(repo):
    review = _many_subject_review(500)
    repo.create_review(review)
    meta = repo.table.get_item(Key={"PK": "TENANT#t1#REVIEW#r1", "SK": "METADATA"})["Item"]
    assert all("subjects" not in asset for asset in meta["assets"])
    assert meta["subject_counts"]["total"] == 500
    # The item no longer grows with the subject count.
    assert len(json.dumps(meta, default=str)) < 8 * 1024
    got = repo.get_review("r1")
    assert [s.subject_key for s in got.subjects()] == [s.subject_key for s in review.subjects()]
    assert got.subjects()[0].label == review.subjects()[0].label
    assert got.subject_counts.total == 500 and got.subject_states == {}


def test_a_decision_needs_a_declared_subject(repo):
    repo.create_review(_segmented_review())
    with pytest.raises(repo.SubjectAlreadyDecided) as caught:
        repo.apply_subject_decision(
            "r1",
            subject_key=key("ghost"),
            decision=SubjectDecision.APPROVED,
            decided_by="u1",
            expected_version=1,
            now_iso="2026-07-21T03:00:00Z",
        )
    assert not isinstance(caught.value, repo.ReviewVersionMoved)
    assert repo.get_review("r1").subject_counts.decided == 0


def test_a_new_cycle_keeps_the_subjects_and_clears_only_the_decisions(repo):
    repo.create_review(_segmented_review())
    repo.apply_subject_decision(
        "r1",
        subject_key=key("s2"),
        decision=SubjectDecision.REJECTED,
        decided_by="u1",
        expected_version=1,
        now_iso="2026-07-21T03:00:00Z",
    )
    review = _to_changes_requested(repo, "r1")
    repo.resubmit_review(review, expected_version=review.version, now_iso="2026-07-21T05:00:00Z")
    got = repo.get_review("r1")
    assert [s.subject_key for s in got.subjects()] == [key("s1"), key("s2")]
    assert got.subject_states == {}
    # And the cleared subject can be decided again in the new cycle.
    repo.apply_subject_decision(
        "r1",
        subject_key=key("s2"),
        decision=SubjectDecision.APPROVED,
        decided_by="u2",
        expected_version=got.version,
        now_iso="2026-07-21T06:00:00Z",
    )
    assert repo.get_review("r1").subject_states[key("s2")].decision == SubjectDecision.APPROVED


def test_a_list_read_without_subject_rows_still_reports_segmented(repo):
    repo.create_review(_segmented_review())
    meta = repo.table.get_item(Key={"PK": "TENANT#t1#REVIEW#r1", "SK": "METADATA"})["Item"]
    unhydrated = Review.model_validate(meta)
    assert unhydrated.subjects() == []
    assert unhydrated.is_segmented and unhydrated.subject_counts.total == 2


def test_a_failed_create_leaves_no_subject_rows(repo, monkeypatch):
    def boom(**_kw):
        raise RuntimeError("transaction failed")

    monkeypatch.setattr(repo.client, "transact_write_items", boom)
    with pytest.raises(RuntimeError):
        repo.create_review(_segmented_review())
    rows = repo.table.query(
        KeyConditionExpression="PK = :pk",
        ExpressionAttributeValues={":pk": "TENANT#t1#REVIEW#r1"},
    )["Items"]
    assert rows == []


# --- queues that hold work: claims, reassign, move (review-queues) ---

NOW = "2026-07-21T00:00:00.000000Z"
LATER = "2026-07-21T01:00:00.000000Z"


def _open_users(repo, review_id):
    return sorted(
        r.assignee_id
        for r in repo.list_assignment_rows(review_id)
        if r.is_open and r.assignee_type == AssignmentType.USER
    )


def test_claim_makes_the_member_sole_assignee_with_an_expiring_lease(repo):
    repo.create_review(_review(assignees=[]))
    assert repo.claim(repo.get_review("r1"), "m1", lease_minutes=30, now_iso=NOW)
    got = repo.get_review("r1")
    assert got.assignees == ["m1"] and got.claim_user_id == "m1"
    assert got.claim_expires_at == "2026-07-21T00:30:00.000000Z"
    assert got.status == ReviewStatus.IN_PROGRESS and got.version == 2
    assert _open_users(repo, "r1") == ["m1"]
    mine, _ = repo.list_actor_candidates("m1")
    assert [r.review_id for r in mine] == ["r1"]


def test_of_two_claims_from_one_read_exactly_one_wins(repo):
    repo.create_review(_review(assignees=[]))
    seen = repo.get_review("r1")
    results = [
        repo.claim(seen, "m1", lease_minutes=30, now_iso=NOW),
        repo.claim(seen, "m2", lease_minutes=30, now_iso=NOW),
    ]
    assert results == [True, False]
    assert repo.get_review("r1").assignees == ["m1"]
    assert _open_users(repo, "r1") == ["m1"]


def test_a_live_claim_cannot_be_taken_but_a_lapsed_one_can(repo):
    repo.create_review(_review(assignees=[]))
    repo.claim(repo.get_review("r1"), "m1", lease_minutes=5, now_iso=NOW)
    held = repo.get_review("r1")
    assert not repo.claim(held, "m2", lease_minutes=30, now_iso="2026-07-21T00:04:00.000000Z")
    assert repo.claim(held, "m2", lease_minutes=30, now_iso="2026-07-21T00:06:00.000000Z")
    got = repo.get_review("r1")
    assert got.assignees == ["m2"] and got.claim_user_id == "m2"
    assert _open_users(repo, "r1") == ["m2"], "the lapsed claimant's row closes"


def test_a_producer_assigned_review_cannot_be_claimed(repo):
    repo.create_review(_review(assignees=["u1"]))
    assert not repo.claim(repo.get_review("r1"), "m1", lease_minutes=30, now_iso=NOW)


def test_only_the_holder_renews_a_live_claim(repo):
    repo.create_review(_review(assignees=[]))
    repo.claim(repo.get_review("r1"), "m1", lease_minutes=30, now_iso=NOW)
    held = repo.get_review("r1")
    assert not repo.renew_claim(held, "m2", lease_minutes=30, now_iso=NOW)
    assert repo.renew_claim(held, "m1", lease_minutes=30, now_iso="2026-07-21T00:20:00.000000Z")
    assert repo.get_review("r1").claim_expires_at == "2026-07-21T00:50:00.000000Z"
    assert not repo.renew_claim(held, "m1", lease_minutes=30, now_iso="2026-07-21T02:00:00.000000Z")


def test_release_returns_the_review_to_its_queue_unassigned(repo):
    repo.create_review(_review(assignees=[]))
    repo.claim(repo.get_review("r1"), "m1", lease_minutes=30, now_iso=NOW)
    assert repo.release(repo.get_review("r1"), "m1", now_iso=LATER)
    got = repo.get_review("r1")
    assert got.assignees == [] and got.claim_user_id is None and got.claim_expires_at is None
    assert _open_users(repo, "r1") == []
    waiting, _ = repo.list_queue_reviews("general", accept=lambda r: r.is_unassigned)
    assert [r.review_id for r in waiting] == ["r1"]


def test_reassign_replaces_assignees_in_one_step_and_refuses_a_stale_read(repo):
    repo.create_review(_review(assignees=["u1", "u2"]))
    stale = repo.get_review("r1")
    assert repo.reassign(stale, ["u2", "u3"], by="admin", now_iso=LATER)
    got = repo.get_review("r1")
    assert got.assignees == ["u2", "u3"] and got.version == stale.version + 1
    assert _open_users(repo, "r1") == ["u2", "u3"]
    rows = {r.assignee_id: r for r in repo.list_assignment_rows("r1")}
    assert rows["u1"].row_state == RowState.REASSIGNED
    assert rows["u3"].assigned_at == LATER, "the new row records when it was assigned"
    assert not repo.reassign(stale, ["u9"], by="admin", now_iso=LATER)
    assert repo.get_review("r1").assignees == ["u2", "u3"]


def test_reassign_to_nobody_returns_the_review_to_its_queue(repo):
    repo.create_review(_review(assignees=["u1"]))
    assert repo.reassign(repo.get_review("r1"), [], by="admin", now_iso=LATER)
    assert repo.get_review("r1").is_unassigned
    assert _open_users(repo, "r1") == []


def test_move_puts_the_review_unassigned_in_the_other_queue(repo):
    repo.create_review(_review(assignees=["u1"]))
    assert repo.move(repo.get_review("r1"), "legal", by="admin", now_iso=LATER)
    got = repo.get_review("r1")
    assert got.queue_id == "legal" and got.assignees == []
    assert [r.review_id for r in repo.list_queue_reviews("legal")[0]] == ["r1"]
    assert repo.list_queue_reviews("general")[0] == []
    assert _open_users(repo, "r1") == []


# --- queues, members, filters --------------------------------------------------


def _queue(**kw):
    from domain.models import Queue

    return Queue(**{"queue_id": "q1", "tenant_id": "t1", "name": "Q1", **kw})


def test_queue_writes_are_version_guarded(repo):
    assert repo.create_queue(_queue())
    assert not repo.create_queue(_queue(name="again")), "create never overwrites"
    current = repo.get_queue("t1", "q1")
    assert repo.update_queue(current.model_copy(update={"name": "Renamed"}), expected_version=0)
    assert repo.get_queue("t1", "q1").version == 1
    assert not repo.update_queue(current.model_copy(update={"name": "Lost"}), expected_version=0)
    assert repo.get_queue("t1", "q1").name == "Renamed"
    assert not repo.delete_queue("t1", "q1", expected_version=0)
    assert repo.delete_queue("t1", "q1", expected_version=1)
    assert repo.get_queue("t1", "q1") is None


def test_members_are_replaced_as_a_set_and_never_listed_as_queues(repo):
    from domain.models import QueueMember, QueueMemberKind

    def member(kind, mid):
        return QueueMember(queue_id="q1", tenant_id="t1", member_id=mid, kind=QueueMemberKind(kind))

    repo.create_queue(_queue())
    queue = repo.get_queue("t1", "q1")
    assert repo.replace_queue_members(
        queue, [member("user", "u1"), member("team", "qc")], expected_version=0, now_iso=NOW
    )
    assert {(m.kind.value, m.member_id) for m in repo.list_queue_members("t1", "q1")} == {
        ("user", "u1"),
        ("team", "qc"),
    }
    assert [q.queue_id for q in repo.list_queues("t1")] == ["q1"]
    queue = repo.get_queue("t1", "q1")
    assert repo.replace_queue_members(
        queue, [member("user", "u2")], expected_version=1, now_iso=NOW
    )
    assert [m.member_id for m in repo.list_queue_members("t1", "q1")] == ["u2"]
    assert not repo.replace_queue_members(
        queue, [member("user", "u3")], expected_version=1, now_iso=NOW
    ), "a stale member edit is refused"
    assert repo.delete_queue("t1", "q1", expected_version=2)
    assert repo.list_all_queue_members("t1") == [], "deleting a queue removes its members"


def test_a_queue_with_open_reviews_reports_it(repo):
    assert not repo.queue_has_open_reviews("general")
    repo.create_review(_review(assignees=[]))
    assert repo.queue_has_open_reviews("general")


def test_filter_writes_are_version_guarded(repo):
    from domain.models import Filter

    flt = Filter(filter_id="f1", tenant_id="t1", name="Mine", owner_id="u1")
    assert repo.create_filter(flt) and not repo.create_filter(flt)
    assert repo.update_filter(flt.model_copy(update={"name": "Renamed"}), expected_version=0)
    assert not repo.update_filter(flt.model_copy(update={"name": "Lost"}), expected_version=0)
    assert [f.name for f in repo.list_filters("t1")] == ["Renamed"]
    assert repo.delete_filter("t1", "f1", expected_version=1)
    assert repo.get_filter("t1", "f1") is None
