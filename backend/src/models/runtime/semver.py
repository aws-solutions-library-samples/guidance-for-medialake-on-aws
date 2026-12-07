"""The small semver subset driver references use.

A driver reference names a version *range*; validation resolves the highest registry
version inside it. Supported syntax, deliberately narrow so a reviewer can read every
range at a glance:

* an exact version: ``1.0.0`` (or ``=1.0.0``);
* one or more space-separated comparators, all of which must hold:
  ``>=1.0.0 <2.0.0``, ``>1.2.0``, ``<=1.4.3``.

Versions are bare ``x.y.z`` — no prerelease or build suffix, the same rule as the
extension version directories (G5). Anything else is a :class:`ValueError`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["VersionRange", "parse_range", "parse_version"]

_VERSION = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_COMPARATOR = re.compile(r"^(>=|<=|>|<|=)?(.+)$")

Version = tuple[int, int, int]


def parse_version(text: str) -> Version:
    m = _VERSION.match(text)
    if not m:
        raise ValueError(f"{text!r} is not a bare x.y.z version")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


@dataclass(frozen=True)
class VersionRange:
    """A conjunction of comparators. ``text`` is the range as written."""

    text: str
    comparators: tuple[tuple[str, Version], ...]

    def contains(self, version: str | Version) -> bool:
        v = parse_version(version) if isinstance(version, str) else version
        for op, bound in self.comparators:
            if op == "=" and v != bound:
                return False
            if op == ">=" and v < bound:
                return False
            if op == ">" and v <= bound:
                return False
            if op == "<=" and v > bound:
                return False
            if op == "<" and v >= bound:
                return False
        return True


def parse_range(text: str) -> VersionRange:
    parts = text.split()
    if not parts:
        raise ValueError("a version range cannot be empty")
    comparators: list[tuple[str, Version]] = []
    for part in parts:
        m = _COMPARATOR.match(part)
        assert m  # the pattern accepts any non-empty token
        op = m.group(1) or "="
        comparators.append((op, parse_version(m.group(2))))
    if len(comparators) > 1 and any(op == "=" for op, _ in comparators):
        raise ValueError(f"{text!r}: an exact version cannot be combined with other comparators")
    return VersionRange(text=text, comparators=tuple(comparators))
