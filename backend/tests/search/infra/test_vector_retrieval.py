"""Semantic retrieval for a vector channel: embed, query the route, join, rank.

The interesting behaviour here is not the happy path — it is what each failure looks
like. A vector channel has three collaborators (the embedder, the route, the
projection) and any of them can be unreachable while the others answer. The contract
being tested is that a lane which could not run is never spelled as a lane that
matched nothing: fusion would happily fuse an empty list for a bad reason, the counts
would be lower and plausible, and the page would render.
"""

from __future__ import annotations

from typing import Any

import pytest
from domain.channel_execution import ChannelState
from domain.profile import ChannelKind, SearchChannel, SemanticGranularity
from infra.vector_retrieval import (
    MOMENT_KEY,
    collapse_to_assets,
    expand_to_moments,
    retrieve_vector_channel,
)

TENANT = "t-1"
INDEX = "asset-search-read"
MARENGO = "twelvelabs.marengo-embed-3-0-v1:0"


def _channel(**overrides: Any) -> SearchChannel:
    fields: dict[str, Any] = {
        "channel_id": "video-text",
        "projection": "asset",
        "kind": ChannelKind.VECTOR,
        "route_alias": "video-text-segment",
        "model_id": MARENGO,
        "model_version": "3.0",
        "dimensions": 4,
        "retrieve_depth": 10,
    }
    fields.update(overrides)
    return SearchChannel(**fields)


def _hit(asset_id: str, score: float, start: float = 0.0, end: float = 5.0, **extra: Any):
    hit = {
        "key": f"{asset_id}#seg:{int(start * 1000)}-{int(end * 1000)}",
        "assetId": asset_id,
        "score": score,
        "startSeconds": start,
        "endSeconds": end,
        "representation": "text",
        "modality": "video",
    }
    hit.update(extra)
    return hit


def _retrieve(
    channel: SearchChannel | None = None,
    *,
    query_text: str = "a fire truck",
    embed=None,
    route=None,
    documents=None,
    granularity: SemanticGranularity = SemanticGranularity.SEGMENT,
    max_clips_per_asset: int = 15,
):
    return retrieve_vector_channel(
        channel or _channel(),
        query_text=query_text,
        tenant_id=TENANT,
        index=INDEX,
        k=10,
        embed_query=embed or (lambda _text, _model: [0.1, 0.2, 0.3, 0.4]),
        query_route=route or (lambda **_kw: []),
        fetch_documents=documents or (lambda refs: {}),
        granularity=granularity,
        max_clips_per_asset=max_clips_per_asset,
    )


class TestCollapseToAssets:
    def test_it_keeps_the_best_clip_per_asset(self) -> None:
        """MAX, not sum or mean.

        Summing would rank a long video with many mediocre clips above a short one
        with a perfect match — length would become relevance. Mean would punish a
        long asset for the clips that did not match, when "contains this moment" is
        satisfied by one that does.
        """
        ranked = collapse_to_assets(
            [
                _hit("a-1", 0.40, 0.0, 5.0),
                _hit("a-1", 0.91, 5.0, 10.0),
                _hit("a-1", 0.55, 10.0, 15.0),
            ],
            route_alias="video-text-segment",
        )

        assert len(ranked) == 1
        asset_id, evidence = ranked[0]
        assert asset_id == "a-1"
        assert evidence.score == 0.91
        # The evidence is the WINNING clip's span, not the first clip's.
        assert (evidence.start_seconds, evidence.end_seconds) == (5.0, 10.0)
        assert evidence.clip_count == 3

    def test_it_orders_assets_by_their_best_clip(self) -> None:
        ranked = collapse_to_assets(
            [_hit("a-low", 0.30), _hit("a-high", 0.95), _hit("a-mid", 0.60)],
            route_alias="r",
        )
        assert [asset_id for asset_id, _ in ranked] == ["a-high", "a-mid", "a-low"]

    def test_a_hit_with_no_asset_is_dropped(self) -> None:
        """Unjoinable: there is no document to render for it."""
        ranked = collapse_to_assets(
            [_hit("", 0.99), _hit("a-1", 0.5)],
            route_alias="r",
        )
        assert [asset_id for asset_id, _ in ranked] == ["a-1"]

    def test_no_hits_is_an_empty_ranking(self) -> None:
        assert collapse_to_assets([], route_alias="r") == []


