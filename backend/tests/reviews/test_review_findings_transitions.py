"""S1: one transition gateway derived from the state machine.

Closes RV-003/RV-026 at the storage layer for every status writer, RV-029 (a lost race
is retried, a settled review skipped), RV-054 (no SLA mark on a closed review) and
RV-023 (``can_transition``'s table is the one the writes use).
"""

from __future__ import annotations

import pytest
from domain.models import ReviewStatus
from domain.state_machine import TransitionResult, allowed_from

from tests.reviews.test_api_decisions import _seed_review

NOW = "2026-11-11T00:00:00Z"


def test_the_condition_sets_come_from_the_state_machine():
    assert allowed_from(ReviewStatus.APPROVED) == {ReviewStatus.PENDING, ReviewStatus.IN_PROGRESS}
    assert allowed_from(ReviewStatus.PENDING) == {ReviewStatus.CHANGES_REQUESTED}
    assert ReviewStatus.CHANGES_REQUESTED in allowed_from(ReviewStatus.CANCELLED)
    assert ReviewStatus.CHANGES_REQUESTED not in allowed_from(ReviewStatus.TIMED_OUT)


def test_transition_results_are_typed(reviews_table):
    repo = _seed_review(reviews_table)
    review = repo.get_review("rev_1")

    assert repo.transition(review, new_status=ReviewStatus.CANCELLED, now_iso=NOW) == (
        TransitionResult.APPLIED
    )
    # The same stale snapshot again: the review is already where the caller wanted it.
    assert repo.transition(review, new_status=ReviewStatus.CANCELLED, now_iso=NOW) == (
        TransitionResult.ALREADY_IN_TARGET
    )
    # Cancelled is terminal: nothing may leave it.
    fresh = repo.get_review("rev_1")
    assert repo.transition(fresh, new_status=ReviewStatus.PENDING, now_iso=NOW) == (
        TransitionResult.ILLEGAL_FROM
    )


def test_a_lost_race_is_reported_as_version_moved(reviews_table):
    repo = _seed_review(reviews_table)
    stale = repo.get_review("rev_1")
    assert repo.bump_in_progress("rev_1", stale.version, NOW)
    assert repo.transition(stale, new_status=ReviewStatus.CANCELLED, now_iso=NOW) == (
        TransitionResult.VERSION_MOVED
    )


def test_a_changes_requested_review_cannot_be_timed_out_or_decided(reviews_table):
    """RV-026 for workers: the timeout must not spend a token request_changes already used."""
    repo = _seed_review(reviews_table)
    review = repo.get_review("rev_1")
    assert repo.transition(review, new_status=ReviewStatus.CHANGES_REQUESTED, now_iso=NOW) == (
        TransitionResult.APPLIED
    )
    cr = repo.get_review("rev_1")
    for target in (ReviewStatus.TIMED_OUT, ReviewStatus.APPROVED):
        assert repo.transition(cr, new_status=target, now_iso=NOW) == TransitionResult.ILLEGAL_FROM
    assert repo.transition(cr, new_status=ReviewStatus.CANCELLED, now_iso=NOW) == (
        TransitionResult.APPLIED
    )


def test_retrying_transition_survives_an_unrelated_version_bump(reviews_table):
    """RV-029: an asset-deletion cancel must not skip a live review that just moved."""
    repo = _seed_review(reviews_table)
    stale = repo.get_review("rev_1")
    assert repo.bump_in_progress("rev_1", stale.version, NOW)  # e.g. a first annotation
    result, applied_to = repo.transition_with_retry(
        stale, new_status=ReviewStatus.CANCELLED, now_iso=NOW
    )
    assert result is TransitionResult.APPLIED
    assert repo.get_review("rev_1").status is ReviewStatus.CANCELLED
    assert applied_to.version == stale.version + 1


def test_an_sla_breach_is_not_marked_on_a_closed_review(reviews_table):
    """RV-054."""
    repo = _seed_review(reviews_table)
    review = repo.get_review("rev_1")
    repo.transition(review, new_status=ReviewStatus.APPROVED, now_iso=NOW)
    closed = repo.get_review("rev_1")
    assert repo.mark_sla_breached(closed, breached_at=NOW, needs_staffing=True) is False
    assert repo.get_review("rev_1").is_overdue is not True


@pytest.mark.parametrize("status", [ReviewStatus.PENDING, ReviewStatus.IN_PROGRESS])
def test_an_sla_breach_is_marked_once_on_an_open_review(reviews_table, status):
    repo = _seed_review(reviews_table)
    review = repo.get_review("rev_1")
    if status is ReviewStatus.IN_PROGRESS:
        repo.bump_in_progress("rev_1", review.version, NOW)
        review = repo.get_review("rev_1")
    assert repo.mark_sla_breached(review, breached_at=NOW, needs_staffing=False) is True
    assert repo.mark_sla_breached(review, breached_at=NOW, needs_staffing=False) is False


# --- GSI4SK carries the status: every status write must move it -----------------------

QUEUE_NOW = "2026-11-11T00:00:00.000000Z"


def _assert_gsi4sk_matches_status(repo, review_id):
    from infra import keys

    item = repo.table.get_item(Key={"PK": keys.review_pk("tenant-A", review_id), "SK": "METADATA"})[
        "Item"
    ]
    assert item["GSI4SK"] == keys.asset_gsi4sk(review_id, item["status"]), (
        f"GSI4SK {item['GSI4SK']!r} disagrees with status {item['status']!r}"
    )
    return item["status"]


def test_a_first_write_moves_the_asset_index_key_with_the_status(reviews_table):
    repo = _seed_review(reviews_table)
    review = repo.get_review("rev_1")
    assert repo.bump_in_progress("rev_1", review.version, NOW)
    assert _assert_gsi4sk_matches_status(repo, "rev_1") == "in_progress"


def test_a_claim_moves_the_asset_index_key_with_the_status(reviews_table):
    repo = _seed_review(reviews_table)
    review = repo.get_review("rev_1")
    # Return it to its queue, then claim it: the claim is what sets in_progress.
    assert repo.reassign(review, [], by="admin", now_iso=QUEUE_NOW)
    assert _assert_gsi4sk_matches_status(repo, "rev_1") == "pending"
    assert repo.claim(repo.get_review("rev_1"), "m1", lease_minutes=30, now_iso=QUEUE_NOW)
    assert _assert_gsi4sk_matches_status(repo, "rev_1") == "in_progress"


def test_every_status_writer_keeps_the_asset_index_key_in_step(reviews_table):
    """Walk one review through each writer and check the invariant after every step."""
    repo = _seed_review(reviews_table)
    steps = [
        lambda r: repo.bump_in_progress("rev_1", r.version, NOW),
        lambda r: repo.transition(r, new_status=ReviewStatus.CHANGES_REQUESTED, now_iso=NOW),
        lambda r: repo.resubmit_review(r, expected_version=r.version, now_iso=NOW),
        lambda r: repo.reassign(r, [], by="admin", now_iso=QUEUE_NOW),
        lambda r: repo.claim(r, "m1", lease_minutes=30, now_iso=QUEUE_NOW),
        lambda r: repo.release(r, "m1", now_iso=QUEUE_NOW),
        lambda r: repo.transition(r, new_status=ReviewStatus.CANCELLED, now_iso=NOW),
    ]
    seen = []
    for step in steps:
        assert step(repo.get_review("rev_1"))
        seen.append(_assert_gsi4sk_matches_status(repo, "rev_1"))
    assert seen == [
        "in_progress",
        "changes_requested",
        "pending",
        "pending",
        "in_progress",
        "in_progress",
        "cancelled",
    ]
