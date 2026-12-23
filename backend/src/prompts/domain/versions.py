"""Semantic prompt versions — parsing, ordering, ranges and sort keys.

Prompt versions are ``MAJOR.MINOR.PATCH``. Callers reference a prompt by an exact
version, a **label** (resolved by the service against ``labels``) or a **range**:
``^M`` means "the newest ``M.x.y``". Ranges are deliberately that small — a
pipeline binding wants "stay on this major"; anything finer is an exact version.

The storage sort key zero-pads each component to six digits
(``000002.000010.000001``) so DynamoDB's lexical order IS semver order and the
newest version of a major is one bounded, descending query.

Pure Python, no AWS imports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from domain.errors import ContentValidationError

__all__ = [
    "BUMPS",
    "Bump",
    "SemVer",
    "bump_version",
    "compare_bumps",
    "latest_by_major",
    "max_bump",
    "newest",
    "parse_range",
    "version_key",
]

Bump = Literal["major", "minor", "patch"]
BUMPS: tuple[Bump, ...] = ("patch", "minor", "major")

_CORE_RE = re.compile(r"^\s*(\d+)\.(\d+)\.(\d+)\s*$")
_RANGE_RE = re.compile(r"^\s*\^\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?\s*$")
_PAD = 6


@dataclass(frozen=True, order=True)
class SemVer:
    """An immutable, comparable ``MAJOR.MINOR.PATCH`` version."""

    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, text: str) -> SemVer:
        match = _CORE_RE.match(str(text))
        if not match:
            raise ContentValidationError(f"Invalid semantic version {text!r}", field="version")
        return cls(int(match.group(1)), int(match.group(2)), int(match.group(3)))

    @classmethod
    def is_valid(cls, text: str) -> bool:
        return bool(_CORE_RE.match(str(text)))

    def bump(self, kind: Bump) -> SemVer:
        if kind == "major":
            return SemVer(self.major + 1, 0, 0)
        if kind == "minor":
            return SemVer(self.major, self.minor + 1, 0)
        return SemVer(self.major, self.minor, self.patch + 1)

    @property
    def key(self) -> str:
        """The zero-padded storage form; lexical order equals semver order."""
        return f"{self.major:0{_PAD}d}.{self.minor:0{_PAD}d}.{self.patch:0{_PAD}d}"

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


def version_key(version: str) -> str:
    """``"2.10.1"`` → ``"000002.000010.000001"``."""
    return SemVer.parse(version).key


def bump_version(current: str | None, kind: Bump) -> str:
    """The version after applying ``kind`` to ``current`` (``None`` → ``1.0.0``)."""
    if current is None:
        return "1.0.0"
    return str(SemVer.parse(current).bump(kind))


def compare_bumps(a: Bump, b: Bump) -> int:
    """Negative when ``a`` is smaller than ``b``, zero when equal, positive otherwise."""
    return BUMPS.index(a) - BUMPS.index(b)


def max_bump(*bumps: Bump | None) -> Bump:
    """The largest of the given bumps (``patch`` when none)."""
    best: Bump = "patch"
    for bump in bumps:
        if bump is not None and compare_bumps(bump, best) > 0:
            best = bump
    return best


def parse_range(text: str) -> int:
    """The major a caret range names: ``^2`` / ``^2.1`` / ``^2.1.0`` → ``2``.

    Only caret ranges on a major are supported; anything else is a
    ``ContentValidationError`` naming the field.
    """
    match = _RANGE_RE.match(str(text))
    if not match:
        raise ContentValidationError(
            f"Invalid version range {text!r}: use '^<major>' (for example '^2')",
            field="range",
        )
    return int(match.group(1))


def newest(versions: list[str]) -> str | None:
    """The highest of ``versions`` by semver order, or ``None`` when empty."""
    if not versions:
        return None
    return str(max(SemVer.parse(v) for v in versions))


def latest_by_major(versions: list[str]) -> dict[str, str]:
    """``{"1": "1.4.2", "2": "2.0.1"}`` — the newest version of each major.

    Keys are strings because the map is stored in DynamoDB, whose map keys are
    strings; readers compare on ``int(key)``.
    """
    best: dict[int, SemVer] = {}
    for text in versions:
        v = SemVer.parse(text)
        if v.major not in best or v > best[v.major]:
            best[v.major] = v
    return {str(major): str(v) for major, v in sorted(best.items())}
