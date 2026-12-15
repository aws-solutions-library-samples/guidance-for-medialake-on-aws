"""Collections domain errors.

The shared ``ValidationError`` / ``ConflictError`` helpers hard-code their
``error_code`` (``VALIDATION_ERROR`` / ``CONFLICT``), but the Collections error
catalog defines finer-grained codes (``NAME_CONFLICT``, ``HIERARCHY_CYCLE``,
``MAX_DEPTH_EXCEEDED``, ...). These subclasses of :class:`MediaLakeError` carry
the catalog code while keeping the correct HTTP status, so
``register_exception_handlers`` renders them consistently.
"""

from typing import Any

from domain.models import MAX_RULES_PER_COLLECTION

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


class RuleLimitExceededError(MediaLakeError):
    """A collection holds at most ``MAX_RULES_PER_COLLECTION`` rules."""

    def __init__(self) -> None:
        super().__init__(
            f"A collection may have at most {MAX_RULES_PER_COLLECTION} rules.",
            error_code="RULE_LIMIT_EXCEEDED",
            status_code=409,
            details={"limit": MAX_RULES_PER_COLLECTION},
        )


class CollectionQuotaExceededError(MediaLakeError):
    """The tenant holds as many collections as ``collections.max_per_tenant`` allows."""

    def __init__(self, limit: int) -> None:
        super().__init__(
            f"This tenant already has the most collections it may have ({limit})",
            error_code="QUOTA_EXCEEDED",
            status_code=409,
        )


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


class CollectionTypeInUseError(MediaLakeError):
    """A type cannot be deleted while collections still reference it."""

    def __init__(self, message: str = "Collection type is in use") -> None:
        super().__init__(message, error_code="COLLECTION_TYPE_IN_USE", status_code=409)


class CollectionTypeImmutableError(MediaLakeError):
    """A system type cannot be changed or deleted."""

    def __init__(self, message: str = "System collection types cannot be changed") -> None:
        super().__init__(message, error_code="COLLECTION_TYPE_IMMUTABLE", status_code=409)


class CollectionStateError(MediaLakeError):
    """The collection is not in the state the operation needs (for example, recovering one that is active)."""

    def __init__(self, message: str, error_code: str = "COLLECTION_STATE_CONFLICT") -> None:
        super().__init__(message, error_code=error_code, status_code=409)


class ItemWriteConflictError(MediaLakeError):
    """An item row kept changing under the write until its retries ran out. Safe to retry."""

    def __init__(self, message: str = "Item was modified by concurrent requests") -> None:
        super().__init__(message, error_code="ITEM_WRITE_CONFLICT", status_code=409)


class RuleConflictError(MediaLakeError):
    """A rule with this id already exists on the collection."""

    def __init__(self, message: str = "Rule already exists") -> None:
        super().__init__(message, error_code="RULE_CONFLICT", status_code=409)


class CollectionTypeConflictError(MediaLakeError):
    """A type with this id already exists."""

    def __init__(self, message: str = "Collection type already exists") -> None:
        super().__init__(message, error_code="COLLECTION_TYPE_CONFLICT", status_code=409)


class InvalidPageTokenError(MediaLakeError):
    """A page token is malformed or belongs to another query or tenant."""

    def __init__(self, message: str = "Invalid page token") -> None:
        super().__init__(message, error_code="INVALID_PAGE_TOKEN", status_code=400)


class GrantNotFoundError(MediaLakeError):
    """The grantee holds no grant on the collection."""

    def __init__(self, message: str = "Grant not found") -> None:
        super().__init__(message, error_code="GRANT_NOT_FOUND", status_code=404)


class GrantLimitExceededError(MediaLakeError):
    """A collection holds at most ``MAX_GRANTS_PER_COLLECTION`` grants."""

    def __init__(self, message: str = "Collection grant limit reached") -> None:
        super().__init__(message, error_code="GRANT_LIMIT_EXCEEDED", status_code=400)


class ActionNotFoundError(MediaLakeError):
    """The collection's type has no action with this id."""

    def __init__(self, message: str = "Action not found") -> None:
        super().__init__(message, error_code="ACTION_NOT_FOUND", status_code=404)
