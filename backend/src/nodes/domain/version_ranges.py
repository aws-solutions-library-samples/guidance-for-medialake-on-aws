"""SemVer range satisfaction — pure Python, no AWS imports.

Presets bind to node versions via ``node_version_range``. Supported forms:

- ``*`` — any version
- exact pin: ``2.0.0``
- caret range: ``^2.0.0`` (>=2.0.0 <3.0.0; ``^0.y.z`` pins the minor)
- comparator sets: ``>=2.3.0 <3.0.0`` (space-separated ``>``, ``>=``,
  ``<``, ``<=``, ``=`` comparators, all of which must hold)

"""

from __future__ import annotations

import re

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")

_COMPARATOR_RE = re.compile(r"^(>=|<=|>|<|=)?(\d+\.\d+\.\d+)$")


def parse_semver(version: str) -> tuple[int, int, int] | None:
    """Parse ``MAJOR.MINOR.PATCH`` into a comparable tuple, or None."""
    m = _SEMVER_RE.match(version.strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _caret_upper_bound(base: tuple[int, int, int]) -> tuple[int, int, int]:
    """Exclusive upper bound for a caret range per npm semantics."""
    major, minor, _patch = base
    if major > 0:
        return (major + 1, 0, 0)
    if minor > 0:
        return (0, minor + 1, 0)
    # ^0.0.z pins the exact patch
    return (0, 0, _patch + 1)


def range_satisfies(range_expr: str, version: str) -> bool:
    """Return True iff *version* satisfies *range_expr*.

    Unparseable ranges or versions are conservative: they never match
    (except the explicit wildcard ``*`` / empty range which matches all).
    """
    expr = (range_expr or "").strip()
    ver = parse_semver(version)
    if ver is None:
        return False
    if expr in ("", "*"):
        return True

    # Caret range
    if expr.startswith("^"):
        base = parse_semver(expr[1:])
        if base is None:
            return False
        return base <= ver < _caret_upper_bound(base)

    # Exact pin
    pinned = parse_semver(expr)
    if pinned is not None:
        return ver == pinned

    # Comparator set — every comparator must hold
    parts = expr.split()
    if not parts:
        return False
    for part in parts:
        m = _COMPARATOR_RE.match(part)
        if not m:
            return False
        op = m.group(1) or "="
        bound = parse_semver(m.group(2))
        if bound is None:
            return False
        if op == ">=" and not ver >= bound:
            return False
        if op == "<=" and not ver <= bound:
            return False
        if op == ">" and not ver > bound:
            return False
        if op == "<" and not ver < bound:
            return False
        if op == "=" and ver != bound:
            return False
    return True


def next_patch_version(version: str) -> str:
    """Return the next PATCH version after *version* (``1.0.0`` → ``1.0.1``)."""
    parsed = parse_semver(version)
    if parsed is None:
        return "1.0.0"
    major, minor, patch = parsed
    return f"{major}.{minor}.{patch + 1}"
