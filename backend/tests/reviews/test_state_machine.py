"""State-machine table tests."""

from __future__ import annotations

import pytest
from domain.models import (
    DecisionVerb,
    Review,
    ReviewAsset,
    ReviewStatus,
    SubjectDecision,
    SubjectDecisionState,
)
from domain.state_machine import (
    DECISION_FINALIZING_STATUSES,
    TERMINAL_STATUSES,
    aggregate_subject_status,
    all_subjects_decided,
    can_transition,
    ensure_in_progress,
    is_decision_finalizing,
    is_terminal,
    status_for_verb,
    validate_subject_scope,
)

from tests.reviews._subjects import key, subject


class _Ctx:
    """Minimal RequestContext stand-in for access/state evaluation."""

    def __init__(self, user_id="u1", teams=None, perms=None):
        self.user_id = user_id
        self.teams = teams or []
        self._perms = set(perms or [])

    def has_permission(self, permission: str) -> bool:
        return permission in self._perms


def _review(**kw) -> Review:
    base = {
        "review_id": "r1",
        "tenant_id": "t1",
        "title": "x",
        "type_id": "general",
        "queue_id": "general",
    }
    base.update(kw)
    return Review(**base)


# --- status sets -------------------------------------------------------------


def test_terminal_statuses_exact():
    assert {
        ReviewStatus.APPROVED,
        ReviewStatus.REJECTED,
        ReviewStatus.PARTIALLY_APPROVED,
        ReviewStatus.TIMED_OUT,
        ReviewStatus.CANCELLED,
    } == TERMINAL_STATUSES


def test_decision_finalizing_includes_changes_requested_but_terminal_does_not():
    # F1: changes_requested finalizes the cycle but is NOT terminal.
    assert ReviewStatus.CHANGES_REQUESTED in DECISION_FINALIZING_STATUSES
    assert ReviewStatus.CHANGES_REQUESTED not in TERMINAL_STATUSES
    assert is_decision_finalizing(ReviewStatus.CHANGES_REQUESTED)
    assert not is_terminal(ReviewStatus.CHANGES_REQUESTED)


@pytest.mark.parametrize(
    ("current", "target", "expected"),
    [
        (ReviewStatus.PENDING, ReviewStatus.IN_PROGRESS, True),
        (ReviewStatus.PENDING, ReviewStatus.APPROVED, True),
        (ReviewStatus.PENDING, ReviewStatus.CANCELLED, True),
        (ReviewStatus.IN_PROGRESS, ReviewStatus.APPROVED, True),
        (ReviewStatus.IN_PROGRESS, ReviewStatus.REJECTED, True),
        (ReviewStatus.IN_PROGRESS, ReviewStatus.PARTIALLY_APPROVED, True),
        (ReviewStatus.IN_PROGRESS, ReviewStatus.CHANGES_REQUESTED, True),
        (ReviewStatus.CHANGES_REQUESTED, ReviewStatus.PENDING, True),
        # illegal
        (ReviewStatus.APPROVED, ReviewStatus.PENDING, False),
        (ReviewStatus.CHANGES_REQUESTED, ReviewStatus.APPROVED, False),
        (ReviewStatus.IN_PROGRESS, ReviewStatus.PENDING, False),
        (ReviewStatus.TIMED_OUT, ReviewStatus.APPROVED, False),
        (ReviewStatus.CANCELLED, ReviewStatus.IN_PROGRESS, False),
    ],
)
def test_transition_table(current, target, expected):
    assert can_transition(current, target) is expected


@pytest.mark.parametrize(
    ("verb", "status"),
    [
        (DecisionVerb.APPROVE, ReviewStatus.APPROVED),
        (DecisionVerb.REJECT, ReviewStatus.REJECTED),
        (DecisionVerb.REQUEST_CHANGES, ReviewStatus.CHANGES_REQUESTED),
    ],
)
def test_status_for_verb(verb, status):
    assert status_for_verb(verb) == status


def test_status_for_reserved_verb_raises():
    with pytest.raises(KeyError):
        status_for_verb(DecisionVerb.ACCEPTED_WITH_NOTES)


# --- ensure_in_progress ---------------------------------------------