class TestRetrieveVectorChannel:
    def test_the_happy_path_joins_documents_in_vector_rank_order(self) -> None:
        route_calls: list[dict] = []

        def route(**kwargs):
            route_calls.append(kwargs)
            return [_hit("a-2", 0.62), _hit("a-1", 0.93, 11.5, 17.2)]

        def documents(refs):
            assert refs == [(INDEX, f"{TENANT}:a-1"), (INDEX, f"{TENANT}:a-2")]
            return {
                f"{TENANT}:a-1": {"asset_id": "a-1", "title": "First"},
                f"{TENANT}:a-2": {"asset_id": "a-2", "title": "Second"},
            }

        outcome = _retrieve(route=route, documents=documents)

        assert outcome.state is ChannelState.OK
        assert [d["asset_id"] for d in outcome.documents] == ["a-1", "a-2"]
        assert outcome.scores == (0.93, 0.62)
        assert outcome.total == 2
        # The route is queried by ALIAS with the tenant, never by index name.
        assert route_calls[0]["alias"] == "video-text-segment"
        assert route_calls[0]["tenant_id"] == TENANT

    def test_it_attaches_the_moment_evidence_to_each_row(self) -> None:
        """Without it a semantic result is unexplainable.

        The asset document is shared with the lexical channels, so a row that came
        back because a clip matched has to be distinguishable from one that came back
        because its title did — "why is this here?" needs an answer in the payload.
        """

        def route(**_kw):
            return [_hit("a-1", 0.93, 11.5, 17.2)]

        outcome = _retrieve(
            route=route,
            documents=lambda refs: {f"{TENANT}:a-1": {"asset_id": "a-1"}},
        )

        moment = outcome.documents[0][MOMENT_KEY]
        assert moment["score"] == 0.93
        assert moment["startSeconds"] == 11.5
        assert moment["endSeconds"] == 17.2
        assert moment["representation"] == "text"
        assert moment["routeAlias"] == "video-text-segment"
        assert moment["clipCount"] == 1

    def test_each_row_carries_score_like_a_lexical_row_does(self) -> None:
        """The row's shape must not depend on which lane fetched it.

        The lexical path writes `score` onto the document (`_item`, when
        `include_score` is set) and the page assembly reads it from there. A vector row
        without it is dropped on the way to the page — which presented as three
        channels reporting `ok` with a document each, `semantic.applied: true`, and an
        empty result list.
        """
        outcome = _retrieve(
            route=lambda **_kw: [_hit("a-1", 0.93)],
            documents=lambda refs: {f"{TENANT}:a-1": {"asset_id": "a-1"}},
        )

        assert outcome.documents[0]["score"] == 0.93
        # And still reported on the outcome, positionally aligned, for fusion.
        assert outcome.scores == (0.93,)

    def test_it_embeds_with_the_channels_model_not_a_default(self) -> None:
        """A query embedded by another encoder yields cosine scores that are numbers
        without being distances: it ranks confidently and wrongly, and nothing in the
        results reveals it."""
        seen: list[tuple[str, str]] = []

        def embed(text, model_id):
            seen.append((text, model_id))
            return [0.1, 0.2, 0.3, 0.4]

        _retrieve(embed=embed, query_text="a violinist")

        assert seen == [("a violinist", MARENGO)]

    def test_a_channel_with_no_route_is_skipped_not_attempted(self) -> None:
        """SKIPPED, not UNAVAILABLE: the fix is a profile edit, not an operator
        action, and the two states have different owners."""
        outcome = _retrieve(_channel(route_alias=None))

        assert outcome.state is ChannelState.SKIPPED
        assert outcome.reason == "semanticRetrievalUnavailable"
        assert "route_alias" in outcome.detail

    def test_a_channel_with_no_model_is_skipped(self) -> None:
        outcome = _retrieve(_channel(model_id=None))
        assert outcome.state is ChannelState.SKIPPED
        assert "model_id" in outcome.detail

    def test_an_empty_query_is_skipped(self) -> None:
        """An empty query has no direction in the vector space, so there is no
        "nearest" to return — that is not the same as matching nothing."""
        outcome = _retrieve(query_text="   ")
        assert outcome.state is ChannelState.SKIPPED
        assert "query" in outcome.detail

    def test_a_failed_embedding_is_unavailable_never_empty(self) -> None:
        """The core contract. An empty result set here would be indistinguishable
        from an empty corpus, and fusion would fuse it without complaint."""

        def embed(_text, _model):
            raise RuntimeError("bedrock said no")

        outcome = _retrieve(embed=embed)

        assert outcome.state is ChannelState.UNAVAILABLE
        assert outcome.documents == ()
        assert "bedrock said no" in outcome.detail

    def test_a_width_mismatch_is_refused_before_the_route_is_queried(self) -> None:
        """A mismatched width is a well-formed k-NN query that matches nothing, with
        no error at any layer — the single most misleading way for this to fail."""
        queried = []

        outcome = _retrieve(
            embed=lambda _t, _m: [0.1, 0.2],  # channel declares 4
            route=lambda **kw: queried.append(kw) or [],
        )

        assert outcome.state is ChannelState.UNAVAILABLE
        assert "2-dimensional" in outcome.detail
        assert queried == [], "the route must not be queried with a mismatched vector"

    def test_a_failed_route_query_is_unavailable(self) -> None:
        def route(**_kw):
            raise RuntimeError("route 404")

        outcome = _retrieve(route=route)

        assert outcome.state is ChannelState.UNAVAILABLE
        assert "route 404" in outcome.detail

    def test_a_failed_document_fetch_is_unavailable(self) -> None:
        def documents(_refs):
            raise RuntimeError("opensearch down")

        outcome = _retrieve(
            route=lambda **_kw: [_hit("a-1", 0.9)],
            documents=documents,
        )

        assert outcome.state is ChannelState.UNAVAILABLE
        assert "opensearch down" in outcome.detail

    def test_no_nearby_vectors_is_a_genuine_empty_result(self) -> None:
        """Every collaborator answered and nothing was near. THIS is the case that
        should read as empty, and it is the only one."""
        outcome = _retrieve(route=lambda **_kw: [])

        assert outcome.state is ChannelState.OK
        assert outcome.documents == ()
        assert outcome.total == 0

    def test_a_vector_whose_asset_is_gone_shortens_the_page(self) -> None:
        """The vector plane and the projection can disagree.

        A placeholder row would render a deleted asset. The row is omitted instead,
        and the omission is logged — silently closing the gap would hide a real
        inconsistency between two stores.
        """
        outcome = _retrieve(
            route=lambda **_kw: [_hit("a-gone", 0.99), _hit("a-here", 0.80)],
            documents=lambda refs: {f"{TENANT}:a-here": {"asset_id": "a-here"}},
        )

        assert outcome.state is ChannelState.OK
        assert [d["asset_id"] for d in outcome.documents] == ["a-here"]
        assert outcome.scores == (0.80,)

    def test_scores_stay_aligned_with_documents(self) -> None:
        """A ragged pair raises IndexError on page 3 of one tenant's corpus and
        nowhere else."""
        outcome = _retrieve(
            route=lambda **_kw: [_hit("a-1", 0.9), _hit("a-2", 0.8), _hit("a-3", 0.7)],
            documents=lambda refs: {
                f"{TENANT}:a-1": {"asset_id": "a-1"},
                f"{TENANT}:a-3": {"asset_id": "a-3"},
            },
        )

        assert len(outcome.documents) == len(outcome.scores) == 2
        assert outcome.scores == (0.9, 0.7)


