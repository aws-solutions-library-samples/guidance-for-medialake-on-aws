"""Collections domain errors.

The shared ``ValidationError`` / ``ConflictError`` helpers hard-code their
``error_code`` (``VALIDATION_ERROR`` / ``CONFLICT``), but the Collections error
catalog defines finer-grained codes (``NAME_CONFLICT``, ``HIERARCHY_CYCLE``,
``MAX_DEPTH_EXCEEDED``, ...). These subclasses of :class:`MediaLakeError` carry
the catalog code while keeping the correct HTTP status, so
``register_exception_handlers`` renders them consistently.
"""

from typing import Any

from shared_utilities.exceptions import MediaLakeError


class CollectionValidationError(MediaLakeError):
    """A 400 with a catalog-specific error code."""

    def __init__(
        self,
        message: str,
        error_code: str = "VALIDATION_ERROR",
        field: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            error_code=error_code,
            status_code=400,
            field=field,
            details=details,
        )


class CollectionNotFoundError(MediaLakeError):
    """The collection does not exist (or is not visible to this tenant)."""

    def __init__(self, message: str = "Collection not found") -> None:
        super().__init__(message, error_code="COLLECTION_NOT_FOUND", status_code=404)


class CollectionTypeNotFoundError(MediaLakeError):
    """The referenced collection type does not exist."""

    def __init__(self, message: str = "Invalid collection type") -> None:
        super().__init__(message, error_code="COLLECTION_TYPE_NOT_FOUND", status_code=404)


class NameConflictError(MediaLakeError):
    """A sibling collection already uses this name."""

    def __init__(self, message: str = "Name already exists in parent") -> None:
        super().__init__(message, error_code="NAME_CONFLICT", status_code=409)


class CollectionIdConflictError(MediaLakeError):
    """A collection already exists with this id.

    Distinct from ``NAME_CONFLICT``: the name is fine, the *identifier* collided
    (a generated-id collision or a replayed create), so telling the client to
    rename would be misleading advice.
    """

    def __init__(self, message: str = "Collection already exists") -> None:
        super().__init__(message, error_code="COLLECTION_ID_CONFLICT", status_code=409)


class HierarchyCycleError(MediaLakeError):
    """The requested move would create a cycle."""

    def __init__(self, message: str = "Would create circular hierarchy") -> None:
        super().__init__(message, error_code="HIERARCHY_CYCLE", status_code=409)


class MaxDepthExceededError(MediaLakeError):
    """The requested placement exceeds the nesting limit."""

    def __init__(self, message: str = "Exceeds nesting limit") -> None:
        super().__init__(message, error_code="MAX_DEPTH_EXCEEDED", status_code=400)


class BatchSizeExceededError(MediaLakeError):
    """Too many items in one batch operation."""

    def __init__(self, message: str = "Exceeds batch limit") -> None:
        super().__init__(message, error_code="BATCH_SIZE_EXCEEDED", status_code=400)


class AssetAlreadyInCollectionError(MediaLakeError):
    """The asset is already a member.

    Note: the *add* paths treat this as an idempotent no-op; this error exists
    for callers that explicitly opt into strict behaviour.
    """

    def __init__(self, message: str = "Asset already a member") -> None:
        super().__init__(message, error_code="ASSET_ALREADY_IN_COLLECTION", status_code=409)


class RuleEvaluationInProgressError(MediaLakeError):
    """An evaluation for this collection is already running."""

    def __init__(self, message: str = "Evaluation already running") -> None:
        super().__init__(message, error_code="RULE_EVALUATION_IN_PROGRESS", status_code=429)


class RuleNotFoundError(MediaLakeError):
    """The referenced dynamic rule does not exist on this collection."""

    def __init__(self, message: str = "Rule not found") -> None:
        super().__init__(message, error_code="RULE_NOT_FOUND", status_code=404)


class VersionConflictError(MediaLakeError):
    """An optimistic-locking check failed — the collection changed underneath.

    Distinct from ``COLLECTION_NOT_FOUND``: the resource exists, so the caller
    should re-read and retry rather than conclude it was deleted.
    """

    def __init__(self, message: str = "Collection was modified by another request") -> None:
        super().__init__(message, error_code="VERSION_CONFLICT", status_code=409)


class NotTeamMemberError(MediaLakeError):
    """The caller is not a member of the team they tried to assign/transfer to."""

    def __init__(self, message: str = "Not a member of the target team") -> None:
        super().__init__(message, error_code="NOT_TEAM_MEMBER", status_code=403)


class QuotaExceededError(MediaLakeError):
    """The owning team has reached its collection quota."""

    def __init__(self, message: str = "Team collection quota exceeded") -> None:
        super().__init__(message, error_code="QUOTA_EXCEEDED", status_code=400)


class CollectionTypeInUseError(MediaLakeError):
    """A type cannot be deleted while collections still reference it."""

    def __init__(self, message: str = "Collection type is in use") -> None:
        super().__init__(message, error_code="COLLECTION_TYPE_IN_USE", status_code=409)