def test_ensure_in_progress_fires_for_acting_direct_assignee():
    review = _review(status=ReviewStatus.PENDING, assignees=["u1"])
    ctx = _Ctx(user_id="u1", perms=["reviews:decide"])
    effect = ensure_in_progress(ctx, review)
    assert effect.should_transition is True
    assert effect.to_status == ReviewStatus.IN_PROGRESS


def test_ensure_in_progress_fires_for_a_claimant_with_decide():
    review = _review(
        status=ReviewStatus.PENDING,
        assignees=["u9"],
        claim_user_id="u9",
        claim_expires_at="2999-01-01T00:00:00Z",
    )
    ctx = _Ctx(user_id="u9", teams=["team-a"], perms=["reviews:decide"])
    assert ensure_in_progress(ctx, review).should_transition is True


def test_ensure_in_progress_skips_a_claimant_without_decide():
    review = _review(
        status=ReviewStatus.PENDING,
        assignees=["u9"],
        claim_user_id="u9",
        claim_expires_at="2999-01-01T00:00:00Z",
    )
    ctx = _Ctx(user_id="u9", teams=["team-a"], perms=[])
    assert ensure_in_progress(ctx, review).should_transition is False


def test_ensure_in_progress_skips_a_queue_member_who_has_not_claimed():
    """Members act through a claim; seeing the queue is not being an assignee."""
    review = _review(status=ReviewStatus.PENDING, assignees=[])
    ctx = _Ctx(user_id="u9", teams=["team-a"], perms=["reviews:decide"])
    assert ensure_in_progress(ctx, review).should_transition is False


def test_ensure_in_progress_skips_mentioned_only_user():
    review = _review(status=ReviewStatus.PENDING, assignees=["u1"], mentioned_users=["u2"])
    ctx = _Ctx(user_id="u2", perms=["reviews:read"])
    assert ensure_in_progress(ctx, review).should_transition is False


def test_ensure_in_progress_no_op_when_not_pending():
    review = _review(status=ReviewStatus.IN_PROGRESS, assignees=["u1"])
    ctx = _Ctx(user_id="u1", perms=["reviews:decide"])
    assert ensure_in_progress(ctx, review).should_transition is False


# --- segment aggregate ---------------------------------------------


def _segmented_review(states: dict[str, SubjectDecision]) -> Review:
    subjects = [subject(sid) for sid in states]
    review = _review(assets=[ReviewAsset(asset_id="a1", subjects=subjects)])
    review.subject_states = {
        key(sid): SubjectDecisionState(decision=dec) for sid, dec in states.items()
    }
    return review


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ({"s1": SubjectDecision.APPROVED, "s2": SubjectDecision.APPROVED}, ReviewStatus.APPROVED),
        ({"s1": SubjectDecision.REJECTED, "s2": SubjectDecision.REJECTED}, ReviewStatus.REJECTED),
        (
            {"s1": SubjectDecision.APPROVED, "s2": SubjectDecision.REJECTED},
            ReviewStatus.PARTIALLY_APPROVED,
        ),
    ],
)
def test_aggregate_subject_status(states, expected):
    review = _segmented_review(states)
    assert all_subjects_decided(review) is True
    assert aggregate_subject_status(review) == expected


def test_all_subjects_decided_false_when_undecided():
    review = _segmented_review({"s1": SubjectDecision.APPROVED, "s2": SubjectDecision.UNDECIDED})
    assert all_subjects_decided(review) is False


def test_all_subjects_decided_false_for_segmentless():
    assert all_subjects_decided(_review()) is False


# --- E1 segment-scope validation ----------------------------------


def test_e1_segmentless_with_segment_id_rejected():
    err = validate_subject_scope(_review(), "s1")
    assert err is not None and err.field == "subjectKey"


def test_e1_segmented_missing_segment_id_rejected():
    review = _segmented_review({"s1": SubjectDecision.UNDECIDED})
    err = validate_subject_scope(review, None)
    assert err is not None and err.field == "subjectKey"


def test_e1_segmented_unknown_segment_id_rejected():
    review = _segmented_review({"s1": SubjectDecision.UNDECIDED})
    err = validate_subject_scope(review, "does-not-exist")
    assert err is not None


def test_e1_valid_scopes_pass():
    assert validate_subject_scope(_review(), None) is None
    review = _segmented_review({"s1": SubjectDecision.UNDECIDED})
    assert validate_subject_scope(review, key("s1")) is None