class TestScoreSemantics:
    def test_a_clip_count_survives_the_collapse(self) -> None:
        """The row shows one asset and one span, but the fact that several clips
        matched is not thrown away — a renderer can say "3 moments"."""
        outcome = _retrieve(
            route=lambda **_kw: [
                _hit("a-1", 0.5, 0.0, 5.0),
                _hit("a-1", 0.9, 5.0, 10.0),
                _hit("a-1", 0.7, 10.0, 15.0),
            ],
            documents=lambda refs: {f"{TENANT}:a-1": {"asset_id": "a-1"}},
        )

        assert outcome.documents[0][MOMENT_KEY]["clipCount"] == 3
        assert outcome.documents[0][MOMENT_KEY]["score"] == 0.9

    @pytest.mark.parametrize("bad_score", [None, ""])
    def test_a_missing_score_reads_as_zero_rather_than_raising(self, bad_score) -> None:
        """A hit without a score is still a hit; ranking it last is better than
        failing the whole lane over one malformed row."""
        outcome = _retrieve(
            route=lambda **_kw: [{"assetId": "a-1", "score": bad_score}],
            documents=lambda refs: {f"{TENANT}:a-1": {"asset_id": "a-1"}},
        )

        assert outcome.state is ChannelState.OK
        assert outcome.scores == (0.0,)


