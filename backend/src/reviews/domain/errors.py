"""Typed Review Service errors — the PRD error catalog.

All inherit ``MediaLakeError`` so ``register_exception_handlers`` maps them to
the right HTTP status + machine-readable ``error_code`` at the API boundary. The
catalog is closed (spine Consistency Conventions) — new codes require a PRD
change.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.exceptions import MediaLakeError


class ReviewError(MediaLakeError):
    """Base for review-domain errors with a structured ``details`` payload."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str,
        status_code: int,
        field: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, error_code=error_code, status_code=status_code, field=field)
        self.details = details or {}


# --- 404 ---------------------------------------------------------------------


class ReviewNotFoundError(ReviewError):
    """A review could not be found (404 REVIEW_NOT_FOUND)."""

    def __init__(self, review_id: str) -> None:
        super().__init__(
            f"Review {review_id} not found",
            error_code="REVIEW_NOT_FOUND",
            status_code=404,
        )


class ReviewTypeNotFoundError(ReviewError):
    """A review type could not be found (404 REVIEW_TYPE_NOT_FOUND)."""

    def __init__(self, type_id: str) -> None:
        super().__init__(
            f"Review type {type_id} not found",
            error_code="REVIEW_TYPE_NOT_FOUND",
            status_code=404,
        )


class AssetNotFoundError(ReviewError):
    """A referenced asset does not exist (404 ASSET_NOT_FOUND)."""

    def __init__(self, asset_id: str) -> None:
        super().__init__(
            f"Asset {asset_id} not found",
            error_code="ASSET_NOT_FOUND",
            status_code=404,
        )


# --- 422 ---------------------------------------------------------------------


