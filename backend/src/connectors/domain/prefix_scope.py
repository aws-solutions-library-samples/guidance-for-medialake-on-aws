"""Pure key-filter scope — whether an S3 key is ingested by a connector.

Mirrors the worker's ``matches_prefix_filter``
(`extensions/connectors/s3/{ver}/src/prefix_filter.py`), which is the authority at
ingestion time; this is the read-only mirror used for the Explorer's per-object
registration status, so the status shown always agrees with what the worker does.

The filter is S3 4.0.0's ``prefixFilter`` setting: an object is ingested when its key
matches an ``include`` pattern (or ``include`` is empty) and no ``exclude`` pattern —
exclusion wins. A pattern without glob metacharacters is a key PREFIX (``media/``
covers its subtree); one with ``*``, ``?`` or ``[`` keeps case-sensitive fnmatch
semantics. Blank patterns are ignored, so one stray blank row cannot include or
exclude the whole bucket.
"""

import fnmatch
from typing import Any

_GLOB_CHARS = ("*", "?", "[")


def _pattern_matches(key: str, pattern: str) -> bool:
    if any(ch in pattern for ch in _GLOB_CHARS):
        return fnmatch.fnmatchcase(key, pattern)
    return key.startswith(pattern)


def _patterns(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [p for p in value if isinstance(p, str) and p.strip()]


def matches_prefix_filter(key: str, prefix_filter: dict[str, Any] | None) -> bool:
    """True if ``key`` would be ingested under ``prefix_filter`` (``{include, exclude}``)."""
    if not prefix_filter:
        return True
    if any(_pattern_matches(key, p) for p in _patterns(prefix_filter.get("exclude"))):
        return False
    include = _patterns(prefix_filter.get("include"))
    return not include or any(_pattern_matches(key, p) for p in include)


def _normalized_prefix(prefix: str) -> str:
    """``media`` and ``/media/`` compare as ``media/``; an empty prefix is the root."""
    trimmed = (prefix or "").strip().lstrip("/")
    if not trimmed:
        return ""
    return trimmed if trimmed.endswith("/") else f"{trimmed}/"


def prefixes_overlap(a: str, b: str) -> bool:
    """Whether two connector prefixes on one bucket watch any key in common.

    One is a prefix of the other — and the root (an empty prefix) overlaps every prefix.
    """
    na, nb = _normalized_prefix(a), _normalized_prefix(b)
    if not na or not nb:
        return True
    return na.startswith(nb) or nb.startswith(na)