class TestExpandToMoments:
    """One row per CLIP, which is the default retrieval shape.

    A clip vector carries a time span, so a semantic match is always a match at a moment.
    Collapsing to one row per asset computes that span and then discards it, which leaves a
    user to scrub a 90-minute programme for the six seconds that actually matched.
    """

    def test_every_clip_becomes_its_own_entry(self) -> None:
        hits = [
            _hit("a-1", 0.90, 0.0, 5.0),
            _hit("a-1", 0.80, 10.0, 15.0),
            _hit("a-2", 0.70, 3.0, 8.0),
        ]

        expanded = expand_to_moments(hits, route_alias="r", max_clips_per_asset=15)

        assert len(expanded) == 3, "collapsing would give 2"
        assert [asset for asset, _ in expanded] == ["a-1", "a-1", "a-2"]
        assert [e.start_seconds for _a, e in expanded] == [0.0, 10.0, 3.0]

    def test_entries_are_ordered_by_score_across_assets(self) -> None:
        """Fusion consumes a RANKED list, so grouping by asset would hand it an order that
        no longer reflects similarity."""
        hits = [
            _hit("a-1", 0.20, 0.0, 5.0),
            _hit("a-2", 0.95, 0.0, 5.0),
            _hit("a-1", 0.60, 5.0, 10.0),
        ]

        expanded = expand_to_moments(hits, route_alias="r", max_clips_per_asset=15)

        assert [round(e.score, 2) for _a, e in expanded] == [0.95, 0.60, 0.20]

    def test_the_order_is_stable_when_scores_tie(self) -> None:
        """Ties are REAL here — several clips of one continuous passage often score the
        same to float precision. An unstable order among them would reshuffle the page and,
        worse, change which clips end up merging together."""
        hits = [
            _hit("a-2", 0.5, 10.0, 15.0),
            _hit("a-1", 0.5, 5.0, 10.0),
            _hit("a-1", 0.5, 0.0, 5.0),
        ]

        once = expand_to_moments(hits, route_alias="r", max_clips_per_asset=15)
        twice = expand_to_moments(list(reversed(hits)), route_alias="r", max_clips_per_asset=15)

        assert [(a, e.start_seconds) for a, e in once] == [
            ("a-1", 0.0),
            ("a-1", 5.0),
            ("a-2", 10.0),
        ]
        assert once == twice, "input order must not change the output order"

    def test_clip_count_is_the_assets_total_not_the_kept_count(self) -> None:
        """Context rather than provenance: "this programme matched at 12 moments, here are
        the ones you can see". Reporting the kept count instead would make a capped or
        merged row imply the asset matched exactly that many times."""
        hits = [_hit("a-1", 0.9 - i * 0.01, i * 5.0, (i + 1) * 5.0) for i in range(6)]

        expanded = expand_to_moments(hits, route_alias="r", max_clips_per_asset=2)

        assert len(expanded) == 2, "the cap kept two"
        assert {e.clip_count for _a, e in expanded} == {6}, "but six matched"

    def test_a_hit_with_no_asset_is_skipped_not_guessed(self) -> None:
        """Unjoinable: there is no document to render it from."""
        hits = [_hit("a-1", 0.9), {"score": 0.99, "startSeconds": 0.0, "endSeconds": 5.0}]

        expanded = expand_to_moments(hits, route_alias="r", max_clips_per_asset=15)

        assert [a for a, _e in expanded] == ["a-1"]

    def test_no_hits_yields_nothing(self) -> None:
        assert expand_to_moments([], route_alias="r", max_clips_per_asset=15) == []


