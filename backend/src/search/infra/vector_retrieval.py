"""Semantic retrieval for a vector channel — embed, query the route, join, rank.

The read half of the vector index plane, as the Search Service consumes it. A
lexical channel compiles a ``bool`` and dispatches it to a projection; a vector
channel cannot, because its input is a query EMBEDDING and its corpus is a
different store entirely. This module is that other path.

Three properties are load-bearing enough to state up front:

**The query is embedded with the model the index was built with.** Not a
configurable default and not "whatever the platform's text encoder is": the channel
carries ``model_id``, and it must. Cosine similarity between vectors from two
different encoders is a number, not a distance — it ranks confidently and wrongly,
with no error at any layer and no way to notice from the results. Marengo makes this
concrete: it is a joint 512-d space where a TEXT query legitimately retrieves VISUAL
content, which is only true within one model's space.

**Vectors are NOT read from OpenSearch directly.** They go through the Indexes
Service, for the same reason pipeline nodes do: OpenSearch FGAC is granted per
category role, and the vector category's role belongs to the Indexes Service. Search
holds ``platform.indexes:read`` and calls the route.

**A clip's renderable document is its ASSET's.** A vector hit names an ``asset_id``
and a time span; the document that can be rendered is the asset document. That
join target was a corrected assumption rather than a design choice —
``segment`` holds schema-namespace markers keyed by ``segment_id``, which a
Marengo clip does not have, and a live deployment with 9 vectors had 0 segment
documents. Joining there would have returned nothing while looking like an empty
corpus.

**How many ROWS those clips become is a profile setting, not a property of this
module.** Under the default ``SemanticGranularity.SEGMENT`` each matching clip becomes
its own row, carrying its own interval, because the answer to "where?" was computed and
discarding it leaves the user to scrub a 90-minute programme by hand. Under ``ASSET``
they collapse to one row per asset scored by its best clip. Either way the document is
the asset's and ``document_kind`` stays ``"asset"`` — the page re-fetches each row
through ``PROJECTION_FOR_KIND[document_kind]``, so a clip relabelled ``"segment"``
would be looked up where it has no document at all.

**semantic retrieval)**
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger
from domain.channel_execution import (
    ChannelFailureReason,
    ChannelOutcome,
    ChannelSkipReason,
    channel_ok,
    channel_skipped,
    channel_unavailable,
)
from domain.moment_merge import MOMENT_KEY
from domain.profile import (
    DEFAULT_MAX_CLIPS_PER_ASSET,
    SearchChannel,
    SemanticGranularity,
)

logger = Logger(child=True)

__all__ = [
    "MomentEvidence",
    "query_model_reference",
    "VectorRetrievalError",
    "collapse_to_assets",
    "expand_to_moments",
    "retrieve_vector_channel",
]

#: The interval keys a moment carries, in milliseconds.
#:
#: The same keys a transcript segment uses, restated here rather than imported from
#: ``moment_merge``'s privates: writing them is how a clip row becomes visible to the
#: merge, so the coupling is real and worth naming at both ends.
_START_MS = "start_ms"
_END_MS = "end_ms"

#: Where the evidence for a semantic match is attached on a result row.
#:
#: A separate key rather than overwriting anything on the projection document: the
#: asset document is shared with the lexical channels, and a row that came back
#: because a clip matched has to be distinguishable from one that came back because
#: its title did. Without it a semantic result is unexplainable — "why is this
#: here?" has no answer in the payload.
#:
#: IMPORTED from the domain rather than declared here. It was declared here, and the
#: reader that had to agree with it — ``moment_merge.overlay_of``, which decides what
#: survives the row cache — did not know it existed. So the field was written on every
#: semantic search and dropped on every one, with no error anywhere. Owning it in the
#: domain gives the writer and the reader one declaration.


class VectorRetrievalError(RuntimeError):
    """Raised when a vector channel cannot be retrieved from."""


@dataclass(frozen=True)
class MomentEvidence:
    """Why an asset matched, and where.

    Under :attr:`SemanticGranularity.ASSET` this carries the BEST clip only: a row shows
    one asset, so listing every matching clip would put a variable-length list on a
    fixed-height result and invite a renderer to pick one arbitrarily.

    Under :attr:`SemanticGranularity.SEGMENT` — the default — there is one of these PER
    CLIP, so ``score``/``start_seconds``/``end_seconds`` describe that clip alone.

    ``clip_count`` means the same thing in both modes: how many clips of this asset were
    in this channel's retrieved window. It is context rather than provenance — "this
    programme matched at 12 moments, here are the ones you can see" — and it is what stops
    a capped or merged row from implying the asset matched exactly once.
    """

    score: float
    start_seconds: float | None
    end_seconds: float | None
    representation: str
    route_alias: str
    clip_count: int

    def as_payload(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "startSeconds": self.start_seconds,
            "endSeconds": self.end_seconds,
            "representation": self.representation,
            "routeAlias": self.route_alias,
            "clipCount": self.clip_count,
        }


def collapse_to_assets(
    hits: Sequence[dict[str, Any]], *, route_alias: str
) -> list[tuple[str, MomentEvidence]]:
    """Reduce clip hits to one entry per asset, keeping the best clip as evidence.

    Ordered by descending score, so the caller's ranking is the vector ranking.

    MAX rather than sum or mean, deliberately. Summing would rank a long video with
    many mediocre clips above a short one with a perfect match — length would become
    relevance. Mean would do the opposite and punish a long asset for the clips that
    did not match, when "contains this moment" is satisfied by one that does.
    """
    best: dict[str, MomentEvidence] = {}
    counts: dict[str, int] = {}

    for hit in hits:
        asset_id = str(hit.get("assetId") or "")
        if not asset_id:
            # A hit with no asset is unjoinable: there is no document to render.
            # Skipped rather than dropped silently at the join, so the count below
            # reflects what was usable.
            logger.warning(
                "Vector hit carries no assetId; cannot join it to a document",
                extra={"route_alias": route_alias, "key": hit.get("key")},
            )
            continue

        counts[asset_id] = counts.get(asset_id, 0) + 1
        score = float(hit.get("score") or 0.0)
        existing = best.get(asset_id)
        if existing is None or score > existing.score:
            best[asset_id] = MomentEvidence(
                score=score,
                start_seconds=hit.get("startSeconds"),
                end_seconds=hit.get("endSeconds"),
                representation=str(hit.get("representation") or ""),
                route_alias=route_alias,
                clip_count=0,
            )

    ranked = sorted(best.items(), key=lambda pair: pair[1].score, reverse=True)
    # `clip_count` is filled in after the pass, because a later clip of an
    # already-seen asset increments the count without replacing the evidence.
    return [
        (
            asset_id,
            MomentEvidence(
                score=evidence.score,
                start_seconds=evidence.start_seconds,
                end_seconds=evidence.end_seconds,
                representation=evidence.representation,
                route_alias=evidence.route_alias,
                clip_count=counts[asset_id],
            ),
        )
        for asset_id, evidence in ranked
    ]


def expand_to_moments(
    hits: Sequence[dict[str, Any]],
    *,
    route_alias: str,
    max_clips_per_asset: int,
) -> list[tuple[str, MomentEvidence]]:
    """One entry PER CLIP, in descending score order, bounded per asset.

    The default retrieval shape. A clip vector carries a time span, so a semantic match is
    always a match at a MOMENT; collapsing to one row per asset computes that span and then
    throws it away, leaving a user to scrub a 90-minute programme for the six seconds that
    actually matched.

    **Why a per-asset bound here as well as the diversity cap.** ``apply_diversity_cap``
    already limits how many rows one asset contributes, but it runs AFTER fusion — so
    without a bound here, one heavily-clipped video can spend the whole ``fusion.depth``
    budget and starve the lexical lanes of the slots they needed to be fused at all. The
    diversity cap then trims the survivors and the page looks reasonable, while the rows
    that lost are ones no cap ever saw. This bound is about the fusion INPUT; the diversity
    cap is about the fusion OUTPUT, and they are not substitutes.

    Kept generous relative to the row cap on purpose: several abutting clips MERGE into one
    moment downstream, so a bound tight enough to look like the row cap would truncate
    continuous moments rather than limit them.

    Ordering is by score across all assets, not grouped by asset — fusion consumes a ranked
    list, and grouping would hand it an order that no longer reflects similarity.
    """
    per_asset: dict[str, list[MomentEvidence]] = {}
    counts: dict[str, int] = {}

    for hit in hits:
        asset_id = str(hit.get("assetId") or "")
        if not asset_id:
            # Unjoinable: no document to render. Skipped rather than dropped silently,
            # for the same reason as in `collapse_to_assets`.
            logger.warning(
                "Vector hit carries no assetId; cannot join it to a document",
                extra={"route_alias": route_alias, "key": hit.get("key")},
            )
            continue

        counts[asset_id] = counts.get(asset_id, 0) + 1
        per_asset.setdefault(asset_id, []).append(
            MomentEvidence(
                score=float(hit.get("score") or 0.0),
                start_seconds=hit.get("startSeconds"),
                end_seconds=hit.get("endSeconds"),
                representation=str(hit.get("representation") or ""),
                route_alias=route_alias,
                # Filled in below: a later clip of an already-seen asset raises the count
                # for the entries already recorded.
                clip_count=0,
            )
        )

    expanded: list[tuple[str, MomentEvidence]] = []
    for asset_id, evidences in per_asset.items():
        # Highest-scoring clips survive the bound. Truncating in arrival order would keep
        # whichever the k-NN happened to return first, which is not a ranking.
        kept = sorted(evidences, key=lambda e: e.score, reverse=True)[:max_clips_per_asset]
        total = counts[asset_id]
        expanded.extend(
            (
                asset_id,
                MomentEvidence(
                    score=evidence.score,
                    start_seconds=evidence.start_seconds,
                    end_seconds=evidence.end_seconds,
                    representation=evidence.representation,
                    route_alias=evidence.route_alias,
                    clip_count=total,
                ),
            )
            for evidence in kept
        )

    # Score first, then asset id and start, so two identical requests produce identical
    # orderings. Ties are real here — several clips of one continuous passage often score
    # the same to float precision — and an unstable order among them would reshuffle the
    # page and, worse, change which clips merge together.
    expanded.sort(key=lambda pair: (-pair[1].score, pair[0], pair[1].start_seconds or 0.0))
    return expanded


def query_model_reference(channel: SearchChannel) -> str:
    """The model reference a query must be embedded with, for this channel.

    A bare model id for Bedrock — every channel written before
    ``model_provider_id`` existed, byte-identical to before — and
    ``{provider}/{model}`` for anything else. The qualified form is the Models
    Service's own reference syntax, and the provider is not optional information:
    TwelveLabs Marengo 3.5 is only reachable as ``twelvelabs/marengo3.5``, and
    embedding the query through any other door would put it in a different space
    from the corpus.
    """
    model_id = channel.model_id or ""
    provider = (channel.model_provider_id or "").strip()
    if not provider or provider == "bedrock":
        return model_id
    return f"{provider}/{model_id}"


def retrieve_vector_channel(
    channel: SearchChannel,
    *,
    query_text: str,
    tenant_id: str,
    index: str,
    k: int,
    embed_query: Callable[[str, str], list[float]],
    query_route: Callable[..., list[dict[str, Any]]],
    fetch_documents: Callable[..., dict[str, dict[str, Any]]],
    granularity: SemanticGranularity = SemanticGranularity.SEGMENT,
    max_clips_per_asset: int = DEFAULT_MAX_CLIPS_PER_ASSET,
) -> ChannelOutcome:
    """Retrieve one vector channel, returning its outcome.

    Every collaborator is injected rather than imported, so the sequencing — embed,
    query, join — is testable without Bedrock, the Indexes Service, or OpenSearch.
    That matters more here than usual: the interesting behaviour is what happens when
    one of the three fails, and the whole point of ``ChannelOutcome`` is that a
    failed lane must be distinguishable from an empty one.

    Args:
        channel: The vector channel. Its ``route_alias`` and ``model_id`` are
            required; a channel missing either is SKIPPED, not attempted.
        query_text: The user's query, embedded as-is. No expansion or rewriting:
            the vector space was built from natural language, and a rewritten query
            silently changes what "similar" means.
        tenant_id: Scopes both the vector query and the document ids.
        index: The read alias this channel's documents come from, for reporting.
        k: Clip budget for the k-NN query itself — the number of CLIPS the route may
            return, not the number of rows this produces.
        embed_query: ``(text, model_reference) -> vector``, where the reference is
            :func:`query_model_reference` of the channel.
        query_route: ``(alias, vector, k, tenant_id) -> [hit, ...]``.
        fetch_documents: ``([(index, doc_id)]) -> {doc_id: source}``.
        granularity: One row per matching MOMENT (the default) or one per asset.
        max_clips_per_asset: Bound on clips one asset may contribute, applied before
            fusion. Only read under per-segment granularity — collapsing to assets is
            already a bound of one.

    Returns:
        An OK outcome with the joined documents in vector-rank order, or a SKIPPED /
        UNAVAILABLE outcome naming why there are none.
    """
    if not channel.route_alias or not channel.model_id:
        # A structural gap: the profile declared a lane it did not finish describing.
        # SKIPPED rather than UNAVAILABLE because the fix is a profile edit, not an
        # operator action — the two states have different owners.
        return channel_skipped(
            channel.channel_id,
            index,
            reason=ChannelSkipReason.SEMANTIC_RETRIEVAL_UNAVAILABLE.value,
            detail=(
                f"channel {channel.channel_id!r} is missing "
                f"{'route_alias' if not channel.route_alias else 'model_id'}; a vector "
                "channel needs both a route to query and the model that built it"
            ),
        )

    if not query_text.strip():
        # Nothing to embed. Not an error and not an empty result: an empty query has
        # no direction in the vector space, so there is no "nearest" to return.
        return channel_skipped(
            channel.channel_id,
            index,
            reason=ChannelSkipReason.SEMANTIC_RETRIEVAL_UNAVAILABLE.value,
            detail="no query text to embed; semantic retrieval needs a query",
        )

    try:
        vector = embed_query(query_text, query_model_reference(channel))
    except Exception as exc:  # noqa: BLE001 - the reason travels in the outcome
        logger.warning(
            "Query embedding failed; semantic channel unavailable",
            extra={"channel_id": channel.channel_id, "model_id": channel.model_id},
        )
        return channel_unavailable(
            channel.channel_id,
            index,
            reason=ChannelFailureReason.CHANNEL_ERRORED.value,
            detail=f"could not embed the query with {channel.model_id!r}: {exc}",
        )

    if channel.dimensions and len(vector) != channel.dimensions:
        # Refused rather than sent. A width mismatch is a well-formed k-NN query that
        # matches nothing, with no error anywhere — indistinguishable from an empty
        # corpus, and the single most misleading way for this to fail.
        return channel_unavailable(
            channel.channel_id,
            index,
            reason=ChannelFailureReason.CHANNEL_ERRORED.value,
            detail=(
                f"query embedding is {len(vector)}-dimensional but channel "
                f"{channel.channel_id!r} addresses {channel.dimensions}; the model "
                "that answered is not the model the index was built with"
            ),
        )

    try:
        hits = query_route(
            alias=channel.route_alias,
            vector=vector,
            k=k,
            tenant_id=tenant_id,
        )
    except Exception as exc:  # noqa: BLE001 - the reason travels in the outcome
        logger.warning(
            "Vector route query failed",
            extra={"channel_id": channel.channel_id, "route_alias": channel.route_alias},
        )
        return channel_unavailable(
            channel.channel_id,
            index,
            reason=ChannelFailureReason.CHANNEL_ERRORED.value,
            detail=f"route {channel.route_alias!r} query failed: {exc}",
        )

    ranked = (
        collapse_to_assets(hits, route_alias=channel.route_alias)
        if granularity is SemanticGranularity.ASSET
        else expand_to_moments(
            hits,
            route_alias=channel.route_alias,
            max_clips_per_asset=max_clips_per_asset,
        )
    )
    if not ranked:
        # A genuine empty result set: every collaborator answered, nothing was near.
        return channel_ok(channel.channel_id, index, documents=(), scores=(), total=0)

    # Deduplicated but ORDER-PRESERVING: per-segment retrieval yields several rows per
    # asset and they all render from the SAME asset document, so fetching it once per clip
    # would multiply the `mget` by the clip count for no extra information.
    #
    # `dict.fromkeys` rather than a set — a set's iteration order is not stable, and while
    # `fetch_documents` returns a mapping (so results would be unaffected), an unstable
    # request order makes the call unreproducible in a log and in a test.
    refs = list(dict.fromkeys((index, f"{tenant_id}:{asset_id}") for asset_id, _ in ranked))
    try:
        sources = fetch_documents(refs)
    except Exception as exc:  # noqa: BLE001 - the reason travels in the outcome
        return channel_unavailable(
            channel.channel_id,
            index,
            reason=ChannelFailureReason.CHANNEL_ERRORED.value,
            detail=f"could not load documents for {len(refs)} vector hit(s): {exc}",
        )

    documents: list[dict[str, Any]] = []
    scores: list[float | None] = []
    missing = 0
    for asset_id, evidence in ranked:
        source = sources.get(f"{tenant_id}:{asset_id}")
        if source is None:
            # The vector outlived its asset. Counted and logged rather than
            # substituted: a placeholder row would render a deleted asset, and
            # silently shortening the page hides a real inconsistency between the
            # vector plane and the projection.
            missing += 1
            continue
        document = dict(source)
        # `score` on the DOCUMENT, matching what the lexical path's `_item` writes when
        # `include_score` is set. The row's shape must not depend on which lane fetched
        # it: a client that got `score` from one channel and not another would render
        # the same query inconsistently, and the page assembly reads it off the row.
        document["score"] = evidence.score
        document[MOMENT_KEY] = evidence.as_payload()
        # The interval in MILLISECONDS, under the same keys a transcript segment uses.
        #
        # This is what lets a clip row travel the existing moment machinery instead of a
        # parallel one: `merge_moments` finds intervals through these keys, so writing
        # them means abutting clips of one continuous passage merge into a single moment,
        # bounded by the same span ceiling, with the same pagination guarantees — and the
        # widened span rides back out in the overlay because `start_ms`/`end_ms` are
        # already SYNTHESIZED_FIELDS.
        #
        # The document keeps `document_kind: "asset"`. Rewriting it to "segment" would be
        # the tempting shortcut and it breaks the read path: the page re-fetches each row
        # by `PROJECTION_FOR_KIND[document_kind]`, so a clip claiming to be a segment
        # would be looked up in `segment`, where it has no document at all.
        if evidence.start_seconds is not None and evidence.end_seconds is not None:
            document[_START_MS] = int(evidence.start_seconds * 1000)
            document[_END_MS] = int(evidence.end_seconds * 1000)
        documents.append(document)
        scores.append(evidence.score)

    if missing:
        logger.warning(
            "Vector hits had no document in the projection",
            extra={
                "channel_id": channel.channel_id,
                "missing": missing,
                "matched": len(documents),
                "detail": "the vector plane and the projection disagree about these assets",
            },
        )

    return channel_ok(
        channel.channel_id,
        index,
        documents=tuple(documents),
        scores=tuple(scores),
        total=len(documents),
    )
