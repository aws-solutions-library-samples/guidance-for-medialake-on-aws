"""Gathering the self-hosted models an import needs — pure Python, no AWS imports.

A model requirement can be declared in three places: on a package, on a package's
member resource, and on a resource the plan pulls in as a dependency. The import has to
act on all of them, so the planner gathers every ``(resource, range)`` pair and merges
them to **one row per model**: the Models Service installs one installation per model
for the whole deployment, so two rows for one model would be two answers to one
question.

Merging ranges is an AND. The installed version must satisfy every resource that needs
the model, so the effective range is the intersection of the declared ones. When that
intersection is empty no version can serve every resource, and the plan carries a
blocker naming the model, the ranges and the resources (``TEMPLATE-036`` on submit).

The merged range is rendered as plain comparators on full versions (``>=1.2.0 <2.0.0``)
because both range grammars read that form: this one, and the Models Service's, which
accepts neither a caret inside an AND range nor an exact version beside other
comparators. A single declared range is kept verbatim.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from domain.semver import Version, parse_range

__all__ = [
    "MergedModelRequirement",
    "combine_ranges",
    "merge_model_requirements",
]


@dataclass(frozen=True)
class _Bound:
    version: Version
    inclusive: bool


def _interval(ranges: Iterable[str]) -> tuple[_Bound | None, _Bound | None]:
    """The tightest ``[lower, upper]`` the ranges allow together (``None`` = unbounded)."""
    lower: _Bound | None = None
    upper: _Bound | None = None
    for text in ranges:
        for comparator in parse_range(text):
            op, version = comparator.op, comparator.version
            if op in (">=", ">", "="):
                bound = _Bound(version, op != ">")
                if (
                    lower is None
                    or bound.version > lower.version
                    or (bound.version == lower.version and not bound.inclusive)
                ):
                    lower = bound
            if op in ("<=", "<", "="):
                bound = _Bound(version, op != "<")
                if (
                    upper is None
                    or bound.version < upper.version
                    or (bound.version == upper.version and not bound.inclusive)
                ):
                    upper = bound
    return lower, upper


def _empty(lower: _Bound | None, upper: _Bound | None) -> bool:
    if lower is None or upper is None:
        return False
    if lower.version > upper.version:
        return True
    return lower.version == upper.version and not (lower.inclusive and upper.inclusive)


def combine_ranges(ranges: Iterable[str]) -> str | None:
    """The AND of ``ranges`` as one range, or ``None`` when no version satisfies all.

    One distinct range is returned as written. Several are rendered from their tightest
    interval: an exact version when the interval is one point, else a lower and an upper
    comparator, either of which is omitted when unbounded (``*`` when both are).
    """
    distinct = list(dict.fromkeys(r.strip() for r in ranges if r is not None))
    if len(distinct) == 1:
        return distinct[0]
    lower, upper = _interval(distinct)
    if _empty(lower, upper):
        return None
    if lower is not None and upper is not None and lower.version == upper.version:
        return str(lower.version)
    parts: list[str] = []
    if lower is not None:
        parts.append(f"{'>=' if lower.inclusive else '>'}{lower.version}")
    if upper is not None:
        parts.append(f"{'<=' if upper.inclusive else '<'}{upper.version}")
    return " ".join(parts) or "*"


@dataclass(frozen=True)
class MergedModelRequirement:
    """One model the import needs, with every range asked for and who asked."""

    model_id: str
    #: The AND of :attr:`ranges`; ``None`` when they cannot all hold.
    version_range: str | None
    #: Each distinct declared range, in first-seen order.
    ranges: tuple[str, ...]
    #: ``range -> logical ids`` that declared it (or inherited it from a package).
    declared_by: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def required_by(self) -> tuple[str, ...]:
        return tuple(sorted({lid for ids in self.declared_by.values() for lid in ids}))

    @property
    def clashes(self) -> bool:
        return self.version_range is None

    def blocker(self) -> dict[str, object]:
        """The plan blocker for a clash: the model, each range and who declared it."""
        return {
            "model_id": self.model_id,
            "reason": "ranges_conflict",
            "ranges": [
                {"version_range": r, "required_by": list(self.declared_by.get(r, ()))}
                for r in self.ranges
            ],
            "message": (
                f"model {self.model_id} is required at "
                + " and at ".join(
                    f"{r} by {', '.join(self.declared_by.get(r, ()))}" for r in self.ranges
                )
                + "; no version satisfies all of them"
            ),
        }


def merge_model_requirements(
    declarations: Iterable[tuple[str, str, str]],
) -> tuple[MergedModelRequirement, ...]:
    """Merge ``(logical id, model id, range)`` declarations to one row per model.

    Rows are sorted by model id, and ``declared_by`` lists are sorted, so the same
    declarations always produce the same plan document.
    """
    by_model: dict[str, dict[str, set[str]]] = {}
    for logical_id, model_id, version_range in declarations:
        ranges = by_model.setdefault(model_id, {})
        ranges.setdefault(version_range.strip(), set()).add(logical_id)
    merged: list[MergedModelRequirement] = []
    for model_id in sorted(by_model):
        ranges = by_model[model_id]
        merged.append(
            MergedModelRequirement(
                model_id=model_id,
                version_range=combine_ranges(ranges),
                ranges=tuple(ranges),
                declared_by={r: tuple(sorted(ids)) for r, ids in ranges.items()},
            )
        )
    return tuple(merged)
