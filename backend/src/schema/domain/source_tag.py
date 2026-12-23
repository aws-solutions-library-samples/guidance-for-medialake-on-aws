"""The ``source_tag`` of a block's use of a field: ``<standard>:<path>``.

``standard`` names the extractor whose raw tags fill the field (``mediainfo``, ``exif``) and
``path`` is the dotted path the raw-tag flattener produces for one tag (list positions are
path segments). The worker that stores a file's raw tags reads the same path out of the nested
payload, so the grammar here and there is one grammar.
"""

from __future__ import annotations

import re

from domain.errors import SourceTagError

#: ``standard``: lowercase, starts with a letter, at most 32 characters.
STANDARD_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
#: ``path``: dotted segments of letters, digits, ``_`` and ``-``; no empty segment.
_SEGMENT = r"[A-Za-z0-9_\-]+"
PATH_PATTERN = re.compile(rf"^{_SEGMENT}(?:\.{_SEGMENT})*$")
MAX_PATH_LENGTH = 256

#: The only scope that holds per-file values.
PER_FILE_SCOPE = "representation"


def parse_source_tag(tag: str) -> tuple[str, str]:
    """Split a tag into ``(standard, path)``.

    Raises:
        SourceTagError: the tag has no ``:``, a bad standard, or a bad or over-long path.
    """
    standard, separator, path = tag.partition(":")
    if not separator or not STANDARD_PATTERN.match(standard):
        raise SourceTagError(
            f"Source tag {tag!r} must be '<standard>:<path>' with a lowercase standard "
            "of at most 32 characters (SCHEMA-076)."
        )
    if len(path) > MAX_PATH_LENGTH or not PATH_PATTERN.match(path):
        raise SourceTagError(
            f"Source tag {tag!r} has a bad path: dotted segments of letters, digits, '_' and "
            f"'-', at most {MAX_PATH_LENGTH} characters (SCHEMA-076)."
        )
    return standard, path


def validate_source_tag(tag: str | None, *, scope: str) -> None:
    """Refuse a malformed tag, and a tag on a block that is not per-file.

    ``None`` (no tag) is always valid.
    """
    if tag is None:
        return
    parse_source_tag(tag)
    if scope != PER_FILE_SCOPE:
        raise SourceTagError(
            f"Source tag {tag!r} sits on a block of scope {scope!r}. Only a block of scope "
            f"'{PER_FILE_SCOPE}' is filled from raw tags (SCHEMA-076)."
        )
