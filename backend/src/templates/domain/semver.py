r"""SemVer parsing, range resolution, and ordering — pure Python, no AWS imports.

Template manifests use the core ``MAJOR.MINOR.PATCH`` grammar
(``^\d+\.\d+\.\d+$``). Authors declare version *ranges* in source manifests;
publishing resolves each range to one exact version against the published
candidate set (highest satisfying wins). Supported range syntax:

* exact: ``1.2.3``
* caret: ``^1.2.3`` (compatible-with; ``^0.2.3`` -> ``>=0.2.3 <0.3.0``)
* tilde: ``~1.2.3`` (``>=1.2.3 <1.3.0``)
* comparators: ``>=`` ``>`` ``<=`` ``<`` ``=`` with full or partial operands
* AND ranges: space- or comma-separated (``>=3 <4`` -> ``>=3.0.0`` AND ``<4.0.0``)
* wildcard: ``*`` (or empty) matches any version

An unresolvable range raises :class:`~domain.errors.UnresolvableRangeError`
(``TEMPLATE-007``); malformed version text raises
:class:`~domain.errors.InvalidManifestError` (``TEMPLATE-004``).

"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from domain.errors import InvalidManifestError, UnresolvableRangeError

__all__ = ["Version", "padded_semver", "parse_range", "resolve_range", "satisfies"]

_CORE_RE = re.compile(r"^\s*(\d+)\.(\d+)\.(\d+)\s*$")
_COMPARATOR_RE = re.compile(r"^(>=|<=|>|<|=)\s*(.+)$")
_PAD_WIDTH = 5  # zero-pad width per component (supports up to 99999)


@dataclass(frozen=True, order=True)
class Version:
    """An immutable, comparable core semantic version (``major.minor.patch``)."""

    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, text: str) -> Version:
        """Parse a strict ``MAJOR.MINOR.PATCH`` string."""
        match = _CORE_RE.match(text)
        if not match:
            raise InvalidManifestError(f"invalid semantic version: {text!r}")
        return cls(int(match.group(1)), int(match.group(2)), int(match.group(3)))

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


@dataclass(frozen=True)
class _Comparator:
    """A single comparator: an operator applied to a (possibly partial) version."""

    op: str
    version: Version

    def satisfied_by(self, candidate: Version) -> bool:
        if self.op == ">=":
            return candidate >= self.version
        if self.op == ">":
            return candidate > self.version
        if self.op == "<=":
            return candidate <= self.version
        if self.op == "<":
            return candidate < self.version
        return candidate == self.version  # "="


def _parse_operand(text: str) -> tuple[Version, int]:
    """Parse a (possibly partial) version operand → ``(version, component_count)``.

    ``"3"`` -> ``(3.0.0, 1)``; ``"1.2"`` -> ``(1.2.0, 2)``; ``"1.2.3"`` -> ``(1.2.3, 3)``.
    """
    parts = text.strip().split(".")
    if not (1 <= len(parts) <= 3) or not all(p.isdigit() for p in parts):
        raise InvalidManifestError(f"invalid version operand: {text!r}")
    count = len(parts)
    nums = [int(p) for p in parts] + [0] * (3 - count)
    return Version(nums[0], nums[1], nums[2]), count


def _caret_upper(v: Version) -> Version:
    """Exclusive upper bound for ``^v`` (npm caret semantics)."""
    if v.major > 0:
        return Version(v.major + 1, 0, 0)
    if v.minor > 0:
        return Version(0, v.minor + 1, 0)
    return Version(0, 0, v.patch + 1)


def _tilde_upper(v: Version, count: int) -> Version:
    """Exclusive upper bound for ``~v`` (locks the most-specific declared component)."""
    if count == 1:
        return Version(v.major + 1, 0, 0)
    return Version(v.major, v.minor + 1, 0)


def _parse_clause(token: str) -> list[_Comparator]:
    """Parse one whitespace-delimited range token into comparators (empty == any)."""
    token = token.strip()
    if token in ("", "*", "x", "X"):
        return []
    if token.startswith("^"):
        version, _ = _parse_operand(token[1:])
        return [_Comparator(">=", version), _Comparator("<", _caret_upper(version))]
    if token.startswith("~"):
        version, count = _parse_operand(token[1:])
        return [_Comparator(">=", version), _Comparator("<", _tilde_upper(version, count))]
    match = _COMPARATOR_RE.match(token)
    if match:
        version, _ = _parse_operand(match.group(2))
        return [_Comparator(match.group(1), version)]
    version, _ = _parse_operand(token)
    return [_Comparator("=", version)]


def parse_range(version_range: str) -> list[_Comparator]:
    """Parse a range string into a conjunction of comparators (empty list == match all)."""
    if version_range is None:
        raise InvalidManifestError("version range is required")
    comparators: list[_Comparator] = []
    for token in version_range.replace(",", " ").split():
        comparators.extend(_parse_clause(token))
    return comparators


def satisfies(version_range: str, version: str) -> bool:
    """Return True iff ``version`` satisfies every comparator in ``version_range``."""
    candidate = Version.parse(version)
    return all(comparator.satisfied_by(candidate) for comparator in parse_range(version_range))


def resolve_range(version_range: str, candidates: Iterable[str]) -> str:
    """Resolve a range to the highest candidate version that satisfies it.

    Raises:
        UnresolvableRangeError: (``TEMPLATE-007``) when no candidate satisfies the range.
        InvalidManifestError: (``TEMPLATE-004``) when the range or a candidate is malformed.
    """
    comparators = parse_range(version_range)
    satisfying: list[Version] = []
    for candidate in candidates:
        version = Version.parse(candidate)
        if all(comparator.satisfied_by(version) for comparator in comparators):
            satisfying.append(version)
    if not satisfying:
        raise UnresolvableRangeError(f"no published version satisfies range {version_range!r}")
    return str(max(satisfying))


def padded_semver(version: str) -> str:
    """Zero-pad each component so lexical sort equals semantic sort.

    ``"1.2.4" -> "00001.00002.00004"``.
    """
    v = Version.parse(version)
    return f"{v.major:0{_PAD_WIDTH}d}.{v.minor:0{_PAD_WIDTH}d}.{v.patch:0{_PAD_WIDTH}d}"
