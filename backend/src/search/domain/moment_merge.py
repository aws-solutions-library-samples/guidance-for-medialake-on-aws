"""Moment merging — several segments describing one instant become ONE row.

The unit a user reasons about is a **moment**: an asset plus a time interval. Several
segments can describe the same moment — a transcript utterance, a speaker turn and (in
time) a scene summary all covering 0–7 s — so a raw result list returns three rows for
one instant. That clutters the list, and it makes every per-segment count wrong: "412
moments" when there are 140 places to look is not a smaller version of the truth, it is
a different number.

This is **not** the asset-collapsing the spec rejected. That collapsed a
whole asset into one row and invented an asset-level score. This merges only segments
that overlap in TIME on the SAME asset, and it keeps every contributor with its own
score, so "why is this moment here" stays answerable.

Three rules, in order:

1. **Exact subsumption first** (G1). A chunk records ``source_segment_ids``, so when a
   chunk and its own constituent observations both match, the chunk subsumes them by
   construction — no interval arithmetic, no threshold, no chance of a false merge.
2. **Bounded temporal merge** (G2). Interval overlap is transitive: A overlaps B, B
   overlaps C, and a chain of consecutive utterances collapses a whole asset into one
   "moment". The bound is a maximum merged SPAN measured from the moment's own start, so
   a chain gets cut into moments of at most that length instead of running away. The
   threshold is profile policy, not a constant here — an operator retunes it for a
   corpus of 3-second utterances or 5-minute scenes without a deploy.
3. **Score is the MAX of contributors** (G3), never the sum. Summing rewards an asset
   for simply having more segments, which is the same distortion that made
   asset-collapsing wrong.

**The merge key is ``(asset_id, level)`` — it never spans two levels**.
Cross-namespace overlap at one instant is *descriptive* and merging it is the whole point;
cross-level overlap is *containment*, and merging a chorus into its song destroys the finer
row — the one the user asked for. Interval arithmetic cannot tell the two apart, which is
why the level is part of the key rather than a special case inside the sweep. A lane that
declares no levels has no level on its documents and therefore one implicit level, so this
changes nothing for it.

**Pagination is why this module counts documents.** Merging is applied to a fetched
window of documents, and a moment whose contributors straddle the window edge would
either be emitted twice or lose a contributor. So the merge reports how many documents
its emitted rows actually consumed, always cutting at a boundary no moment straddles;
the caller derives the cursor from that document and refetches the remainder. Emitting
"the first N rows" instead is how a page repeats a moment it already showed.

Pure domain: dicts in, dicts out, no AWS and no field-name knowledge beyond the
projection's own discriminators.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from domain.profile import (
    DEFAULT_MAX_MOMENT_SPAN_SECONDS,
    DEFAULT_MOMENT_ADJACENCY_GAP_SECONDS,
    DEFAULT_MOMENT_ADJACENCY_SCORE_EPSILON,
    TARGET_DOCUMENT_KINDS,
)

__all__ = [
    "MOMENT_KEY",
    "MOMENT_KINDS",
    "SYNTHESIZED_FIELDS",
    "MergeOutcome",
    "merge_moments",
    "overlay_of",
]

#: The kinds that ARE moments — i.e. carry a time interval. Read from the target
#: catalog rather than spelled here, so the set cannot drift from the vocabulary the
#: query builder filters on, and a kind that is not a moment (``asset``, ``entity``)
#: is never silently treated as one.
#:
#: One value today. It stays a set rather than collapsing to an equality check because
#: the predicate "does this row carry an interval" is the thing every caller means, and
#: a second timed kind must not require finding every `== "segment"` in this module.
MOMENT_KINDS: frozenset[str] = frozenset(TARGET_DOCUMENT_KINDS["segments"])

#: Where a vector lane's clip evidence rides on a document.
#:
#: A semantic clip has no document of its own. The renderable document is the ASSET's,
#: in ``asset``, so the interval that made the row a moment exists only as
#: something the retrieval COMPUTED — which is the definition of a synthesized field,
#: and why :func:`overlay_of` carries it.
#:
#: Declared in the domain rather than in ``infra.vector_retrieval`` where it is written,
#: because two layers now agree on it: infra attaches it, and this module decides it
#: survives the round trip through the row cache. A key owned by the writer alone was
#: how it came to be written and never read.
#:
#: Underscore-prefixed to say "computed, not stored": it must never be mistaken for a
#: field an indexer wrote or a binding could target.
MOMENT_KEY = "_semanticMoment"

_DOCUMENT_KIND = "document_kind"
_ASSET_ID = "asset_id"
_SEGMENT_ID = "segment_id"
_NAMESPACE = "namespace"
_START_MS = "start_ms"
_END_MS = "end_ms"
_SOURCE_SEGMENT_IDS = "source_segment_ids"

#: The normalized granularity level a segment sits at, when its lane declares one.
#:
#: A hierarchical lane holds several granularities of the same thing — a song and, inside
#: it, a chorus. The lane declares which of its fields carries the level via
#: the namespace's ``levels.field``; the INDEXER normalizes that field's value onto this
#: one, so the merge does not have to know each lane's vocabulary to be safe.
#:
#: Absent means "one implicit level", which is what every lane without a ``levels`` block
#: has — so reading this field changes nothing for them.
_LEVEL = "level"

#: Contributor fields carried onto the merged row. Enough to answer "what matched and
#: when", not a second copy of every segment: the row itself already carries the
#: highest-scoring contributor's source.
_CONTRIBUTOR_FIELDS = (
    _SEGMENT_ID,
    _NAMESPACE,
    _DOCUMENT_KIND,
    _START_MS,
    _END_MS,
    "label",
    "speaker",
    "confidence",
    "highlight",
)


@dataclass(frozen=True)
class MergeOutcome:
    """The merged page, plus what it consumed and what the merge did.

    ``documents_consumed`` is the contract with pagination: the caller's next cursor
    must be the sort value of document ``documents_consumed - 1``, and every document
    after it is refetched. It is NOT ``len(items)`` — one row can stand for several
    documents, and some fetched documents are deliberately left for the next page.
    """

    items: list[dict[str, Any]]
    documents_consumed: int
    #: Rows that are moments (asset rows excluded).
    moment_count: int
    #: Raw segment documents behind those moments. The gap between this and
    #: ``moment_count`` is what the merge removed, which is information: hiding it makes
    #: the corrected count look like a smaller version of the same thing.
    contributor_count: int
    #: Rows that are assets, passed through untouched.
    asset_count: int
    #: Rows that stand for more than one document.
    merged_row_count: int


@dataclass
class _Row:
    """One output row under construction, and the input documents behind it."""

    indices: list[int]
    contributors: list[dict[str, Any]] = field(default_factory=list)
    start_ms: int | None = None
    end_ms: int | None = None
    score: float | None = None

    @property
    def min_index(self) -> int:
        return min(self.indices)

    @property
    def max_index(self) -> int:
        return max(self.indices)


def merge_moments(
    items: list[dict[str, Any]],
    *,
    max_span_seconds: float = DEFAULT_MAX_MOMENT_SPAN_SECONDS,
    adjacency_score_epsilon: float = DEFAULT_MOMENT_ADJACENCY_SCORE_EPSILON,
    adjacency_gap_seconds: float = DEFAULT_MOMENT_ADJACENCY_GAP_SECONDS,
    limit: int | None = None,
    window_is_complete: bool = True,
) -> MergeOutcome:
    """Merge overlapping segments of the same asset into moments.

    Args:
        items: The fetched documents, in the order OpenSearch ranked them. Asset rows
            may be interleaved; they pass through untouched — an asset has no interval,
            and giving it one would fabricate in/out points.
        max_span_seconds: The G2 bound. A pair that would produce a longer moment stays
            separate. ``<= 0`` disables temporal merging while leaving exact
            subsumption (G1) in place, because subsumption needs no threshold to be
            correct.
        adjacency_score_epsilon: How close two ABUTTING segments' scores must be,
            relatively, to join. ``<= 0`` disables adjacency merging entirely, leaving
            strict-overlap merging exactly as it was. This is what makes fixed-width clip
            vectors usable: they abut by construction, so without it one continuous
            passage becomes one row per window.
        adjacency_gap_seconds: How large a gap still counts as abutting, absorbing the
            sub-frame seams a windowing encoder leaves between consecutive clips.
        limit: How many rows the caller wants. The merge emits approximately this many,
            cutting only where no moment straddles the cut; ``None`` emits every row.
        window_is_complete: True when ``items`` is the whole result set — the search
            returned fewer documents than it asked for, so nothing exists past the
            window. When False the trailing row is held back for the next page: its
            moment may have a contributor one document past the window, and a moment
            that arrives on page 2 is better than one shown twice with different
            contributors each time.

    Order is preserved by each row's EARLIEST contributor, which keeps a field sort
    (title, date) intact; under a relevance sort the earliest contributor is also the
    highest-scoring one, so the merged list stays ranked.
    """
    rows = _rows_for(
        items,
        max_span_seconds=max_span_seconds,
        adjacency_score_epsilon=adjacency_score_epsilon,
        adjacency_gap_seconds=adjacency_gap_seconds,
    )
    rows.sort(key=lambda r: (r.min_index, r.max_index))

    consumed = _clean_cut(rows, limit=limit, total=len(items), allow_final_cut=window_is_complete)
    emitted = [row for row in rows if row.max_index < consumed]
    out = [_render(items, row) for row in emitted]

    moment_rows = [row for row in emitted if _is_moment(items[row.indices[0]])]
    return MergeOutcome(
        items=out,
        documents_consumed=consumed,
        moment_count=len(moment_rows),
        contributor_count=sum(len(row.indices) for row in moment_rows),
        asset_count=len(emitted) - len(moment_rows),
        merged_row_count=sum(1 for row in emitted if len(row.indices) > 1),
    )


# ---------------------------------------------------------------------------
# Grouping
# ---------------------------------------------------------------------------


def _is_moment(item: dict[str, Any]) -> bool:
    """Whether this row carries a time interval.

    Two ways to be one, and the predicate is deliberately about the INTERVAL rather than
    the kind — which is what the module docstring means by "does this row carry an
    interval is the thing every caller means":

    * a document whose kind is a moment kind (a transcript segment, a chapter);
    * an ASSET document that a vector lane gave an interval — a clip. Its kind stays
      ``asset`` because the page re-fetches rows by ``PROJECTION_FOR_KIND[document_kind]``
      and a clip has no document in ``segment``, so the kind cannot be rewritten to
      say what the row is. The interval is therefore the only honest signal, and requiring
      :data:`MOMENT_KEY` alongside it keeps a plain asset row — which has no interval —
      from being swept into a merge.
    """
    if str(item.get(_DOCUMENT_KIND, "")) in MOMENT_KINDS:
        return True
    return MOMENT_KEY in item and item.get(_START_MS) is not None and item.get(_END_MS) is not None


def _level_of(item: dict[str, Any]) -> str | None:
    """The segment's declared granularity level, or ``None`` for the implicit one.

    ``None`` and ``""`` both mean "this lane declares no levels". They cannot collide
    with a real level: the merge key is a TUPLE, so ``("a1", None)`` and ``("a1", "None")``
    are different groups even for a lane perverse enough to name a level ``None``.
    """
    level = item.get(_LEVEL)
    if level is None:
        return None
    text = str(level)
    return text or None


def _merge_key(item: dict[str, Any]) -> tuple[str, str | None] | None:
    """The group a segment may merge within: its asset AND its level.

    **Merge never spans two levels**. Cross-NAMESPACE overlap at one
    instant is descriptive — a transcript line, a speaker turn and a face all reporting
    the same moment from different angles — and collapsing it removes clutter and fixes
    every count. Cross-LEVEL overlap is containment, and collapsing a chorus into its song
    destroys the finer row, which is the one the user asked for. The two look identical to
    interval arithmetic, which is why the level is part of the key rather than a special
    case inside the sweep.

    ``None`` when the item cannot be grouped at all: nothing can be said about what a
    segment with no asset id overlaps, so it stands alone rather than merging into
    whatever else happens to share a missing key.
    """
    asset_id = item.get(_ASSET_ID)
    if not asset_id:
        return None
    return str(asset_id), _level_of(item)


def _rows_for(
    items: list[dict[str, Any]],
    *,
    max_span_seconds: float,
    adjacency_score_epsilon: float,
    adjacency_gap_seconds: float,
) -> list[_Row]:
    """Build one row per output result: assets alone, moments merged per asset and level."""
    rows: list[_Row] = []
    grouped: dict[tuple[str, str | None], list[int]] = {}

    for index, item in enumerate(items):
        if not _is_moment(item):
            rows.append(_Row(indices=[index]))
            continue
        key = _merge_key(item)
        if key is None:
            rows.append(_Row(indices=[index]))
            continue
        grouped.setdefault(key, []).append(index)

    for indices in grouped.values():
        groups = _subsume_exact(items, indices)
        rows.extend(
            _merge_temporally(
                items,
                groups,
                max_span_seconds=max_span_seconds,
                adjacency_score_epsilon=adjacency_score_epsilon,
                adjacency_gap_seconds=adjacency_gap_seconds,
            )
        )
    return rows


def _subsume_exact(items: list[dict[str, Any]], indices: list[int]) -> list[list[int]]:
    """G1: a chunk absorbs the constituent observations it declares.

    Exact, so it runs before anything heuristic: ``source_segment_ids`` is the chunk's
    own record of what it was built from, which makes the relationship a fact rather
    than an inference from timestamps.

    A given observation can be claimed by two chunks (two windowing policies over the
    same utterances). It goes to the higher-scoring claimant, ties broken by segment id,
    so the grouping is deterministic — an unstable grouping makes two identical requests
    return different rows.
    """
    claims: dict[str, list[int]] = {}
    for index in indices:
        for segment_id in items[index].get(_SOURCE_SEGMENT_IDS) or ():
            claims.setdefault(str(segment_id), []).append(index)

    by_segment_id = {
        str(items[i].get(_SEGMENT_ID)): i for i in indices if items[i].get(_SEGMENT_ID)
    }

    absorbed_by: dict[int, int] = {}
    for segment_id, claimants in claims.items():
        target = by_segment_id.get(segment_id)
        if target is None:
            continue
        winner = min(
            (c for c in claimants if c != target),
            key=lambda c: (-(_score_of(items[c]) or 0.0), str(items[c].get(_SEGMENT_ID) or "")),
            default=None,
        )
        if winner is not None:
            absorbed_by[target] = winner

    # Flatten a chain (a chunk of chunks): the survivor is the one nothing absorbed, so
    # contributors never nest and `contributor_count` stays a count of documents.
    def _root(index: int) -> int:
        seen = {index}
        while index in absorbed_by:
            index = absorbed_by[index]
            if index in seen:  # pragma: no cover — defensive against a claim cycle
                break
            seen.add(index)
        return index

    groups: dict[int, list[int]] = {}
    for index in indices:
        groups.setdefault(_root(index), []).append(index)
    return [sorted(members) for members in groups.values()]


def _merge_temporally(
    items: list[dict[str, Any]],
    groups: list[list[int]],
    *,
    max_span_seconds: float,
    adjacency_score_epsilon: float,
    adjacency_gap_seconds: float,
) -> list[_Row]:
    """G2: sweep intervals in time order, merging overlaps within the span bound."""
    timed: list[tuple[int, int, list[int]]] = []
    untimed: list[list[int]] = []
    for members in groups:
        span = _span_of(items, members)
        if span is None:
            # A segment with no interval cannot be merged on time. Guessing one would
            # fabricate the in/out points this feature exists to deliver.
            untimed.append(members)
        else:
            timed.append((span[0], span[1], members))

    rows = [_row_from(items, members) for members in untimed]
    if max_span_seconds <= 0:
        # Temporal merging off; G1's exact subsumption already ran and stands.
        rows.extend(_row_from(items, members) for _s, _e, members in timed)
        return rows

    max_span_ms = int(max_span_seconds * 1000)
    gap_ms = max(0, int(adjacency_gap_seconds * 1000))
    timed.sort(key=lambda t: (t[0], t[1], min(t[2])))

    open_members: list[int] = []
    open_start = 0
    open_end = 0
    #: The score of the group most recently absorbed, for the pairwise adjacency test.
    open_last_score: float | None = None

    for start, end, members in timed:
        fits_span = bool(open_members) and max(open_end, end) - open_start <= max_span_ms
        incoming_score = _score_of_group(items, members)

        if open_members and start < open_end and fits_span:
            # Overlap, and the merged moment still fits the bound.
            open_members.extend(members)
            open_end = max(open_end, end)
            open_last_score = incoming_score
            continue

        if (
            open_members
            and fits_span
            and 0 <= start - open_end <= gap_ms
            and _scores_agree(open_last_score, incoming_score, adjacency_score_epsilon)
        ):
            # ADJACENT — abutting, or separated by less than the gap tolerance — and the
            # two agree on relevance.
            #
            # Adjacency alone is the runaway this sweep used to refuse outright, and the
            # refusal was right for transcript segments: consecutive utterances abut, so
            # joining on adjacency alone chains through a whole programme. It was also
            # wrong for VECTOR clips, which arrive as fixed-width windows — every clip of
            # one continuous relevant passage abuts its neighbour, so refusing adjacency
            # split a single 30-second moment into five rows of the same asset.
            #
            # The score test is what separates those two cases without needing to know
            # which produced the segments. A chain now extends exactly as far as the model
            # keeps saying "still this", and stops where relevance falls away — while
            # `max_span_seconds` remains the outer bound, which is what makes a PAIRWISE
            # comparison safe. Pairwise (against the previous group, not the run's best)
            # is deliberate: a real moment often ramps, and a run of 0.60→0.66 in 2% steps
            # is one moment even though its ends differ by more than the epsilon.
            open_members.extend(members)
            open_end = max(open_end, end)
            open_last_score = incoming_score
            continue

        if open_members:
            rows.append(_row_from(items, open_members))
        open_members, open_start, open_end = list(members), start, end
        open_last_score = incoming_score
    if open_members:
        rows.append(_row_from(items, open_members))
    return rows


def _score_of_group(items: list[dict[str, Any]], members: list[int]) -> float | None:
    """The best score among a group, or ``None`` when none of them carry one.

    Max rather than mean, for the same reason ``_row_from`` uses max: the group already
    stands for one instant, so it is as relevant as its best evidence.
    """
    scores = [s for s in (_score_of(items[i]) for i in members) if s is not None]
    return max(scores) if scores else None


def _scores_agree(left: float | None, right: float | None, epsilon: float) -> bool:
    """Whether two scores are within ``epsilon`` RELATIVE distance of each other.

    Relative, because this runs on each channel's OWN scores before fusion: bounded
    cosine similarities for a vector lane, unbounded and corpus-dependent BM25 for a
    lexical one. An absolute epsilon would be a sensible number for the first and an
    arbitrary one for the second.

    ``epsilon <= 0`` disables adjacency merging, which is the documented way to switch it
    off and leaves strict-overlap merging exactly as it was.

    A missing score on either side is NOT agreement. Treating it as agreement would make
    adjacency merging unbounded for any lane that does not score its rows — the runaway
    case — and a segment with no score has said nothing about whether it belongs.
    """
    if epsilon <= 0:
        return False
    if left is None or right is None:
        return False
    scale = max(abs(left), abs(right))
    if scale == 0:
        # Both are zero, so they agree exactly. Guarded because the division below would
        # not be defined, and because "0 vs 0" is genuinely the same relevance.
        return True
    return abs(left - right) / scale <= epsilon


def _row_from(items: list[dict[str, Any]], members: list[int]) -> _Row:
    span = _span_of(items, members)
    scores = [s for s in (_score_of(items[i]) for i in members) if s is not None]
    return _Row(
        indices=sorted(members),
        start_ms=span[0] if span else None,
        end_ms=span[1] if span else None,
        # G3: max, not sum. Summing would rank an asset higher for having been
        # segmented more finely.
        score=max(scores) if scores else None,
    )


def _span_of(items: list[dict[str, Any]], members: list[int]) -> tuple[int, int] | None:
    starts = [items[i].get(_START_MS) for i in members]
    ends = [items[i].get(_END_MS) for i in members]
    known = [(s, e) for s, e in zip(starts, ends, strict=True) if s is not None and e is not None]
    if not known:
        return None
    return min(s for s, _e in known), max(e for _s, e in known)


def _score_of(item: dict[str, Any]) -> float | None:
    score = item.get("score")
    return float(score) if isinstance(score, int | float) else None


# ---------------------------------------------------------------------------
# Pagination — where to cut so no moment straddles the page boundary
# ---------------------------------------------------------------------------


def _clean_cut(
    rows: list[_Row], *, limit: int | None, total: int, allow_final_cut: bool = True
) -> int:
    """How many leading documents to consume, cutting only where no row straddles.

    A cut at ``D`` is clean when every row lies wholly inside ``[0, D)`` or wholly
    outside it. Cutting anywhere else either drops a row whose documents were consumed
    — it is never shown, on this page or any later one — or emits a moment missing the
    contributor that sits just past the cut.

    Preference order: the smallest clean cut that yields at least ``limit`` rows, else
    the largest clean cut available. A page slightly over the requested size is a
    cosmetic flaw; a lost or duplicated result is not.

    ``allow_final_cut=False`` refuses the cut at the very end of the window. Rows are
    built only from fetched documents, so the final cut is ALWAYS clean by
    construction — which makes it the one cut that can hide a straddle, since a
    contributor sitting one document past the window is invisible here.
    """
    if not rows:
        return total

    closes_at: dict[int, int] = {}
    opens_at: dict[int, int] = {}
    for row in rows:
        opens_at[row.min_index] = opens_at.get(row.min_index, 0) + 1
        closes_at[row.max_index] = closes_at.get(row.max_index, 0) + 1

    cuts: list[tuple[int, int]] = []
    open_rows = 0
    completed = 0
    for index in range(total):
        open_rows += opens_at.get(index, 0)
        closed = closes_at.get(index, 0)
        open_rows -= closed
        completed += closed
        if open_rows == 0 and closed:
            cuts.append((index + 1, completed))

    if not allow_final_cut and len(cuts) > 1 and cuts[-1][0] == total:
        cuts.pop()
    if not cuts:
        return total
    if limit is not None:
        for cut, rows_below in cuts:
            if rows_below >= limit:
                return cut
    return cuts[-1][0]


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _render(items: list[dict[str, Any]], row: _Row) -> dict[str, Any]:
    """Render one row: the best contributor's source, widened to the merged span.

    The representative is the HIGHEST-SCORING contributor, so the text on the row is
    the text that scored. Its own ``document_kind`` is kept rather than rewritten to
    something like ``moment``: the client renders by kind, and a synthetic kind would
    make every existing renderer and count wrong to serve a label.
    """
    if len(row.indices) == 1:
        return dict(items[row.indices[0]])

    best = max(
        row.indices,
        key=lambda i: (_score_of(items[i]) or 0.0, -i),
    )
    rendered = dict(items[best])
    if row.start_ms is not None:
        rendered[_START_MS] = row.start_ms
        rendered[_END_MS] = row.end_ms
    if row.score is not None:
        rendered["score"] = row.score
    rendered["merged"] = True
    rendered["contributors"] = [_contributor(items[i]) for i in row.indices]
    # Which namespaces agreed that something happened here — the one-line answer to
    # "why is this moment in my results", stable-ordered so two identical requests
    # produce byte-identical rows.
    rendered["contributing_namespaces"] = sorted(
        {str(items[i].get(_NAMESPACE)) for i in row.indices if items[i].get(_NAMESPACE)}
    )
    return rendered


def _contributor(item: dict[str, Any]) -> dict[str, Any]:
    contributor = {key: item[key] for key in _CONTRIBUTOR_FIELDS if key in item}
    contributor["score"] = _score_of(item)
    return contributor


#: The fields a merged row carries that NO stored document holds.
#:
#: The merge synthesizes a row out of several documents: the widened span, the contributor
#: list, and the flag saying this happened. The read path fetches page documents BY ID, and
#: the id it holds is the REPRESENTATIVE contributor's — so a merged row re-fetched without
#: these reads as one ordinary segment, and the two other namespaces that agreed with it
#: disappear with no trace that they ever contributed. Naming the set here rather than in
#: the route keeps it impossible for a new synthesized field to be silently dropped on the
#: way back out.
#:
#: ``score`` is deliberately absent: the fused score already rides on the result row, and
#: two writers for one field is how they drift.
SYNTHESIZED_FIELDS: tuple[str, ...] = (
    "merged",
    "contributors",
    "contributing_namespaces",
    _START_MS,
    _END_MS,
)


def overlay_of(document: dict[str, Any]) -> dict[str, Any]:
    """The synthesized fields on a row, or ``{}`` when the document IS the row.

    Returned as a plain dict so it can be stored beside the row identity and re-applied
    after the document is fetched back.

    Two independent kinds of synthesis are carried, and a row can have either, both or
    neither:

    * **A merged moment's** widened span and contributor list. Empty for every row the
      merge passed through untouched, which is most of them.
    * **A vector lane's clip evidence** (:data:`MOMENT_KEY`) — which clip matched, when,
      and how well. This is NOT gated on ``merged``: a single unmerged clip is the
      common case and is exactly the row that needs its interval, because the document
      fetched back is the whole asset and says nothing about which moment matched.

    That second case is why this function cannot simply check ``merged`` and return
    early. It did, and the consequence was silent: the clip interval was computed on
    every semantic search, attached to the channel's document, dropped when the row was
    cached, and re-fetched as a bare asset — so a semantic result could not say why it
    was a result, and no error appeared anywhere.
    """
    overlay: dict[str, Any] = {}
    if document.get("merged"):
        overlay.update({key: document[key] for key in SYNTHESIZED_FIELDS if key in document})
    if MOMENT_KEY in document:
        overlay[MOMENT_KEY] = document[MOMENT_KEY]
        # The INTERVAL too, and not only when the row merged.
        #
        # A clip row's span is synthesized exactly like its evidence — retrieval computed
        # it, and the asset document it is re-fetched from has no interval at all. Gating
        # it on `merged` (which the branch above does, because for a transcript moment an
        # unmerged row's own document already holds its span) dropped the span from every
        # UNMERGED clip row, which is most of them.
        #
        # Observed live before this: a semantic search returned nine rows, the three that
        # had merged carried `startMs`/`endMs` and the other six carried `null` — so the
        # client could not seek to them, could not highlight them, and keyed them all on
        # the bare asset id, collapsing three distinct moments of one video into one card.
        for key in (_START_MS, _END_MS):
            if key in document:
                overlay[key] = document[key]
    return overlay