class TestTheClipCapBoundsFusionsInput:
    """``max_clips_per_asset`` protects the fusion budget, and is NOT the diversity cap.

    ``apply_diversity_cap`` limits the rows a user SEES and runs after fusion. This bound
    limits what fusion is ASKED to consider — without it one heavily-clipped video can
    consume the whole ``fusion.depth`` and starve the lexical lanes of the slots they
    needed to be fused at all, after which the diversity cap trims the survivors and the
    page looks reasonable while the rows that lost are ones no cap ever saw.
    """

    def test_it_keeps_the_highest_scoring_clips(self) -> None:
        """Truncating in arrival order would keep whichever the k-NN happened to return
        first, which is not a ranking."""
        hits = [
            _hit("a-1", 0.10, 0.0, 5.0),
            _hit("a-1", 0.90, 5.0, 10.0),
            _hit("a-1", 0.50, 10.0, 15.0),
        ]

        expanded = expand_to_moments(hits, route_alias="r", max_clips_per_asset=2)

        assert [round(e.score, 2) for _a, e in expanded] == [0.90, 0.50]

    def test_it_is_applied_per_asset_not_across_the_window(self) -> None:
        """A cap on the whole window would let one asset's clips push another asset out of
        the results entirely, which is the opposite of what a per-asset bound is for."""
        hits = [_hit("a-1", 0.9, i * 5.0, (i + 1) * 5.0) for i in range(4)]
        hits += [_hit("a-2", 0.4, i * 5.0, (i + 1) * 5.0) for i in range(4)]

        expanded = expand_to_moments(hits, route_alias="r", max_clips_per_asset=2)

        per_asset: dict[str, int] = {}
        for asset_id, _evidence in expanded:
            per_asset[asset_id] = per_asset.get(asset_id, 0) + 1
        assert per_asset == {"a-1": 2, "a-2": 2}

    def test_a_cap_of_one_is_not_the_same_as_collapsing(self) -> None:
        """Both yield one row per asset, but the clip row still carries its INTERVAL —
        which is the whole difference between "this asset matched" and "this asset matched
        here"."""
        hits = [_hit("a-1", 0.9, 30.0, 35.0), _hit("a-1", 0.1, 0.0, 5.0)]

        expanded = expand_to_moments(hits, route_alias="r", max_clips_per_asset=1)

        assert len(expanded) == 1
        assert expanded[0][1].start_seconds == 30.0


class TestGranularitySelectsTheRetrievalShape:
    def _documents(self, refs):
        assert refs == [(INDEX, f"{TENANT}:a-1")], "one asset, so one fetch"
        return {f"{TENANT}:a-1": {"asset_id": "a-1", "doc_id": "a-1", "title": "Only"}}

    def _route(self, **_kw):
        return [
            _hit("a-1", 0.90, 0.0, 5.0),
            _hit("a-1", 0.60, 20.0, 25.0),
        ]

    def test_segment_granularity_returns_one_row_per_clip(self) -> None:
        outcome = _retrieve(
            route=self._route,
            documents=self._documents,
            granularity=SemanticGranularity.SEGMENT,
        )

        assert outcome.state is ChannelState.OK
        assert outcome.total == 2, "two moments of one asset"
        assert [d[MOMENT_KEY]["startSeconds"] for d in outcome.documents] == [0.0, 20.0]

    def test_asset_granularity_returns_one_row_per_asset(self) -> None:
        """The older behaviour, kept reachable: a profile whose corpus is short assets
        gains nothing from intervals, and a setting that cannot be turned back is a
        migration rather than a choice."""
        outcome = _retrieve(
            route=self._route,
            documents=self._documents,
            granularity=SemanticGranularity.ASSET,
        )

        assert outcome.total == 1
        assert outcome.documents[0][MOMENT_KEY]["startSeconds"] == 0.0, "the BEST clip"

    def test_the_asset_document_is_fetched_once_for_all_its_moments(self) -> None:
        """Several moments of one asset render from the SAME asset document, so fetching it
        per clip would multiply the `mget` by the moment count for no extra information.
        The assertion lives in `_documents`, which fails if a duplicate ref appears."""
        outcome = _retrieve(
            route=self._route,
            documents=self._documents,
            granularity=SemanticGranularity.SEGMENT,
        )

        assert outcome.total == 2
        assert [d["asset_id"] for d in outcome.documents] == ["a-1", "a-1"]


