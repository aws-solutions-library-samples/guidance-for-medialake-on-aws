"""Review lifecycle state machine — pure functions over models.

Covers the lifecycle, per-segment decisions and their aggregate, the
decision-finalizing transition set, the single ``ensure_in_progress``
implementation, and segment-scope validation.

No AWS imports. The infra layer applies the *effects* these functions
describe (conditional writes, version bumps); this module owns only the
*rules*.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from domain.access import is_acting_assignee
from domain.models import (
    DecisionVerb,
    Review,
    ReviewStatus,
    SubjectDecision,
)

# ---------------------------------------------------------------------------
# Status sets
# ---------------------------------------------------------------------------

#: Terminal statuses — no further transitions.
TERMINAL_STATUSES: frozenset[ReviewStatus] = frozenset(
    {
        ReviewStatus.APPROVED,
        ReviewStatus.REJECTED,
        ReviewStatus.PARTIALLY_APPROVED,
        ReviewStatus.TIMED_OUT,
        ReviewStatus.CANCELLED,
    }
)

#: Decision-finalizing transitions. ``changes_requested`` is
#: non-terminal (resubmit → pending) but finalizes the cycle's decision and
#: closes remaining assignment rows as ``superseded``.
DECISION_FINALIZING_STATUSES: frozenset[ReviewStatus] = frozenset(
    {
        ReviewStatus.APPROVED,
        ReviewStatus.REJECTED,
        ReviewStatus.PARTIALLY_APPROVED,
        ReviewStatus.CHANGES_REQUESTED,
        ReviewStatus.TIMED_OUT,
        ReviewStatus.CANCELLED,
    }
)

#: Allowed status → status transitions. ``pending``/``in_progress``
#: may reach any decision-finalizing status (incl. via timeout/cancel);
#: ``changes_requested`` returns to ``pending`` on resubmission.
_ALLOWED_TRANSITIONS: dict[ReviewStatus, frozenset[ReviewStatus]] = {
    ReviewStatus.PENDING: frozenset(
        {
            ReviewStatus.IN_PROGRESS,
            ReviewStatus.APPROVED,
            ReviewStatus.REJECTED,
            ReviewStatus.PARTIALLY_APPROVED,
            ReviewStatus.CHANGES_REQUESTED,
            ReviewStatus.TIMED_OUT,
            ReviewStatus.CANCELLED,
        }
    ),
    ReviewStatus.IN_PROGRESS: frozenset(
        {
            ReviewStatus.APPROVED,
            ReviewStatus.REJECTED,
            ReviewStatus.PARTIALLY_APPROVED,
            ReviewStatus.CHANGES_REQUESTED,
            ReviewStatus.TIMED_OUT,
            ReviewStatus.CANCELLED,
        }
    ),
    # Resubmit returns a changes-requested review to pending. It can also be cancelled
    # (the requester abandons it, its asset is deleted, its evidence is erased). It cannot
    # time out or be decided: a pipeline review's task token was spent by the
    # request_changes callback, so a later outcome would have nowhere to go.
    ReviewStatus.CHANGES_REQUESTED: frozenset({ReviewStatus.PENDING, ReviewStatus.CANCELLED}),
    # Terminal states have no outgoing transitions.
    ReviewStatus.APPROVED: frozenset(),
    ReviewStatus.REJECTED: frozenset(),
    ReviewStatus.PARTIALLY_APPROVED: frozenset(),
    ReviewStatus.TIMED_OUT: frozenset(),
    ReviewStatus.CANCELLED: frozenset(),
}

#: Decision verb → resulting whole-review status.
_VERB_TO_STATUS: dict[DecisionVerb, ReviewStatus] = {
    DecisionVerb.APPROVE: ReviewStatus.APPROVED,
    DecisionVerb.REJECT: ReviewStatus.REJECTED,
    DecisionVerb.REQUEST_CHANGES: ReviewStatus.CHANGES_REQUESTED,
}


def is_terminal(status: ReviewStatus) -> bool:
    """Whether ``status`` is a terminal state."""
    return status in TERMINAL_STATUSES


def is_decision_finalizing(status: ReviewStatus) -> bool:
    """Whether ``status`` finalizes the cycle's decision."""
    return status in DECISION_FINALIZING_STATUSES


def can_transition(current: ReviewStatus, target: ReviewStatus) -> bool:
    """Whether ``current → target`` is a valid lifecycle transition."""
    return target in _ALLOWED_TRANSITIONS.get(current, frozenset())


