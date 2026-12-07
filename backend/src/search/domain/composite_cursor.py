"""Composite cursors — deep paging under a field sort, across several channels.

A field sort is the one regime where deep paging is genuinely available. `createdAt`,
`startMs` and `duration` are real values that mean the same thing in every projection, so
each channel can sort by them natively and the app only has to MERGE the already-sorted
lanes. No fusion, no materialized set, no bound: each channel resumes from its own
``search_after`` tuple and the merge is a k-way merge of k sorted streams.

WHY THE CURSOR IS PER CHANNEL
-----------------------------
One shared cursor cannot work. Two channels reach different depths on the same page — a
page of twenty might take eighteen rows from the segment lane and two from the asset lane —
so "where the page ended" is a different position in each lane. A single tuple would resume
both lanes at the same value, skipping the sixteen asset rows that were never shown.

THE PROPERTY THAT MAKES OR BREAKS IT
------------------------------------
**A channel resumes after the last row TAKEN from it, never after the last row it
returned.** A channel that returned ten rows and contributed two must resume at its third,
not its eleventh. Resuming at the eleventh silently skips eight rows, and the skip is
invisible: the next page comes back full and plausibly ordered. A channel that contributed
NOTHING keeps its incoming position — dropping it would restart that lane from the top and
repeat everything.

NULLS SORT LAST IN BOTH DIRECTIONS
----------------------------------
"Last" is not "smallest" — it is a third rank outside the value order, applied AFTER the
direction. Under ``desc`` the largest value comes first and missing comes last; under
``asc`` the smallest comes first and missing STILL comes last. A missing value expressed as
a sentinel would invert with the direction and put every unsorted row on page one.

This is why an asset row is sorted after every timed row rather than excluded: `startMs` on
an asset is not a missing value to be guessed, an asset has no time axis. Excluding those
rows would make the RESULT SET depend on the sort, which is the one thing a sort must never
change — switching from relevance to `startMs` would silently drop every asset and read as
"the assets stopped matching".

**Two representations of "missing" both arrive here, and both are handled.** With
``missing: "_last"`` OpenSearch usually returns the SENTINEL it sorted by (the extreme value
for the direction), which already orders last under a plain numeric comparison — the sentinel
encodes the direction, so nothing extra is needed. Some field types come back as ``null``
instead. Handling only the sentinel would work until the first unmapped keyword sort, and
handling only ``null`` would work until the first numeric one; the failure in each case is a
row silently ordered onto page one.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cmp_to_key
from typing import Any

__all__ = [
    "SORT_FIELD_ABSENT",
    "ChannelStream",
    "CompositeCursor",
    "MergedPage",
    "compare_sort_tuples",
    "merge_sorted_channels",
    "sort_tuple_key",
]

#: Named reason for a channel whose projection does not bind the sort field.
#:
#: Reported rather than inferred from an empty lane: "this channel's rows all sorted last"
#: and "this channel returned nothing" look identical in a page and have opposite remedies.
SORT_FIELD_ABSENT = "sortFieldAbsentOnChannel"


def _compare_values(left: Any, right: Any, descending: bool) -> int:
    """Order two sort-tuple ELEMENTS, missing last in either direction.

    Returns -1, 0 or 1 in the order the caller wants rows emitted, so a caller can compare
    without knowing whether the sort is ascending.

    Mixed types are ordered by their type NAME before their value. Two channels sorting the
    same field cannot disagree on its type — the cross-projection cursor invariant requires
    identical typing, and a sort on a field no channel binds is refused outright — so this
    branch is unreachable through the query path. It exists because the alternative on an
    unexpected pair is a ``TypeError`` from deep inside pagination, which surfaces as a 500
    on page four of one tenant's corpus and nowhere else.
    """
    # `None` is the absence, and absence outranks direction: it is always emitted last.
    if left is None and right is None:
        return 0
    if left is None:
        return 1
    if right is None:
        return -1

    # int and float are interchangeable here; `bool` is deliberately not (a bool sorting
    # against a number is a mapping mistake, not an ordering question).
    numeric = all(
        isinstance(value, int | float) and not isinstance(value, bool) for value in (left, right)
    )
    if not numeric and type(left) is not type(right):
        # Not mutually comparable. Fall back to a stable order on the type NAME, which is at
        # least deterministic — the alternative is a TypeError from inside pagination.
        left, right = type(left).__name__, type(right).__name__

    if left == right:
        return 0
    ahead = left > right if descending else left < right
    return -1 if ahead else 1


def compare_sort_tuples(left: Any, right: Any, *, descending: bool) -> int:
    """Order two whole sort tuples element by element.

    A shorter tuple that is otherwise equal sorts first, which cannot arise through the
    query path — every channel sorts by the same clause, so every tuple has the same arity
    — but makes the comparison total rather than dependent on that invariant holding.
    """
    a = list(left or ())
    b = list(right or ())
    for x, y in zip(a, b, strict=False):
        decided = _compare_values(x, y, descending)
        if decided:
            return decided
    if len(a) == len(b):
        return 0
    return -1 if len(a) < len(b) else 1


def sort_tuple_key(*, descending: bool):
    """A ``sorted`` key for sort tuples, honouring nulls-last in both directions."""
    return cmp_to_key(lambda left, right: compare_sort_tuples(left, right, descending=descending))


@dataclass(frozen=True)
class ChannelStream:
    """One channel's already-sorted contribution to a merged page.

    Args:
        channel_id: The channel these rows came from.
        documents: Rows in the channel's own sort order.
        sort_values: Each row's sort tuple, positionally aligned with ``documents``.
        resume_from: The tuple this channel resumed at, carried so a channel that
            contributes nothing to this page keeps its place instead of restarting.
        exhausted: True when the channel returned fewer rows than it asked for, which is
            the only reliable signal that a lane has genuinely ended.
    """

    channel_id: str
    documents: tuple[dict[str, Any], ...] = ()
    sort_values: tuple[Any, ...] = ()
    resume_from: Any = None
    exhausted: bool = False

    def tuple_at(self, index: int) -> Any:
        return self.sort_values[index] if index < len(self.sort_values) else None


@dataclass(frozen=True)
class MergedPage:
    """One page merged out of several sorted channels."""

    #: Rows in merged order, each annotated with the channel it came from.
    rows: tuple[dict[str, Any], ...] = ()
    #: Where each channel resumes: the tuple of the last row TAKEN from it.
    positions: dict[str, Any] = field(default_factory=dict)
    #: True when at least one channel can still produce a row.
    has_more: bool = False
    #: Channels that contributed no row to this page, for the plan.
    empty_channels: tuple[str, ...] = ()


def merge_sorted_channels(
    streams: list[ChannelStream] | tuple[ChannelStream, ...],
    *,
    page_size: int,
    descending: bool = True,
) -> MergedPage:
    """K-way merge of per-channel sorted rows into one page.

    Args:
        streams: One per dispatched channel, each already in its own sort order.
        page_size: How many rows the page holds. Must be at least 1.
        descending: The sort direction, which the comparison needs; missing values sort
            last either way.

    Returns:
        The merged rows, the per-channel resume positions, and whether more rows exist.

    **Ties break on channel order**, the same rule fusion uses, so two identical requests
    paginate identically. In practice the sort clause ends in a globally unique `doc_id`
    tiebreak so exact ties cannot occur; relying on that instead of ordering explicitly
    would make pagination correctness depend on a clause built somewhere else.
    """
    if page_size < 1:
        raise ValueError(f"page_size must be at least 1, got {page_size}")

    # Where each lane has been read up to. Positions start from the INCOMING cursor so a
    # lane that contributes nothing to this page does not rewind to the top.
    cursors = dict.fromkeys((s.channel_id for s in streams), 0)
    positions: dict[str, Any] = {s.channel_id: s.resume_from for s in streams}
    by_id = {s.channel_id: s for s in streams}
    took: dict[str, int] = dict.fromkeys(by_id, 0)

    rows: list[dict[str, Any]] = []
    while len(rows) < page_size:
        best: ChannelStream | None = None
        best_tuple: Any = None
        for stream in streams:
            index = cursors[stream.channel_id]
            if index >= len(stream.documents):
                continue
            candidate = stream.tuple_at(index)
            if (
                best is None
                or compare_sort_tuples(candidate, best_tuple, descending=descending) < 0
            ):
                best, best_tuple = stream, candidate
        if best is None:
            break

        index = cursors[best.channel_id]
        row = dict(best.documents[index])
        # Which lane produced the row. `matchedBy` rather than a new key because a caller
        # reading provenance should not have to know which pagination regime served it.
        row["matchedBy"] = [best.channel_id]
        rows.append(row)
        # Resume AFTER the row just taken — not after the last row this lane returned.
        positions[best.channel_id] = best_tuple
        cursors[best.channel_id] = index + 1
        took[best.channel_id] += 1

    # A lane can still produce a row if it has rows left in hand, or if it handed back a
    # full page and every one of those was consumed (so the next row exists but was not
    # fetched). A lane that returned fewer rows than it asked for has genuinely ended.
    has_more = False
    for stream in streams:
        if cursors[stream.channel_id] < len(stream.documents):
            has_more = True
            break
        if not stream.exhausted and stream.documents:
            has_more = True
            break

    return MergedPage(
        rows=tuple(rows),
        positions=positions,
        has_more=has_more,
        empty_channels=tuple(s.channel_id for s in streams if took[s.channel_id] == 0),
    )


@dataclass(frozen=True)
class CompositeCursor:
    """The wire form: one resume tuple per channel.

    Channel ids are the keys because a positional list would silently re-point every
    position the moment a profile's channel order changed — an edit that looks unrelated to
    pagination and whose effect is one lane resuming at another lane's offset.
    """

    positions: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "channels": {
                k: list(v) if isinstance(v, list | tuple) else v
                for k, v in self.positions.items()
                if v is not None
            }
        }

    def after_for(self, channel_id: str) -> list | None:
        """The ``search_after`` value for one channel, or ``None`` to start at the top."""
        value = self.positions.get(channel_id)
        if value is None:
            return None
        return list(value) if isinstance(value, list | tuple) else [value]

    @classmethod
    def from_dict(cls, raw: Any) -> CompositeCursor:
        """Read a decoded cursor, tolerating anything that is not one.

        A malformed cursor reads as "start from the beginning" rather than raising. A
        hand-edited or truncated cursor is a client mistake whose honest answer is page one;
        the alternative is a 500 on a bookmarked URL. It cannot be a security boundary
        either way — a cursor carries only positions, and the tenant is re-derived from the
        request on every call.
        """
        if not isinstance(raw, dict):
            return cls()
        channels = raw.get("channels")
        if not isinstance(channels, dict):
            return cls()
        return cls(
            positions={
                str(k): v
                for k, v in channels.items()
                if isinstance(v, list | tuple | str | int | float)
            }
        )

    @property
    def is_empty(self) -> bool:
        return not self.positions
