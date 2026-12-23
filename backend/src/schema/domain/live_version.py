"""Which version of a block is live: the one answer every reader shares.

A block's published rows are ``MAJOR.MINOR.PATCH``. Inside a major only the newest row is
live; older rows are ``superseded`` history. A major is live while its newest row is
``active`` or ``deprecated``. The newest live major is the highest ``active`` major, else
the highest ``deprecated`` one.

Pure functions over rows or over ``(major, status)`` pairs, so the config route, the
entities projection, the capability builder and the compiler cannot drift apart.
"""

from __future__ import annotations

from collections.abc import Iterable

from domain.records import BlockVersion
from domain.vocabulary import VersionStatus

from shared_utilities.block_versions import newest_live_major

__all__ = ["live_major", "live_row_of_major", "live_version", "parse_version_path"]

_LIVE = (VersionStatus.ACTIVE, VersionStatus.DEPRECATED)


def _newest_per_major(versions: Iterable[BlockVersion]) -> dict[int, BlockVersion]:
    newest: dict[int, BlockVersion] = {}
    for version in versions:
        if version.status is VersionStatus.DRAFT:
            continue
        held = newest.get(version.major)
        if held is None or (version.minor, version.patch) > (held.minor, held.patch):
            newest[version.major] = version
    return newest


def live_row_of_major(versions: Iterable[BlockVersion], major: int) -> BlockVersion | None:
    """The newest row of ``major`` when it is live, else ``None``."""
    row = _newest_per_major(versions).get(major)
    return row if row is not None and row.status in _LIVE else None


def live_version(versions: Iterable[BlockVersion], major: int | None = None) -> BlockVersion | None:
    """The live row of ``major``; without one, the live row of the newest live major.

    ``None`` when the block has no live major (nothing published, or all archived).
    """
    rows = list(versions)
    if major is not None:
        return live_row_of_major(rows, major)
    newest = _newest_per_major(rows)
    for status in _LIVE:
        candidates = [row for row in newest.values() if row.status is status]
        if candidates:
            return max(candidates, key=lambda row: row.major)
    return None


def live_major(statuses: Iterable[tuple[int, str]]) -> int | None:
    """The newest live major from ``(major, status)`` pairs, one pair per major.

    The shared rule (``shared_utilities.block_versions``), so the entities type catalog and
    this service agree.
    """
    return newest_live_major(statuses)


def parse_version_path(raw: str) -> tuple[int, int | None, int | None]:
    """``"2"`` -> ``(2, None, None)``; ``"2.1.0"`` -> ``(2, 1, 0)``.

    A route that names a version accepts a major (the live row of that major) or a full
    ``MAJOR.MINOR.PATCH`` (that exact row). Anything else is refused.

    Raises:
        ValueError: ``raw`` is neither shape.
    """
    parts = raw.split(".")
    if len(parts) not in (1, 3) or not all(p.isascii() and p.isdigit() for p in parts):
        raise ValueError(raw)
    numbers = [int(p) for p in parts]
    if numbers[0] < 1:
        raise ValueError(raw)
    if len(numbers) == 1:
        return (numbers[0], None, None)
    return (numbers[0], numbers[1], numbers[2])
