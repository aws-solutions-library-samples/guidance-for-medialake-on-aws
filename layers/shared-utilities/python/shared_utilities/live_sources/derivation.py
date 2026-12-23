"""Derivation rules: how a source's timeline is divided into derived assets.

A rule is data on the source (its connector's per-source settings); the connector's
worker applies it as the head advances, registering each cut through ``POST /assets``
(``derivedFrom``) and reporting each cut's media timeline. Rules are an open set by
``method``; ``interval`` is the one built here: cuts of ``every_seconds`` from
``anchor_seconds`` past each UTC midnight. Midnight is found through the source's clock
(``live_sources.clock``: a TAI store's media time is 37 s ahead of UTC, and a connector
may declare an offset), so an hourly cut starts when a wall clock reads ``:00`` and its
label names that hour. A source with no wall clock is cut on its own media time.

The rule id is deterministic from the rule's parameters (``interval-3600-0``), so the
derived asset identity ``(source, ruleId, start)`` survives a connector re-creation and
a repeated observation.

Source settings every live-source template declares under the same names
(:data:`DERIVATION_SOURCE_PARAMETERS`): ``derivationMethod`` (``none`` | ``interval``),
``derivationEverySeconds``, ``derivationAnchorSeconds`` and ``windowSeconds`` (the analysis
window the assets service announces; forwarded on the timeline write).

Pure: no AWS, no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from shared_utilities.live_sources.clock import wall_delta_ns

NANOS = 1_000_000_000
DAY_NS = 86_400 * NANOS

METHOD_NONE = "none"
METHOD_INTERVAL = "interval"

#: Bounds the templates declare (and :func:`rules_from` re-checks).
EVERY_SECONDS = (60, 86_400)
ANCHOR_SECONDS = (0, 86_399)
WINDOW_SECONDS = (10, 600)
DEFAULT_WINDOW_SECONDS = 60

#: How many cuts one observation registers at most: a source first seen with days of
#: media catches up over successive observations rather than in one burst.
MAX_CUTS_PER_OBSERVATION = 24

#: The per-source settings a live-source template declares for derivation, as the
#: ``source_parameters`` entries. Declared in the template (templates declare, the
#: platform validates) under exactly these names, so :func:`rules_from` reads any type's.
DERIVATION_SOURCE_PARAMETERS: tuple[dict[str, Any], ...] = (
    {
        "name": "derivationMethod",
        "type": "select",
        "label": "Divide into assets",
        "description": (
            "How this source's timeline becomes assets of its own: not at all (the source "
            "is the one asset), or one asset per fixed interval."
        ),
        "options": [
            {"value": METHOD_NONE, "label": "Do not divide"},
            {"value": METHOD_INTERVAL, "label": "Every fixed interval"},
        ],
        "default": METHOD_NONE,
    },
    {
        "name": "derivationEverySeconds",
        "type": "number",
        "label": "Interval (seconds)",
        "description": "The length of each derived asset. 3600 cuts one asset per hour.",
        "integer": True,
        "min": EVERY_SECONDS[0],
        "max": EVERY_SECONDS[1],
        "default": 3600,
    },
    {
        "name": "derivationAnchorSeconds",
        "type": "number",
        "label": "Interval anchor (seconds past midnight)",
        "description": (
            "Where the intervals start within each day of the source's timeline. 0 "
            "starts them on the day boundary (hourly cuts on the hour)."
        ),
        "integer": True,
        "min": ANCHOR_SECONDS[0],
        "max": ANCHOR_SECONDS[1],
        "default": 0,
    },
    {
        "name": "windowSeconds",
        "type": "number",
        "label": "Analysis window (seconds)",
        "description": (
            "How much new media is announced for analysis at a time. Shorter windows "
            "surface results sooner and cost more runs."
        ),
        "integer": True,
        "min": WINDOW_SECONDS[0],
        "max": WINDOW_SECONDS[1],
        "default": DEFAULT_WINDOW_SECONDS,
    },
)


class RuleError(ValueError):
    """Source settings that do not describe a rule."""


@dataclass(frozen=True, slots=True)
class Rule:
    rule_id: str
    method: str
    every_ns: int
    anchor_ns: int
    #: ``wall = media + wall_delta_ns`` for the source's clock: where UTC midnight falls
    #: on the source's timeline. Not part of the rule id (a rule is the same rule on
    #: every store).
    wall_delta_ns: int = 0


@dataclass(frozen=True, slots=True)
class Cut:
    """One derived asset a rule produces: ``[start, end)`` on the source's timeline."""

    rule: Rule
    start: int
    end: int