class TestClipRowsCarryTheIntervalTheMergeReadsOn:
    """The mechanism that lets a clip row travel the EXISTING moment machinery.

    ``merge_moments`` finds intervals through ``start_ms``/``end_ms``, so writing them is
    what makes abutting clips of one continuous passage merge into a single moment — with
    the same span ceiling and the same pagination guarantees as a transcript moment,
    instead of a second parallel mechanism that has to agree with the first.
    """

    def _outcome(self, *, start: float = 12.5, end: float = 18.25):
        def route(**_kw):
            return [_hit("a-1", 0.8, start, end)]

        def documents(_refs):
            return {f"{TENANT}:a-1": {"asset_id": "a-1", "doc_id": "a-1"}}

        return _retrieve(route=route, documents=documents)

    def test_the_interval_is_written_in_milliseconds(self) -> None:
        document = self._outcome().documents[0]

        assert document["start_ms"] == 12_500
        assert document["end_ms"] == 18_250

    def test_the_seconds_are_kept_alongside_for_the_player(self) -> None:
        """Milliseconds for the merge, seconds for the client. Not a duplicate: the merge
        works in integer ms so two intervals cannot fail to compare exactly, and a player
        seeks in seconds."""
        document = self._outcome().documents[0]

        assert document[MOMENT_KEY]["startSeconds"] == 12.5
        assert document[MOMENT_KEY]["endSeconds"] == 18.25

    def test_the_document_kind_is_not_rewritten_to_segment(self) -> None:
        """The tempting shortcut, and it breaks the read path.

        The page re-fetches every row by ``PROJECTION_FOR_KIND[document_kind]``. A clip
        claiming to be a segment would be looked up in ``segment``, where it has no
        document at all — so the row would vanish on the way back out.
        """
        document = self._outcome().documents[0]

        assert document.get("document_kind") != "segment"

    def test_a_clip_with_no_span_gets_no_interval(self) -> None:
        """A route that omits the span cannot be given one. Defaulting to 0 would place
        every such clip at the head of the timeline and merge them all together."""

        def route(**_kw):
            return [{"assetId": "a-1", "score": 0.8, "representation": "text"}]

        def documents(_refs):
            return {f"{TENANT}:a-1": {"asset_id": "a-1", "doc_id": "a-1"}}

        document = _retrieve(route=route, documents=documents).documents[0]

        assert "start_ms" not in document
        assert "end_ms" not in document


class TestQueryModelReference:
    def test_a_channel_with_no_provider_embeds_through_bedrock_unchanged(self) -> None:
        from domain.profile import ChannelKind, SearchChannel
        from infra.vector_retrieval import query_model_reference

        channel = SearchChannel(
            channel_id="v", projection="asset", kind=ChannelKind.VECTOR, model_id="m-1"
        )
        assert query_model_reference(channel) == "m-1"

    def test_a_twelvelabs_channel_is_qualified(self) -> None:
        from domain.profile import ChannelKind, SearchChannel
        from infra.vector_retrieval import query_model_reference

        channel = SearchChannel(
            channel_id="v",
            projection="asset",
            kind=ChannelKind.VECTOR,
            model_id="marengo3.5",
            model_provider_id="twelvelabs",
        )
        assert query_model_reference(channel) == "twelvelabs/marengo3.5"
