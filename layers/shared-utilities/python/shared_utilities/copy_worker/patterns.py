"""The S3 connector's key-filter rules, over an object's name.

An object is copied when its name matches an include pattern (or include is empty) and
matches no exclude pattern: exclusion wins. A pattern without ``*``, ``?`` or ``[`` is a
name prefix; one with them is a full ``fnmatch`` match. Case counts on every platform, as
it does for S3 keys. Blank patterns are dropped: an empty pattern is a zero-length prefix
that matches everything, so one stray blank row would include or exclude every object.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Mapping
from typing import Any

_GLOB_CHARS = ("*", "?", "[")


def _pattern_matches(name: str, pattern: str) -> bool:
    if any(ch in pattern for ch in _GLOB_CHARS):
        return fnmatch.fnmatchcase(name, pattern)
    return name.startswith(pattern)


def _patterns(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [p for p in value if isinstance(p, str) and p.strip()]


def matches_filter(name: str, name_filter: Mapping[str, Any] | None) -> bool:
    """Whether ``name`` passes ``{"include": [...], "exclude": [...]}`` (absent: everything)."""
    if not name_filter:
        return True
    if any(_pattern_matches(name, p) for p in _patterns(name_filter.get("exclude"))):
        return False
    include = _patterns(name_filter.get("include"))
    return not include or any(_pattern_matches(name, p) for p in include)
