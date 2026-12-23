"""Which major of a schema block is live, in the one wording every service shares.

A block's published versions are ``MAJOR.MINOR.PATCH``. Inside a major only the newest row
is live; a major is live while that row is ``active`` or ``deprecated``. The newest live
major is the highest ``active`` major, else the highest ``deprecated`` one.

The schema service answers this over its rows (``schema/domain/live_version.py``); the
entities type catalog answers it over the statuses its events projected. Both call
:func:`newest_live_major`, so "newest live" has one meaning on both sides of the bus.
"""

from __future__ import annotations

from collections.abc import Iterable

__all__ = ["LIVE_STATUSES", "format_version", "newest_live_major"]

#: The statuses whose major still resolves, in order of preference.
LIVE_STATUSES: tuple[str, ...] = ("active", "deprecated")


def newest_live_major(statuses: Iterable[tuple[int, str]]) -> int | None:
    """The newest live major from ``(major, status)`` pairs, one pair per major.

    ``None`` when no major is live (nothing published, or every major archived).
    """
    pairs = [(int(major), str(status)) for major, status in statuses]
    for wanted in LIVE_STATUSES:
        majors = [major for major, status in pairs if status == wanted]
        if majors:
            return max(majors)
    return None


def format_version(major: int, minor: int = 0, patch: int = 0) -> str:
    """``MAJOR.MINOR.PATCH`` as the wire spells it."""
    return f"{int(major)}.{int(minor)}.{int(patch)}"