def _whole(value: Any, name: str, bounds: tuple[int, int], default: int) -> int:
    if value is None:
        return default
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not float(value).is_integer()
    ):
        raise RuleError(f"{name} must be a whole number")
    out = int(value)
    if not bounds[0] <= out <= bounds[1]:
        raise RuleError(f"{name} must be between {bounds[0]} and {bounds[1]}")
    return out


def rules_from(
    config: Mapping[str, Any] | None, *, clock: Mapping[str, Any] | None = None
) -> list[Rule]:
    """The rules a source's settings declare (``[]`` for ``none``), cut on ``clock``:
    the source's ``{kind, offsetSeconds}``, so the anchor counts from UTC midnight."""
    config = config or {}
    method = str(config.get("derivationMethod") or METHOD_NONE)
    if method == METHOD_NONE:
        return []
    if method != METHOD_INTERVAL:
        raise RuleError(f"derivationMethod {method!r} is not supported")
    every = _whole(
        config.get("derivationEverySeconds"), "derivationEverySeconds", EVERY_SECONDS, 3600
    )
    anchor = _whole(
        config.get("derivationAnchorSeconds"), "derivationAnchorSeconds", ANCHOR_SECONDS, 0
    )
    return [
        Rule(
            rule_id=f"{METHOD_INTERVAL}-{every}-{anchor}",
            method=METHOD_INTERVAL,
            every_ns=every * NANOS,
            anchor_ns=anchor * NANOS,
            wall_delta_ns=wall_delta_ns(clock),
        )
    ]


def window_seconds_from(config: Mapping[str, Any] | None) -> int:
    """The analysis window the source declares (default :data:`DEFAULT_WINDOW_SECONDS`)."""
    return _whole(
        (config or {}).get("windowSeconds"), "windowSeconds", WINDOW_SECONDS, DEFAULT_WINDOW_SECONDS
    )


