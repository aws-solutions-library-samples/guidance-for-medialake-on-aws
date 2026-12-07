"""Named errors for entity writes.

Raised by ``infra.entity_writes`` and rendered by the shared ``MediaLakeError``
handler, so every route reports the same code for the same condition.
"""

from __future__ import annotations

from typing import Any, Final

from shared_utilities.exceptions import MediaLakeError

NOT_FOUND: Final[str] = "NOT_FOUND"
ENTITY_TRASHED: Final[str] = "ENTITY_TRASHED"
ENTITY_PURGING: Final[str] = "ENTITY_PURGING"
ENTITY_MERGED: Final[str] = "ENTITY_MERGED"
VERSION_CONFLICT: Final[str] = "VERSION_CONFLICT"
ENTITY_TOO_LARGE: Final[str] = "ENTITY_TOO_LARGE"
CONFLICT_RETRY: Final[str] = "CONFLICT_RETRY"
TRANSACTION_TOO_LARGE: Final[str] = "TRANSACTION_TOO_LARGE"
NOT_IN_TRASH: Final[str] = "NOT_IN_TRASH"
ENTITY_TYPE_UNAVAILABLE: Final[str] = "ENTITY_TYPE_UNAVAILABLE"
TRASH_CHANGED: Final[str] = "TRASH_CHANGED"
ACTIVITY_UNAVAILABLE: Final[str] = "ACTIVITY_UNAVAILABLE"

# Batch outcomes. Reported per operation in a 200 batch response, never
# raised as HTTP errors.
EXPECTED_VERSION_REQUIRED: Final[str] = "EXPECTED_VERSION_REQUIRED"
IDEMPOTENCY_MISMATCH: Final[str] = "IDEMPOTENCY_MISMATCH"
DEPENDENCY_FAILED: Final[str] = "DEPENDENCY_FAILED"
NOT_ATTEMPTED: Final[str] = "NOT_ATTEMPTED"

_STATUS: Final[dict[str, int]] = {
    NOT_FOUND: 404,
    ENTITY_TRASHED: 409,
    ENTITY_PURGING: 409,
    ENTITY_MERGED: 409,
    VERSION_CONFLICT: 409,
    ENTITY_TOO_LARGE: 413,
    CONFLICT_RETRY: 503,
    TRANSACTION_TOO_LARGE: 413,
    NOT_IN_TRASH: 409,
    ENTITY_TYPE_UNAVAILABLE: 409,
    TRASH_CHANGED: 409,
    ACTIVITY_UNAVAILABLE: 503,
    # Per-operation batch outcomes (never an HTTP status of their own; a route that
    # raises one of these reports a 409, and EXPECTED_VERSION_REQUIRED a 400).
    EXPECTED_VERSION_REQUIRED: 400,
    IDEMPOTENCY_MISMATCH: 409,
    DEPENDENCY_FAILED: 409,
    NOT_ATTEMPTED: 409,
}

_MESSAGES: Final[dict[str, str]] = {
    NOT_FOUND: "entity '{entity_id}' not found",
    ENTITY_TRASHED: "entity '{entity_id}' is in Trash; restore it first",
    ENTITY_PURGING: "entity '{entity_id}' is being permanently deleted",
    ENTITY_MERGED: "entity '{entity_id}' was merged; write to its surviving entity instead",
    VERSION_CONFLICT: "entity '{entity_id}' changed since it was read; re-read and retry",
    ENTITY_TOO_LARGE: "entity '{entity_id}' would exceed a size limit",
    CONFLICT_RETRY: "too many concurrent writes to entity '{entity_id}'; retry shortly",
    TRANSACTION_TOO_LARGE: "the write for entity '{entity_id}' exceeds transaction limits",
    NOT_IN_TRASH: "entity '{entity_id}' is not in Trash",
    ENTITY_TYPE_UNAVAILABLE: "entity '{entity_id}' cannot be restored: its entity type is unavailable",
    TRASH_CHANGED: "Trash changed since the preview; preview again",
    ACTIVITY_UNAVAILABLE: "entity Activity is temporarily unavailable",
}


_LIMIT_CAUSES: Final[dict[str, str]] = {
    "metadata_version": "the 256 KB metadata version limit",
    "metadata_namespaces": "the limit of 32 metadata namespaces",
}


class EntityWriteError(MediaLakeError):
    """A write refused for a named reason; ``code`` is one of the constants above."""

    def __init__(self, code: str, entity_id: str, *, details: dict[str, Any] | None = None):
        self.code = code
        self.entity_id = entity_id
        message = _MESSAGES.get(code, "entity write refused").format(entity_id=entity_id)
        if code == ENTITY_TOO_LARGE and details and details.get("limit") in _LIMIT_CAUSES:
            message = f"entity '{entity_id}' would exceed {_LIMIT_CAUSES[details['limit']]}"
        super().__init__(
            message,
            error_code=code,
            status_code=_STATUS.get(code, 409),
            details={"entityId": entity_id, **(details or {})},
        )

    @property
    def retryable(self) -> bool:
        return self.code == CONFLICT_RETRY


class ConditionFailed(Exception):  # noqa: N818 - signal, not an error report
    """A caller-labelled condition (not a lifecycle check) cancelled the write.

    ``label`` is the tag the caller attached to the item, so it can react — for
    example treating an existing relationship as convergence.
    """

    def __init__(self, label: str):
        super().__init__(label)
        self.label = label