def allowed_from(target: ReviewStatus) -> frozenset[ReviewStatus]:
    """Every status that may move to ``target`` (S1: the gateway's condition set)."""
    return frozenset(src for src, targets in _ALLOWED_TRANSITIONS.items() if target in targets)


class TransitionResult(StrEnum):
    """Outcome of a conditional status write.

    Callers distinguish "already done" from "lost a race": only ``VERSION_MOVED`` is
    worth a re-read and retry; ``ILLEGAL_FROM`` is a 409 for a route and a no-op for an
    at-least-once worker.
    """

    APPLIED = "applied"
    ALREADY_IN_TARGET = "already_in_target"
    ILLEGAL_FROM = "illegal_from"
    VERSION_MOVED = "version_moved"


def status_for_verb(verb: DecisionVerb) -> ReviewStatus:
    """Resulting whole-review status for a decision verb.

    Raises ``KeyError`` for reserved-rejected verbs (``accepted_with_notes``);
    the API rejects those before reaching here (INVALID_DECISION).
    """
    return _VERB_TO_STATUS[verb]


# ---------------------------------------------------------------------------
# ensure_in_progress — the single pending → in_progress implementation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TransitionEffect:
    """The effect the adapter must apply for a ``pending → in_progress`` bump.

    ``should_transition`` is True only when the caller is an acting assignee and
    the review is currently ``pending``. The adapter performs the conditional
    ``UpdateItem`` (``status = pending``) that bumps ``version``.
    """

    should_transition: bool
    from_status: ReviewStatus
    to_status: ReviewStatus = ReviewStatus.IN_PROGRESS


def ensure_in_progress(ctx, review: Review) -> TransitionEffect:
    """Compute the ``pending → in_progress`` transition effect.

    Fires only for *acting assignees* (direct, or team member with effective
    ``reviews:decide``) — participant-only writers (mention/creator replies)
    never transition state. Conditional on ``status == pending``. The adapter
    applies the version-bumping conditional write; the Streams-driven indexer
    handles the projection effect (there is no row mirroring).
    """
    should = review.status == ReviewStatus.PENDING and is_acting_assignee(ctx, review)
    return TransitionEffect(should_transition=should, from_status=review.status)


# ---------------------------------------------------------------------------
# Subject aggregate mapping
# ---------------------------------------------------------------------------


def all_subjects_decided(review: Review) -> bool:
    """Whether every declared subject has a non-``undecided`` row."""
    keys = review.subject_keys()
    if not keys:
        return False
    for key in keys:
        state = review.subject_states.get(key)
        if state is None or state.decision == SubjectDecision.UNDECIDED:
            return False
    return True


def aggregate_subject_status(review: Review) -> ReviewStatus:
    """Map decided per-subject states to the aggregate status.

    all-approved → ``approved``; all-rejected → ``rejected``; mixed →
    ``partially_approved``. Must only be called once every subject is decided
    (see :func:`all_subjects_decided`).
    """
    decisions = [
        review.subject_states[key].decision
        for key in review.subject_keys()
        if key in review.subject_states
    ]
    if not decisions:
        raise ValueError("no subject decisions to aggregate")
    approved = all(d == SubjectDecision.APPROVED for d in decisions)
    rejected = all(d == SubjectDecision.REJECTED for d in decisions)
    if approved:
        return ReviewStatus.APPROVED
    if rejected:
        return ReviewStatus.REJECTED
    return ReviewStatus.PARTIALLY_APPROVED


# ---------------------------------------------------------------------------
# Subject-scope decision validation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SubjectValidationError:
    """A field-level validation failure (maps to 422 VALIDATION_ERROR)."""

    field: str
    message: str


def validate_subject_scope(
    review: Review, subject_key: str | None
) -> SubjectValidationError | None:
    """Validate a decision's ``subject_key`` against the review.

    Returns an error (None on success) for the three cases:
    - ``subject_key`` omitted on a segmented review,
    - ``subject_key`` present on a segmentless review,
    - ``subject_key`` names a subject not present on the review.
    """
    if review.is_segmented:
        if subject_key is None:
            return SubjectValidationError(
                field="subjectKey", message="subjectKey is required for a segmented review"
            )
        if subject_key not in review.subject_keys():
            return SubjectValidationError(
                field="subjectKey", message=f"subject {subject_key!r} is not present on this review"
            )
        return None
    # Segmentless review — a subjectKey must NOT be supplied.
    if subject_key is not None:
        return SubjectValidationError(
            field="subjectKey", message="subjectKey is not allowed on a segmentless review"
        )
    return None