def _cut_containing(rule: Rule, position: int) -> tuple[int, int]:
    """The ``[start, end)`` of the rule's cut that contains ``position``.

    Cuts run from the day's anchor in steps of ``every`` and are **clipped at the next
    day's anchor**: an interval that does not divide a day (7 h, 90 min) ends its last
    cut of the day short, and the next day starts a fresh series from its anchor. So a
    rule's cuts never overlap and every day is anchored the same way, which is what lets
    placement stop at the first claim starting at or before a window.

    The day is the UTC day: the arithmetic runs on wall time (``position +
    wall_delta_ns``) and the answer is put back on the source's own timeline.
    """
    wall = position + rule.wall_delta_ns
    day = (wall // DAY_NS) * DAY_NS
    origin = day + rule.anchor_ns
    if wall < origin:
        origin -= DAY_NS
    k = (wall - origin) // rule.every_ns
    start = origin + k * rule.every_ns
    end = min(start + rule.every_ns, origin + DAY_NS)
    return start - rule.wall_delta_ns, end - rule.wall_delta_ns


def _cut_after(rule: Rule, cut_end: int) -> tuple[int, int]:
    """The cut that begins where ``cut_end`` is: re-anchored, so a series stepping across
    midnight restarts at the next day's anchor instead of carrying the old phase."""
    return _cut_containing(rule, cut_end)


def cuts_through(
    rules: Iterable[Rule],
    *,
    start: int,
    head: int,
    after: int | None = None,
    limit: int = MAX_CUTS_PER_OBSERVATION,
) -> tuple[list[Cut], int | None]:
    """The cuts of every rule whose range meets ``[start, head]`` and begins at or after
    ``after`` (the end of the last cut an earlier observation registered), oldest first,
    at most ``limit``; and the position registration reached (the next ``after``).

    ``(cuts, reached)``: ``reached`` is the end of the last cut returned, or ``after``
    unchanged when nothing new is due. Cuts are produced up to and including the one
    containing ``head`` (the open one), never beyond the media.
    """
    out: list[Cut] = []
    floor = start if after is None else max(start, after)
    for rule in rules:
        cut_start, cut_end = _cut_containing(rule, floor)
        if cut_end <= floor:  # floor sits exactly on a boundary already registered
            cut_start, cut_end = _cut_after(rule, cut_end)
        while cut_start <= head:
            out.append(Cut(rule, cut_start, cut_end))
            cut_start, cut_end = _cut_after(rule, cut_end)
    out.sort(key=lambda c: (c.start, c.rule.rule_id))
    out = out[:limit]
    reached = after
    if out:
        reached = max(c.end for c in out) if len(out) < limit else out[-1].end
    return out, reached


def cuts_meeting(rules: Iterable[Rule], *, start: int, end: int) -> list[Cut]:
    """Every rule's cuts whose range meets ``[start, end]``, oldest first.

    What an observation reports timelines for: the cuts the head moved through since the
    last observation (``start`` = the previous head, ``end`` = the new one).
    """
    out: list[Cut] = []
    for rule in rules:
        cut_start, cut_end = _cut_containing(rule, start)
        while cut_start <= end:
            out.append(Cut(rule, cut_start, cut_end))
            cut_start, cut_end = _cut_after(rule, cut_end)
    out.sort(key=lambda c: (c.start, c.rule.rule_id))
    return out


def derived_timeline(
    cut: Cut,
    *,
    source_start: int,
    head: int,
    source_end: int | None,
    available_from: int | None = None,
) -> dict[str, str | None] | None:
    """The media timeline to report for ``cut`` given the source's, or ``None`` when the cut
    has no media yet (its start is past the head).

    * ``start`` is the later of the cut's start and the source's (a source that began
      mid-interval has media only from there);
    * ``head`` is the earlier of the source's head and the cut's end;
    * ``end`` is the cut's end once the head has passed it, the source's end when the
      source completed inside the cut, else open;
    * ``available_from``, only when the source's ``available_from`` (the earliest instant
      its store still holds) is given: the later of the cut's ``start`` and the source's,
      no later than the cut's ``end`` (or its ``head`` while open). A cut whose
      ``available_from`` equals its ``end`` is no longer in the store.
    """
    if cut.start > head:
        return None
    c_start = max(cut.start, source_start)
    c_head = min(head, cut.end)
    end: int | None
    if head >= cut.end:
        end = cut.end
    elif source_end is not None and source_end <= cut.end:
        end = max(c_start, source_end)
        c_head = max(c_head, end)
    else:
        end = None
    timeline: dict[str, str | None] = {
        "start": str(c_start),
        "head": str(c_head),
        "end": None if end is None else str(end),
    }
    if available_from is not None:
        timeline["available_from"] = str(
            min(max(c_start, available_from), c_head if end is None else end)
        )
    return timeline


# --- derived-range names ------------------------------------
#
# The TAMS pipelines' nodes speak of "derived ranges", never "cuts". These are the same
# arithmetic under those names; the cut-named functions above stay because released
# earlier connector versions (immutable) import them.

#: One derived asset a rule produces: ``[start, end)`` on the source's timeline.
DerivedRange = Cut
#: How many derived ranges one run mints at most; the next run continues from the head.
MAX_RANGES_PER_RUN = MAX_CUTS_PER_OBSERVATION


def ranges_through(
    rules: Iterable[Rule],
    *,
    start: int,
    head: int,
    after: int | None = None,
    limit: int = MAX_RANGES_PER_RUN,
) -> tuple[list[DerivedRange], int | None]:
    """The derived ranges whose span meets ``[start, head]`` from ``after`` on (see
    :func:`cuts_through`)."""
    return cuts_through(rules, start=start, head=head, after=after, limit=limit)


def ranges_meeting(rules: Iterable[Rule], *, start: int, end: int) -> list[DerivedRange]:
    """Every rule's derived ranges whose span meets ``[start, end]``, oldest first (see
    :func:`cuts_meeting`): the ranges a head move or an ``available_from`` move touches."""
    return cuts_meeting(rules, start=start, end=end)


def range_label(derived: DerivedRange) -> str:
    """A human label for a derived range (see :func:`cut_label`)."""
    return cut_label(derived)


def cut_label(cut: Cut) -> str:
    """A human label for the cut: its wall time in UTC, read through the rule's clock."""
    delta = cut.rule.wall_delta_ns
    start = datetime.fromtimestamp((cut.start + delta) // NANOS, tz=UTC)
    end = datetime.fromtimestamp((cut.end + delta) // NANOS, tz=UTC)
    if cut.rule.every_ns % DAY_NS == 0:
        return start.strftime("%Y-%m-%d")
    return f"{start.strftime('%Y-%m-%d %H:%M')}-{end.strftime('%H:%M')} UTC"


__all__ = [
    "ANCHOR_SECONDS",
    "DEFAULT_WINDOW_SECONDS",
    "DERIVATION_SOURCE_PARAMETERS",
    "EVERY_SECONDS",
    "MAX_CUTS_PER_OBSERVATION",
    "MAX_RANGES_PER_RUN",
    "METHOD_INTERVAL",
    "METHOD_NONE",
    "WINDOW_SECONDS",
    "Cut",
    "DerivedRange",
    "Rule",
    "RuleError",
    "cut_label",
    "cuts_meeting",
    "cuts_through",
    "derived_timeline",
    "range_label",
    "ranges_meeting",
    "ranges_through",
    "rules_from",
    "window_seconds_from",
]
