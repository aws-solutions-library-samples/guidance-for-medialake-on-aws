"""Resolve node version ranges against the catalog at pipeline create.

Principle: *freeze at publish what publish can enumerate; resolve at import what is
per-deployment.* A shipped template's node dependency is a **range**
(``~1.2.0``); the concrete version is chosen here, against the catalog of the
deployment the pipeline is being created in, and written onto the node as its
pin. From then on the pipeline is frozen — except that a later **patch** of the
same node may be adopted automatically, which is why the range is recorded
next to the pin rather than discarded.

Range grammar (the subset the templates service's ``semver.py`` also speaks):

    1.2.3         exactly 1.2.3
    ~1.2.3        >=1.2.3 <1.3.0   (patches)
    ^1.2.3        >=1.2.3 <2.0.0   (minors + patches; ^0.x pins the minor)
    >=1.2.3 <1.4  space-separated comparators, AND-ed

Uniformity: one resolution per ``node_type`` per pipeline — all instances of a
type share a pin, so ``PIPE_MIXED_NODE_VERSIONS`` cannot be produced by
resolution. Two instances of one type that declare *different* ranges are refused
here (``MixedRangeError``) rather than silently intersected.

Pure Python; no AWS.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

__all__ = [
    "MixedRangeError",
    "UnresolvableNodeRangeError",
    "Version",
    "default_range_for",
    "is_patch_within",
    "parse_version",
    "resolve_node_ranges",
    "satisfies",
    "validate_range",
]

_VERSION_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)
_CLAUSE_RE = re.compile(r"^(>=|<=|>|<|=|~|\^)?\s*(\d+)(?:\.(\d+|x|\*))?(?:\.(\d+|x|\*))?$")


@dataclass(frozen=True, order=True)
class Version:
    major: int
    minor: int
    patch: int

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


def parse_version(text: str) -> Version:
    m = _VERSION_RE.match(text.strip())
    if not m:
        raise ValueError(f"not a semantic version: {text!r}")
    return Version(int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _is_version(text: str) -> bool:
    """Whether ``text`` parses — a catalog row this grammar cannot read is not a candidate."""
    return bool(_VERSION_RE.match(text.strip()))


def _bump_minor(v: Version) -> Version:
    return Version(v.major, v.minor + 1, 0)


def _bump_major(v: Version) -> Version:
    return Version(v.major + 1, 0, 0)


def _clause(token: str) -> list[tuple[str, Version]]:
    """One clause → comparators ``(op, version)`` with op in {>=, <, <=, >, ==}."""
    m = _CLAUSE_RE.match(token.strip())
    if not m:
        raise ValueError(f"malformed version range clause: {token!r}")
    op, major, minor, patch = m.groups()
    wild_minor = minor in (None, "x", "*")
    wild_patch = patch in (None, "x", "*")
    base = Version(int(major), 0 if wild_minor else int(minor), 0 if wild_patch else int(patch))
    if op in (None, "", "="):
        if wild_minor:
            return [(">=", base), ("<", _bump_major(base))]
        if wild_patch:
            return [(">=", base), ("<", _bump_minor(base))]
        return [("==", base)]
    if op == "~":
        return [(">=", base), ("<", _bump_minor(base))]
    if op == "^":
        if base.major > 0:
            return [(">=", base), ("<", _bump_major(base))]
        if base.minor > 0 or wild_patch:
            return [(">=", base), ("<", _bump_minor(base))]
        return [("==", base)]
    return [(op, base)]


def _comparators(version_range: str) -> list[tuple[str, Version]]:
    tokens = version_range.replace(",", " ").split()
    if not tokens:
        raise ValueError("empty version range")
    out: list[tuple[str, Version]] = []
    for t in tokens:
        out.extend(_clause(t))
    return out


def _holds(op: str, v: Version, bound: Version) -> bool:
    return {
        ">=": v >= bound,
        ">": v > bound,
        "<=": v <= bound,
        "<": v < bound,
        "==": v == bound,
    }[op]


def validate_range(version_range: str) -> None:
    """Raise ``ValueError`` unless ``version_range`` is in the grammar above."""
    _comparators(version_range)


def satisfies(version_range: str, version: str) -> bool:
    v = parse_version(version)
    return all(_holds(op, v, bound) for op, bound in _comparators(version_range))


def default_range_for(version: str) -> str:
    """The contract's default: patch-only (``~x.y.z``) around a concrete version."""
    v = parse_version(version)
    return f"~{v}"


def is_patch_within(version_range: str, current: str, candidate: str) -> bool:
    """Whether ``candidate`` is a newer *patch* of ``current`` admitted by ``version_range``."""
    cur, cand = parse_version(current), parse_version(candidate)
    return (
        cand.major == cur.major
        and cand.minor == cur.minor
        and cand.patch > cur.patch
        and satisfies(version_range, candidate)
    )


class UnresolvableNodeRangeError(ValueError):
    """No catalog version of ``node_type`` satisfies ``version_range``."""

    def __init__(self, node_type: str, version_range: str, available: Iterable[str]) -> None:
        self.node_type = node_type
        self.version_range = version_range
        self.available = sorted(available, key=parse_version)
        shown = ", ".join(self.available) or "none"
        super().__init__(
            f"no version of node {node_type!r} in this deployment's catalog satisfies "
            f"{version_range!r} (available: {shown})"
        )


class MixedRangeError(ValueError):
    """Two instances of one node type declare different ranges."""

    def __init__(self, node_type: str, ranges: Iterable[str]) -> None:
        self.node_type = node_type
        self.ranges = sorted(set(ranges))
        super().__init__(
            f"node type {node_type!r} is declared with {len(self.ranges)} different version ranges "
            f"{self.ranges}; a pipeline resolves one version per node type"
        )


def resolve_node_ranges(
    ranges_by_type: Mapping[str, Iterable[str]],
    catalog_versions: Mapping[str, Iterable[str]],
) -> dict[str, str]:
    """Pick one concrete version per node type: the highest catalog version in range.

    Args:
        ranges_by_type: ``node_type → every range declared on that type's instances``.
        catalog_versions: ``node_type → versions the deployment's catalog has``.

    Raises:
        MixedRangeError: a type declares more than one distinct range.
        UnresolvableNodeRangeError: nothing in the catalog satisfies the range.
    """
    resolved: dict[str, str] = {}
    for node_type, ranges in sorted(ranges_by_type.items()):
        distinct = sorted(set(ranges))
        if len(distinct) != 1:
            raise MixedRangeError(node_type, distinct)
        version_range = distinct[0]
        available = [v for v in catalog_versions.get(node_type, ()) if _is_version(v)]
        matching = [v for v in available if satisfies(version_range, v)]
        if not matching:
            raise UnresolvableNodeRangeError(node_type, version_range, available)
        resolved[node_type] = str(max(parse_version(v) for v in matching))
    return resolved
