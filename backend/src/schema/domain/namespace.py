"""The namespace write-mode consistency rule.

The legacy NAMESPACE registry record, its scope/grain helpers, binding merges and
the write-mode ``gate()`` contract were deleted with the legacy schema model. The one rule that survives is checked by the block
configuration route.

"""

from __future__ import annotations

from domain.errors import SchemaValidationError

__all__ = ["assert_versioning_writemode_consistent"]


def assert_versioning_writemode_consistent(
    versioning_enabled: bool,
    write_mode: str | None,
) -> None:
    """Reject the contradictory ``versioningEnabled=false`` + ``writeMode=review``.

    A non-versioned namespace has no candidate slot, so a ``review`` write mode
    (which parks every write as a candidate awaiting promotion) can never be
    satisfied — the combination is a configuration contradiction. Raises
    :class:`SchemaValidationError` (SCHEMA-026) when both hold.
    """
    if versioning_enabled is False and write_mode == "review":
        raise SchemaValidationError(
            "versioningEnabled=false is contradictory with writeMode=review: a "
            "non-versioned namespace has no candidate slot to hold a review. "
            "Enable versioning or choose writeMode=direct.",
            error_code="SCHEMA-026",
        )
