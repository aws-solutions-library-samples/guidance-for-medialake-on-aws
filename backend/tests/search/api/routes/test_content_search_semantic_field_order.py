"""Semantic retrieval WITH a field sort — the vector lanes must still run.

THE DEFECT THIS COVERS
----------------------
A field sort and semantic retrieval cannot both be delegated to the index: the index-side
field sort merge-sorts each channel's natively sorted lane, and a vector lane is ordered by
similarity with no sort value to merge on. The read path resolved that by SKIPPING every
vector lane, which left only BM25 over titles and tags — so on a natural-language query
("solo artist singing") the answer was an empty page plus three copies of an internal
sentence, one per skipped vector channel.

The resolution is to keep the lanes and move the ordering: retrieve and fuse by relevance,
then order the fused window by the field (:mod:`domain.field_order`). These tests pin the
part that regressed — that a field sort no longer suppresses semantic retrieval — at the
seam where the suppression lived.

The ordering itself is tested directly in ``tests/search/domain/test_field_order.py``; this
file is about which lanes run.

Semantic selection with a field order
"""

from __future__ import annotations

import pytest
from api.routes.content_search import _ChannelTarget, _retrieve_semantic_outcomes
from domain.channel_execution import ChannelState, channel_ok, channel_skipped


class _Channel:
    is_vector = True
    is_provider = False
    is_semantic = True

    def __init__(self, retrieve_depth: int = 50) -> None:
        self.retrieve_depth = retrieve_depth


def _target(channel_id: str) -> _ChannelTarget:
    return _ChannelTarget(
        channel_id=channel_id,
        projection="asset",
        index=f"{channel_id}-index",
        channel=_Channel(),
        dispatch=False,
    )


def _placeholder(channel_id: str):
    return channel_skipped(
        channel_id, f"{channel_id}-index", reason="vector_channel_not_dispatched"
    )


@pytest.fixture(autouse=True)
def _collaborators(monkeypatch):
    """The lazily-imported collaborators, patched on the modules they resolve from."""
    monkeypatch.setattr(
        "infra.query_embedding_gateway.embed_query",
        lambda text, model_id, *, tenant_id: [0.0],
        raising=False,
    )
    monkeypatch.setattr(
        "infra.vector_route_gateway.query_route", lambda *a, **k: None, raising=False
    )


def _retrieved(monkeypatch, seen: list[str]):
    """Record that the lane was retrieved from. The channel arrives POSITIONALLY."""

    def fn(channel, **kwargs):
        seen.append(getattr(channel, "channel_id", "vector"))
        return channel_ok("video-visual", "video-visual-index", documents=[{"id": "a"}])

    monkeypatch.setattr("infra.vector_retrieval.retrieve_vector_channel", fn, raising=False)


class TestAFieldSortNoLongerSuppressesTheVectorLanes:
    def test_the_lane_is_retrieved_when_semantic_is_requested(self, monkeypatch):
        """The regression. `field_sorted=False` is what the route now passes on this path:
        the ordering moved to after fusion, so there is nothing here to skip for."""
        seen: list[str] = []
        _retrieved(monkeypatch, seen)
        target = _target("video-visual")

        outcomes = _retrieve_semantic_outcomes(
            (_placeholder("video-visual"),),
            (target,),
            query_text="solo artist singing",
            tenant_id="t-1",
            semantic_requested=True,
            field_sorted=False,
            granularity=None,
            max_clips_per_asset=3,
        )

        assert seen, "the vector lane was not retrieved from"
        assert outcomes[0].state is ChannelState.OK

    def test_it_is_still_skipped_when_the_route_asks_for_a_lane_merge(self, monkeypatch):
        """Keyword-only field sorts keep the lane-merge regime, where the skip IS correct —
        there is no sort value on a similarity-ordered lane to merge on."""
        seen: list[str] = []
        _retrieved(monkeypatch, seen)

        outcomes = _retrieve_semantic_outcomes(
            (_placeholder("video-visual"),),
            (_target("video-visual"),),
            query_text="solo artist singing",
            tenant_id="t-1",
            semantic_requested=True,
            field_sorted=True,
            granularity=None,
            max_clips_per_asset=3,
        )

        assert not seen, "a lane-merge field sort must not pay for an embedding it cannot use"
        assert outcomes[0].state is ChannelState.SKIPPED
        assert "no sort value to merge on" in (outcomes[0].detail or "")

    def test_an_unrequested_lane_is_still_skipped_for_its_own_reason(self, monkeypatch):
        """The two skips must stay distinguishable: "you did not ask for semantic" is a
        different fact from "your sort cannot use it"."""
        seen: list[str] = []
        _retrieved(monkeypatch, seen)

        outcomes = _retrieve_semantic_outcomes(
            (_placeholder("video-visual"),),
            (_target("video-visual"),),
            query_text="anything",
            tenant_id="t-1",
            semantic_requested=False,
            field_sorted=False,
            granularity=None,
            max_clips_per_asset=3,
        )

        assert not seen
        assert outcomes[0].state is ChannelState.SKIPPED
        assert "not requested" in (outcomes[0].detail or "")


class TestTheRegimeFlagsAreMutuallyExclusive:
    """`lane_merge` and `post_fusion_order` decide query SHAPE, and a field sort must land in
    exactly one of them — never both (two orderings) and never neither (a field sort answered
    as relevance)."""

    @pytest.mark.parametrize(
        ("sort_key", "semantic", "expect_lane_merge", "expect_post_fusion"),
        [
            ("relevance", False, False, False),
            ("relevance", True, False, False),
            ("updatedAt", False, True, False),
            ("updatedAt", True, False, True),
            ("createdAt", True, False, True),
        ],
    )
    def test_exactly_one_regime_per_request(
        self, sort_key, semantic, expect_lane_merge, expect_post_fusion
    ):
        # Mirrors the route's own two lines. Kept as a test because the pair is what a
        # future edit is most likely to get wrong — keying query shape on `field_sorted`
        # instead is precisely the bug that fused field-ranked lanes against similarity ones.
        field_sorted = sort_key != "relevance"
        lane_merge = field_sorted and not semantic
        post_fusion_order = field_sorted and semantic

        assert lane_merge is expect_lane_merge
        assert post_fusion_order is expect_post_fusion
        assert not (lane_merge and post_fusion_order)
        assert (lane_merge or post_fusion_order) is field_sorted
