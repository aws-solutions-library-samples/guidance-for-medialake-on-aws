"""Combining ranked lists from several channels into one ordering.

Two independent decisions hide inside the word "hybrid", and conflating them is what
made the unified index look necessary:

1. **Which scores share statistics** — an *index* decision. One BM25F clause per
   lexical channel, so every field inside a channel pools one population. Nothing is
   shared ACROSS channels, and vectors share statistics with nothing at all, because
   cosine similarity has none to pool.
2. **How incomparable scores combine** — a *fusion* decision, and the answer is a tuned
   parameter rather than a constant.

This module owns (2). It never sees a score's meaning, only its rank within its own
channel, which is exactly why it works on lists that have no common scale.

WHY RANK SPACE
--------------
BM25's ``IDF`` and length normalization are per-collection, so a segment's 2.43 and an
asset's 12.4 are not on one scale. Ordering a merged list by ``_score`` is arbitrary
while looking plausible — the failure the unified ``content-search`` index existed to
avoid. Fusing RANKS removes the scale entirely: position 1 in a channel means the same
thing whatever that channel's scores look like. That is what buys back per-kind indexes.

``channel_weights`` multiply the reciprocal-rank contribution, so weighting also happens
in rank space where it is scale-free. A weight in score space would be the
``document_kind_weights`` mistake again, one layer up.

RRF SHIPS FIRST, AND IS NOT THE TARGET
--------------------------------------
RRF is rank-only, immune to scale mismatch and needs no judged data, so it is what can
ship without a relevance-labelling effort. It is explicitly not the end state: a learned
**convex combination** over normalized scores outperforms RRF both in-domain and
out-of-domain, and is sample-efficient — a small judged set suffices for its single
parameter α. :func:`convex_combination` is implemented here so the shape is settled and
the swap is a profile edit rather than a rewrite, but nothing selects it yet.

``rrf_k`` is a PARAMETER with a default of 60, not a constant. RRF is more
parameter-sensitive than its reputation, so treating 60 as settled would be the same
error as inventing a weight.

NORMALIZATION USES THE THEORETICAL RANGE, NOT THE OBSERVED ONE
--------------------------------------------------------------
Observed-batch min-max is query-batch dependent: the same document normalizes differently
depending on what else came back, so page 2 can reorder rows that page 1 already showed.
That is a CORRECTNESS problem for pagination, not merely a quality one. Bounding by the
achievable range keeps a document's normalized score independent of its neighbours.

THE FUSION UNIT IS THE ROW, NEVER THE ASSET
-------------------------------------------
Aggregating segment hits to their parent and ranking parents is asset collapsing. A user
searching transcripts wants "this line, at 04:12"; three good moments in one asset are
three answers, not one asset with a confidence boost. ``groupBy: asset`` is a second
VIEW over these rows (MaxP to rank, top-k to display), never a different fusion.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

# The fusion vocabulary lives with the PROFILE, not here. These enums and defaults name
# profile settings, so the algorithm reads the configuration's words rather
# than the configuration copying the algorithm's — and the same block can be mirrored
# into the Config twin, which has no fusion implementation to import from.
from domain.profile import (
    DEFAULT_FUSION_DEPTH,
    DEFAULT_RRF_K,
    Combination,
    FusionStrategy,
    Normalization,
)

__all__ = [
    "DEFAULT_FUSION_DEPTH",
    "DEFAULT_RRF_K",
    "ChannelHit",
    "Combination",
    "FusedRow",
    "FusionStrategy",
    "Normalization",
    "convex_combination",
    "hits_from_documents",
    "join_key",
    "normalize_scores",
    "render_join_key",
    "rrf",
]


@dataclass(frozen=True)
class ChannelHit:
    """One hit from one channel, with the rank it held THERE.

    ``rank`` is 1-based and per channel — it is the only thing fusion reads about
    position, and it is why two channels with wildly different score scales combine
    cleanly.

    ``score`` is carried for the convex-combination path and for explainability; RRF
    ignores it entirely.
    """

    key: object
    rank: int
    score: float | None = None
    channel_id: str = ""
    #: The row itself, so the fused output can carry documents rather than keys alone.
    document: dict | None = None


@dataclass(frozen=True)
class FusedRow:
    """One row of the fused ordering.

    ``matched_by`` is the whole point of carrying provenance: a hybrid score is
    otherwise unfalsifiable, and this is the field that makes a first tuning pass
    possible at all — "which channel found this, and where did each rank it".
    """

    key: object
    score: float
    #: Channel ids that retrieved this row, in stable channel order.
    matched_by: tuple[str, ...]
    #: Per-channel rank, for explainability. ``{channel_id: rank}``.
    ranks: dict[str, int] = field(default_factory=dict)
    document: dict | None = None

    def as_plan_entry(self) -> dict:
        return {
            "key": self.key,
            "score": self.score,
            "matchedBy": list(self.matched_by),
            "ranks": dict(self.ranks),
        }


def rrf(
    channels: Sequence[tuple[str, Sequence[ChannelHit]]],
    *,
    rrf_k: int = DEFAULT_RRF_K,
    weights: dict[str, float] | None = None,
    depth: int | None = None,
) -> list[FusedRow]:
    """Reciprocal-rank fusion over per-channel ranked lists.

    ``RRF(d) = Σ_r  w_r / (rrf_k + rank_r(d))``

    Args:
        channels: ``(channel_id, hits)`` in stable order. Order decides tie-breaks and
            the order of ``matched_by``, so it must not depend on dict iteration or
            completion timing — two identical requests that fused in a different channel
            order would produce two different orderings for one query.
        rrf_k: The reciprocal-rank constant. Larger flattens the contribution curve, so
            deep hits matter more relative to shallow ones.
        weights: Per-channel multipliers on the reciprocal-rank contribution. A channel
            with no entry weighs 1.0. Weighting in RANK space is what keeps it
            scale-free.
        depth: Truncate the fused list. ``None`` returns everything.

    Returns:
        Rows ordered by fused score descending. Ties break on the channel order above and
        then on first-seen position, so the ordering is total and reproducible — a
        partial order here would let two identical requests paginate differently.
    """
    if rrf_k <= 0:
        # A non-positive k makes the top rank divide by zero or go negative, which
        # silently inverts the ordering rather than failing.
        raise ValueError(f"rrf_k must be positive, got {rrf_k}")

    weights = weights or {}
    accumulated: dict[object, _Accumulator] = {}
    for order, (channel_id, hits) in enumerate(channels):
        weight = float(weights.get(channel_id, 1.0))
        for hit in hits:
            if hit.rank < 1:
                raise ValueError(f"ranks are 1-based; {channel_id!r} supplied {hit.rank}")
            entry = accumulated.get(hit.key)
            if entry is None:
                entry = _Accumulator(key=hit.key, first_seen=(order, hit.rank))
                accumulated[hit.key] = entry
            entry.score += weight / (rrf_k + hit.rank)
            entry.ranks[channel_id] = hit.rank
            entry.matched_by.append(channel_id)
            # Keep the FIRST document seen for a key. Channels are in a stable order, so
            # this is deterministic; and the earlier channel is the more authoritative
            # one for a row's own fields (a vector channel may carry only an id).
            if entry.document is None and hit.document is not None:
                entry.document = hit.document

    rows = sorted(
        accumulated.values(),
        key=lambda e: (-e.score, e.first_seen),
    )
    fused = [
        FusedRow(
            key=e.key,
            score=e.score,
            matched_by=tuple(e.matched_by),
            ranks=dict(e.ranks),
            document=e.document,
        )
        for e in rows
    ]
    return fused[:depth] if depth is not None else fused


@dataclass
class _Accumulator:
    key: object
    first_seen: tuple[int, int]
    score: float = 0.0
    ranks: dict[str, int] = field(default_factory=dict)
    matched_by: list[str] = field(default_factory=list)
    document: dict | None = None


def normalize_scores(
    scores: Sequence[float],
    *,
    strategy: Normalization,
    theoretical_max: float | None = None,
) -> list[float]:
    """Map a channel's scores onto ``[0, 1]``.

    Only used by :func:`convex_combination`. Bounded by the ACHIEVABLE range rather than
    the observed batch: observed min-max is query-batch dependent, so the same document
    normalizes differently depending on what else came back — which reorders rows between
    pages. That is a pagination correctness bug, not a quality preference.

    ``theoretical_max`` supplies the achievable ceiling. Absent, the observed maximum is
    used and the caller is on its own for cross-page stability; that fallback exists so a
    channel with no known ceiling (a raw BM25 score has none) is usable at all.
    """
    values = [float(s) for s in scores]
    if not values:
        return []
    if strategy is Normalization.L2:
        magnitude = math.sqrt(sum(v * v for v in values))
        if magnitude == 0:
            return [0.0 for _ in values]
        return [v / magnitude for v in values]

    ceiling = float(theoretical_max) if theoretical_max else max(values)
    floor = 0.0
    if ceiling <= floor:
        return [0.0 for _ in values]
    return [min(1.0, max(0.0, (v - floor) / (ceiling - floor))) for v in values]


def convex_combination(
    channels: Sequence[tuple[str, Sequence[ChannelHit]]],
    *,
    weights: dict[str, float] | None = None,
    normalization: Normalization = Normalization.THEORETICAL_MIN_MAX,
    combination: Combination = Combination.ARITHMETIC,
    theoretical_maxima: dict[str, float] | None = None,
    depth: int | None = None,
) -> list[FusedRow]:
    """Weighted combination of NORMALIZED per-channel scores.

    ``s(d) = Σ_r w_r · ŝ_r(d)`` for the arithmetic case.

    Implemented so the shape is settled and adopting it is a profile edit rather than a
    rewrite — **nothing selects it yet**. It is the target state rather than the shipping
    one because it needs judged data to tune its weights, where RRF needs none.

    A document missing from a channel contributes 0 from that channel rather than being
    excluded. Excluding it would make the combination a strict intersection, so a row
    found decisively by one channel and not at all by another would rank below a row both
    channels found weakly — the opposite of what a weighted blend is for.
    """
    weights = weights or {}
    maxima = theoretical_maxima or {}

    normalized: dict[str, dict[object, float]] = {}
    documents: dict[object, dict] = {}
    matched: dict[object, list[str]] = {}
    ranks: dict[object, dict[str, int]] = {}
    first_seen: dict[object, tuple[int, int]] = {}

    for order, (channel_id, hits) in enumerate(channels):
        raw = [h.score if h.score is not None else 0.0 for h in hits]
        scaled = normalize_scores(
            raw, strategy=normalization, theoretical_max=maxima.get(channel_id)
        )
        normalized[channel_id] = {}
        for hit, value in zip(hits, scaled, strict=True):
            normalized[channel_id][hit.key] = value
            matched.setdefault(hit.key, []).append(channel_id)
            ranks.setdefault(hit.key, {})[channel_id] = hit.rank
            first_seen.setdefault(hit.key, (order, hit.rank))
            if hit.document is not None:
                documents.setdefault(hit.key, hit.document)

    combined: list[FusedRow] = []
    for key, channel_ids in matched.items():
        parts = [
            float(weights.get(cid, 1.0)) * normalized[cid].get(key, 0.0) for cid, _ in channels
        ]
        combined.append(
            FusedRow(
                key=key,
                score=_combine(parts, combination),
                matched_by=tuple(channel_ids),
                ranks=dict(ranks.get(key, {})),
                document=documents.get(key),
            )
        )

    combined.sort(key=lambda r: (-r.score, first_seen[r.key]))
    return combined[:depth] if depth is not None else combined


def _combine(parts: Sequence[float], how: Combination) -> float:
    """Average the per-channel contributions.

    Harmonic and geometric both require every part to be positive, so a document missing
    from any channel would score 0 under them — which turns a blend into an intersection.
    Both therefore fall back to considering only the positive parts, and the arithmetic
    mean keeps the zeros, which is why it is the default.
    """
    if how is Combination.ARITHMETIC:
        return sum(parts)
    positive = [p for p in parts if p > 0]
    if not positive:
        return 0.0
    if how is Combination.HARMONIC:
        return len(positive) / sum(1.0 / p for p in positive)
    product = math.prod(positive)
    return product ** (1.0 / len(positive))


# ---------------------------------------------------------------------------
# Join keys — what makes differently-grained channels combinable
# ---------------------------------------------------------------------------

#: Document kinds that carry a time interval, and therefore fuse on the MOMENT.
INTERVAL_BEARING_KINDS: frozenset[str] = frozenset({"segment"})


def join_key(document: dict) -> object:
    """The key a document fuses on.

    **A row that CARRIES a time interval joins on ``(kind, asset_id, start_ms, end_ms)``,
    not on ``segment_id``.** Channels sit at DIFFERENT GRAINS — a transcript unit is a
    speaker turn, a vector is a clip, a visual segment is a shot — so no per-channel id can
    match across them. ``segment_id`` identifies and dedupes *within* a channel; the
    interval is what makes differently-grained lanes combinable at all.

    The test is the PRESENCE of an interval rather than membership of
    :data:`INTERVAL_BEARING_KINDS`, and that distinction is load-bearing. A vector lane's
    clip row is an ``asset`` document that retrieval gave an interval: its kind cannot be
    rewritten to ``segment`` because the page re-fetches rows by
    ``PROJECTION_FOR_KIND[document_kind]`` and a clip has no document in
    ``segment``. Keying on the kind alone therefore collapsed every clip of one
    asset onto ``(asset, asset_id)`` — so a search that had just been split into one row
    per moment was silently re-collapsed to one row per asset at fusion, with the extra
    rows becoming duplicate-key hits that RRF summed into a single entry.

    ``kind`` stays IN the key. A transcript segment and a clip covering the same instant
    are both real rows and render from different projections, so fusing them into one
    would leave whichever lost unable to be fetched back.

    Everything else joins on its own id: an asset and an entity have no interval, and
    inventing one would make two unrelated rows collide.

    The kind is read from the document rather than passed in, because a fused list is
    heterogeneous by construction — the caller has one list and cannot say which kind each
    row is without looking.
    """
    kind = str(document.get("document_kind") or "")
    asset_id = document.get("asset_id")
    start = document.get("start_ms")
    end = document.get("end_ms")
    if asset_id is not None and start is not None and end is not None:
        return (kind, asset_id, int(start), int(end))
    if kind in INTERVAL_BEARING_KINDS:
        # A segment with no interval cannot be joined on one. Falling back to its own id
        # keeps it in the result set as its own row rather than silently colliding with
        # every other interval-less segment of the same asset.
        return (kind, document.get("segment_id") or document.get("doc_id"))
    for candidate in ("entity_id", "asset_id", "doc_id"):
        value = document.get(candidate)
        if value is not None:
            return (kind, value)
    return (kind, id(document))


#: Separates the parts of a rendered join key. Chosen because it does not occur in the
#: id formats this system mints, so a rendered key round-trips visually.
JOIN_KEY_SEPARATOR = "|"


def render_join_key(key: object) -> str:
    """A join key as a single string, for serialising a recorded run.

    :func:`join_key` returns a TUPLE — ``(kind, asset_id, start_ms, end_ms)`` for an
    interval-bearing row — because fusion needs structured identity. A recorded run has
    to be JSON, so the tuple has to collapse to one token.

    The result is an OPAQUE IDENTITY TOKEN, not a parseable address. Nothing should
    split it back apart: the arity varies by document kind, and an id containing the
    separator would make the split wrong in a way no caller could detect. It exists so
    two recordings of the same document compare equal, and so a human reading a
    judgment file can recognise the row.

    **One caveat worth knowing before judging a recorded run.** ``join_key``'s
    last-resort branch is ``(kind, id(document))`` — a process-local memory address, for
    a document carrying none of ``entity_id``, ``asset_id`` or ``doc_id``. Such a row
    renders to a token that will not match on a later run, so it cannot be judged
    reproducibly. It is pathological rather than expected, and it is not detectable from
    the rendered form, which is why it is documented here rather than guarded against.
    """
    if isinstance(key, tuple):
        return JOIN_KEY_SEPARATOR.join(str(part) for part in key)
    return str(key)


def hits_from_documents(
    channel_id: str,
    documents: Iterable[dict],
    *,
    scores: Sequence[float] | None = None,
) -> list[ChannelHit]:
    """Build ranked hits from one channel's ordered documents.

    Rank is the document's 1-based position in the channel's OWN ordering, which is what
    fusion consumes. Taking it from enumeration rather than from a field means a channel
    cannot mis-report its own ranking.
    """
    docs = list(documents)
    values = list(scores) if scores is not None else [None] * len(docs)
    return [
        ChannelHit(
            key=join_key(doc),
            rank=index,
            score=values[index - 1] if index - 1 < len(values) else None,
            channel_id=channel_id,
            document=doc,
        )
        for index, doc in enumerate(docs, start=1)
    ]
