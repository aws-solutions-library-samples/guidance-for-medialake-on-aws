"""Pipeline tag validation and normalization — pure Python, no AWS imports.

Tags are the admin-facing grouping
handle that permission sets can grant against, so their shape is a
bounded, normalized contract:

* at most :data:`MAX_TAGS_PER_PIPELINE` tags per pipeline;
* each tag is 1–:data:`MAX_TAG_LENGTH` characters, lowercase alphanumeric plus
  hyphens (no leading/trailing hyphen);
* tags are normalized to lowercase on write and de-duplicated
  (order-preserving) so ``Prod`` and ``prod`` can never diverge as two grant
  targets.

Tags are **tenant-scoped values**, not entities: deleting a tag from a
pipeline never touches permission sets that reference the tag value — a grant
on a tag simply stops matching that pipeline.

**normalized, tenant-scoped tags)**
"""

from __future__ import annotations

import re
from typing import Final

__all__ = [
    "MAX_TAGS_PER_PIPELINE",
    "MAX_TAG_LENGTH",
    "TagValidationError",
    "normalize_tags",
]

#: Upper bound on how many tags a single pipeline may carry.
MAX_TAGS_PER_PIPELINE: Final[int] = 20

#: Upper bound on a single tag's length (after normalization).
MAX_TAG_LENGTH: Final[int] = 64

# Lowercase alphanumeric + hyphens; must start and end with an alphanumeric
# so grants never target a bare/hanging hyphen form.
_TAG_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")


class TagValidationError(ValueError):
    """Raised when a tag list violates the bounded tag contract."""


def normalize_tags(tags: list[str]) -> list[str]:
    """Normalize and validate a pipeline tag list.

    Lowercases and strips each tag, drops duplicates (keeping first
    occurrence order), and enforces the bounded contract.

    Args:
        tags: Raw caller-supplied tag values.

    Returns:
        The normalized, de-duplicated tag list.

    Raises:
        TagValidationError: On too many tags, an empty/overlong tag, or a tag
            containing characters outside lowercase alphanumeric + hyphens.
    """
    normalized: list[str] = []
    seen: set[str] = set()

    for raw in tags:
        tag = raw.strip().lower()
        if not tag:
            raise TagValidationError("Tags must not be empty")
        if len(tag) > MAX_TAG_LENGTH:
            raise TagValidationError(
                f"Tag {tag[:24]!r}… exceeds the {MAX_TAG_LENGTH}-character limit"
            )
        if not _TAG_PATTERN.match(tag):
            raise TagValidationError(
                f"Tag {tag!r} is invalid: use lowercase letters, digits, and "
                f"hyphens (no leading/trailing hyphen)"
            )
        if tag in seen:
            continue
        seen.add(tag)
        normalized.append(tag)

    if len(normalized) > MAX_TAGS_PER_PIPELINE:
        raise TagValidationError(
            f"A pipeline may carry at most {MAX_TAGS_PER_PIPELINE} tags (got {len(normalized)})"
        )

    return normalized