class ReviewValidationError(ReviewError):
    """Input validation failed (422 VALIDATION_ERROR)."""

    def __init__(
        self, message: str, *, field: str | None = None, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(
            message,
            error_code="VALIDATION_ERROR",
            status_code=422,
            field=field,
            details=details,
        )


class SelfReviewForbiddenError(ReviewError):
    """The asset owner cannot be assigned or decide (422 SELF_REVIEW_FORBIDDEN)."""

    def __init__(self, message: str = "The asset owner cannot review their own asset") -> None:
        super().__init__(
            message,
            error_code="SELF_REVIEW_FORBIDDEN",
            status_code=422,
        )


class NoValidReviewersError(ReviewError):
    """No valid reviewers remain after self-review exclusion (422)."""

    def __init__(self, message: str = "No valid reviewers available") -> None:
        super().__init__(
            message,
            error_code="NO_VALID_REVIEWERS",
            status_code=422,
        )


class InvalidDecisionError(ReviewError):
    """Decision not allowed by the review type (422 INVALID_DECISION)."""

    def __init__(self, message: str = "Decision not allowed for this review type") -> None:
        super().__init__(message, error_code="INVALID_DECISION", status_code=422)


class ChecklistIncompleteError(ReviewError):
    """Required checklist items incomplete (422 CHECKLIST_INCOMPLETE)."""

    def __init__(self, message: str = "Required checklist items are incomplete") -> None:
        super().__init__(message, error_code="CHECKLIST_INCOMPLETE", status_code=422)


class InvalidTransitionError(ReviewError):
    """The state machine forbids this transition from the current status
    (409 INVALID_TRANSITION)."""

    def __init__(self, message: str = "Invalid review state transition") -> None:
        super().__init__(message, error_code="INVALID_TRANSITION", status_code=409)


class LimitExceededError(ReviewError):
    """A configured limit was exceeded (422 LIMIT_EXCEEDED)."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, error_code="LIMIT_EXCEEDED", status_code=422, details=details)


# --- 409 ---------------------------------------------------------------------


class DuplicateReviewError(ReviewError):
    """An active review of the same type already exists (409 DUPLICATE_REVIEW).

    ``details`` surfaces the existing review IDs (and their segment specs) for
    human judgment — there is no server-side segment-overlap math.
    """

    def __init__(
        self, message: str = "An active review already exists for this asset", *, details=None
    ) -> None:
        super().__init__(message, error_code="DUPLICATE_REVIEW", status_code=409, details=details)


class ReviewAlreadyDecidedError(ReviewError):
    """Another reviewer (or segment decision) already won (409 REVIEW_ALREADY_DECIDED)."""

    def __init__(self, message: str = "This review has already been decided") -> None:
        super().__init__(message, error_code="REVIEW_ALREADY_DECIDED", status_code=409)


class ReviewClosedError(ReviewError):
    """The review is closed to this operation (409 REVIEW_CLOSED)."""

    def __init__(self, message: str = "This review is closed") -> None:
        super().__init__(message, error_code="REVIEW_CLOSED", status_code=409)


class StaleWriteError(ReviewError):
    """The record changed, was deleted, or its review closed since it was read
    (409 STALE_WRITE). Re-read and retry."""

    def __init__(self, message: str = "This record changed since it was read") -> None:
        super().__init__(message, error_code="STALE_WRITE", status_code=409)


class IdempotencyConflictError(ReviewError):
    """Same key, different caller/body (409 IDEMPOTENCY_CONFLICT)."""

    def __init__(self, message: str = "Idempotency key conflict") -> None:
        super().__init__(message, error_code="IDEMPOTENCY_CONFLICT", status_code=409)


# --- 403 ---------------------------------------------------------------------


class NotAssignedError(ReviewError):
    """The caller is not an actionable assignee (403 NOT_ASSIGNED)."""

    def __init__(self, message: str = "You are not assigned to this review") -> None:
        super().__init__(message, error_code="NOT_ASSIGNED", status_code=403)


# --- 410 ---------------------------------------------------------------------


class TimeoutExpiredError(ReviewError):
    """A decision arrived after the review timed out (410 TIMEOUT_EXPIRED)."""

    def __init__(self, message: str = "This review has timed out") -> None:
        super().__init__(message, error_code="TIMEOUT_EXPIRED", status_code=410)


class AssetDeletedError(ReviewError):
    """The reviewed asset was deleted (410 ASSET_DELETED)."""

    def __init__(self, message: str = "The reviewed asset was deleted") -> None:
        super().__init__(message, error_code="ASSET_DELETED", status_code=410)


# --- 404 (queue) -------------------------------------------------------------


class QueueNotFoundError(ReviewError):
    """A queue could not be found (404 QUEUE_NOT_FOUND)."""

    def __init__(self, queue_id: str) -> None:
        super().__init__(
            f"Queue {queue_id} not found",
            error_code="QUEUE_NOT_FOUND",
            status_code=404,
        )


class FilterNotFoundError(ReviewError):
    """A saved filter could not be found (404 FILTER_NOT_FOUND)."""

    def __init__(self, filter_id: str) -> None:
        super().__init__(
            f"Filter {filter_id} not found", error_code="FILTER_NOT_FOUND", status_code=404
        )


# --- 409 (queues and claims) ------------------------------------------------


class ClaimTakenError(ReviewError):
    """Someone else holds a live claim, or the review is assigned (409 CLAIM_TAKEN)."""

    def __init__(self, message: str = "Another reviewer has this review") -> None:
        super().__init__(message, error_code="CLAIM_TAKEN", status_code=409)


class QueueNotEmptyError(ReviewError):
    """A queue with open reviews cannot be deleted (409 QUEUE_NOT_EMPTY)."""

    def __init__(self, queue_id: str) -> None:
        super().__init__(
            f"Queue {queue_id} still holds open reviews; move them first",
            error_code="QUEUE_NOT_EMPTY",
            status_code=409,
        )


class SystemResourceError(ReviewError):
    """A system queue, filter or type cannot be changed this way (409 SYSTEM_RESOURCE)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="SYSTEM_RESOURCE", status_code=409)


# --- 403 ---------------------------------------------------------------------


class ForbiddenReviewError(ReviewError):
    """The caller lacks object-level access to this review (403 FORBIDDEN).

    Distinct from :class:`NotAssignedError` (which specifically means the caller
    is not an actionable assignee) — this covers the participation-rule read/
    comment gate.
    """

    def __init__(self, message: str = "You do not have access to this review") -> None:
        super().__init__(message, error_code="FORBIDDEN", status_code=403)


class InvalidCursorError(ReviewError):
    """A pagination cursor the service did not issue (400 INVALID_CURSOR)."""

    def __init__(self, message: str = "The pagination cursor is not valid") -> None:
        super().__init__(message, error_code="INVALID_CURSOR", status_code=400, field="cursor")


# --- 503 --------------------------------------------------------------


class SearchUnavailableError(ReviewError):
    """The OpenSearch projection is unavailable (503 SEARCH_UNAVAILABLE).

    Projection-backed endpoints (All Reviews, custom queues, badge counts,
    ``requestedBy`` listings) raise this typed error when the search store
    cannot serve the query — there is no DynamoDB fallback path. The
    ``register_exception_handlers`` mapping renders it as a 503 the UI treats as
    a search-unavailable state.
    """

    def __init__(self, message: str = "The review search projection is unavailable") -> None:
        super().__init__(message, error_code="SEARCH_UNAVAILABLE", status_code=503)
