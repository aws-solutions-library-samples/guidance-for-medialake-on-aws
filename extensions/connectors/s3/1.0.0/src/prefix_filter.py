"""Key filter for selective ingestion: two pattern lists, ``include`` and ``exclude``.

An object is ingested when its key matches an ``include`` pattern (or ``include`` is
empty) and matches no ``exclude`` pattern — exclusion wins.

"""

import fnmatch
import logging
from typing import Any

logger = logging.getLogger(__name__)

_GLOB_CHARS = ("*", "?", "[")


def _pattern_matches(key: str, pattern: str) -> bool:
    """Match one pattern against a key.

    A pattern WITHOUT glob metacharacters is an S3 key PREFIX — the contract is
    "prefix allow/deny lists", so a user-entered ``media/`` must match every object under
    it. ``fnmatch`` alone is a FULL-match (``media/`` matched nothing — every object under
    an allowed prefix was silently skipped). A pattern WITH glob chars keeps full fnmatch
    semantics (``raw/*``, ``*.tmp``).
    """
    if any(ch in pattern for ch in _GLOB_CHARS):
        # fnmatchcase, not fnmatch: fnmatch normalises case using the *host* OS rules,
        # so ``*.JPG`` would match ``a.jpg`` on macOS/Windows but not on Lambda's Linux.
        # S3 keys are case-sensitive, so the match must be too — on every platform.
        return fnmatch.fnmatchcase(key, pattern)
    return key.startswith(pattern)


def _patterns(value: Any) -> list[str]:
    """The usable patterns of one list.

    Blank entries are dropped: an empty pattern is a zero-length prefix that matches
    every key, so one stray blank row in a form would include — or exclude — the
    whole bucket.
    """
    if not isinstance(value, list):
        return []
    return [p for p in value if isinstance(p, str) and p.strip()]


def matches_prefix_filter(key: str, prefix_filter: dict[str, Any] | None) -> bool:
    """Whether an S3 key should be ingested under the connector's key filter.

    Args:
        key: S3 object key
        prefix_filter: ``{"include": [...], "exclude": [...]}``; absent means everything

    Returns:
        True if the key should be ingested, False if it should be skipped
    """
    if not prefix_filter:
        return True

    for pattern in _patterns(prefix_filter.get("exclude")):
        if _pattern_matches(key, pattern):
            logger.debug("Key excluded by pattern", extra={"key": key, "pattern": pattern})
            return False

    include = _patterns(prefix_filter.get("include"))
    if not include:
        return True
    if any(_pattern_matches(key, pattern) for pattern in include):
        return True
    logger.debug("Key matches no include pattern", extra={"key": key})
    return False
