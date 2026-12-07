"""The pipeline display-name rule — the single source of truth for PIPE_004.

Standard library only, with no package-relative imports, so it can be loaded by
file path from suites that cannot import ``pipelines.domain`` (the templates
content gate, whose ``domain.*`` aliasing collides with this package's). Keep
it that way: that gate checks every shipped template's default display name
against exactly these functions.

The name is display-only. AWS resource names never use it directly — they use
a slug frozen at first deploy (``shared_utilities.resource_naming``) — so any
printable text is allowed: spaces, punctuation, accents, CJK, emoji.
"""

from __future__ import annotations

import re
import unicodedata

NAME_MIN_LENGTH = 1
NAME_MAX_LENGTH = 128

#: Unicode categories a pipeline name may not contain: control (Cc), format —
#: zero-width and bidi overrides (Cf), surrogates (Cs), private use (Co),
#: unassigned (Cn), and line/paragraph separators (Zl, Zp).
DISALLOWED_NAME_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})

_WHITESPACE_RUN = re.compile(r"\s+")


def normalize_pipeline_name(name: str) -> str:
    """Canonicalize a display name before it is validated, compared, or stored.

    NFC-normalizes (so a composed and a decomposed "é" are the same name),
    trims, and collapses internal whitespace runs — tabs and newlines included —
    to a single space. Uniqueness is checked against this form, so
    "My  Pipeline " and "My Pipeline" cannot coexist.
    """
    if not name:
        return ""
    return _WHITESPACE_RUN.sub(" ", unicodedata.normalize("NFC", name)).strip()


def pipeline_name_key(name: str) -> str:
    """The uniqueness key for a display name: normalized, then case-folded.

    Two names with the same key are the same name for uniqueness purposes —
    "My Pipeline", "my pipeline" and " MY  PIPELINE " all collide. ``casefold``
    (not ``lower``) so caseless matching holds beyond ASCII ("Straße" and
    "STRASSE" collide). Stored as the GSI2 sort key; the display name itself
    keeps the casing the user typed.
    """
    return normalize_pipeline_name(name).casefold()


def pipeline_name_errors(name: str) -> list[str]:
    """Return why ``name`` is not an acceptable pipeline name (empty = valid).

    Checked after :func:`normalize_pipeline_name`: 1–128 characters, no control
    or invisible characters, and at least one letter or digit.
    """
    name = normalize_pipeline_name(name)
    if len(name) < NAME_MIN_LENGTH or len(name) > NAME_MAX_LENGTH:
        return [
            f"Pipeline name must be {NAME_MIN_LENGTH}–{NAME_MAX_LENGTH} characters, "
            f"got {len(name)}."
        ]
    if any(unicodedata.category(ch) in DISALLOWED_NAME_CATEGORIES for ch in name):
        return ["Pipeline name must not contain control or invisible characters."]
    if not any(ch.isalnum() for ch in name):
        return ["Pipeline name must contain at least one letter or digit."]
    return []
