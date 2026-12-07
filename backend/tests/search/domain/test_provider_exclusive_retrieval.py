"""Provider-backed retrieval: the provider ranks alone, the lexical lane constrains.

Covers the three halves of provider-exclusive retrieval that can each fail independently and silently:

* which channels are allowed to produce relevance (and that the default is unchanged);
* that a filter still narrows a provider-only result set, via the constraint fetcher;
* that the field survives ``executable_view``, which reconstructs the profile and would
  otherwise revert the mode to its default between the store and the query.

"""

from __future__ import annotations

from typing import Any

import pytest
from domain.field_binding import BindingSet
from domain.profile import (
    ChannelKind,
    RetrievalMode,
    SearchChannel,
    SearchProfile,
    executable_view,
)


def _lexical(channel_id: str = "asset", projection: str = "asset") -> SearchChannel:
    return SearchChannel(channel_id=channel_id, projection=projection, kind=ChannelKind.LEXICAL)


def _vector(channel_id: str = "video-visual") -> SearchChannel:
    return SearchChannel(
        channel_id=channel_id,
        projection="asset",
        kind=ChannelKind.VECTOR,
        route_alias=f"{channel_id}-segment",
        model_id="twelvelabs.marengo-embed-3-0-v1:0",
        dimensions=512,
    )


def _provider(channel_id: str = "knowledge-base") -> SearchChannel:
    return SearchChannel(
        channel_id=channel_id,
        projection="asset",
        kind=ChannelKind.PROVIDER,
        provider_id="sp-1",
    )


def _profile(mode: RetrievalMode, *channels: SearchChannel) -> SearchProfile:
    return SearchProfile(
        profile_id="p",
        tenant_id="t",
        name="P",
        channels=channels,
        retrieval_mode=mode,
    )


class TestRelevanceAndConstraintSplit:
    def test_default_mode_ranks_from_every_channel(self) -> None:
        """The shipped behaviour, asserted so adding the field cannot have changed it."""
        profile = _profile(RetrievalMode.CHANNELS, _lexical(), _vector(), _provider())

        assert profile.is_provider_exclusive is False
        assert profile.relevance_channels() == profile.channels
        # Nothing is constraint-only: every channel applies the filters to its own
        # retrieval, so there is no separate set to intersect against.
        assert profile.constraint_channels() == ()

    def test_provider_mode_ranks_from_the_provider_alone(self) -> None:
        provider = _provider()
        profile = _profile(RetrievalMode.PROVIDER, _lexical(), _vector(), provider)

        assert profile.is_provider_exclusive is True
        assert profile.relevance_channels() == (provider,)

    def test_provider_mode_keeps_lexical_channels_as_constraints(self) -> None:
        """Kept, not dropped: the facet counts and the admitted set both come from them."""
        asset, segment = _lexical(), _lexical("segment", "segment")
        profile = _profile(RetrievalMode.PROVIDER, asset, segment, _vector(), _provider())

        assert profile.constraint_channels() == (asset, segment)
        # A constraint channel is never also a relevance channel — that overlap is what
        # would put its rows back into the ranking through the other door.
        assert set(profile.constraint_channels()).isdisjoint(profile.relevance_channels())

    def test_provider_mode_without_a_provider_channel_ranks_from_nothing(self) -> None:
        """Empty, NOT a fallback to the other lanes.

        Falling back would answer a different question than the operator asked and look
        like success while doing it.
        """
        profile = _profile(RetrievalMode.PROVIDER, _lexical(), _vector())

        assert profile.relevance_channels() == ()


class TestModeSurvivesReconstruction:
    def test_executable_view_preserves_the_retrieval_mode(self) -> None:
        """``executable_view`` rebuilds the profile; a dropped field reverts at query time.

        This is the failure the mirror guard caught during development: every layer
        reported the stored mode correctly while the query path fused every channel,
        because the reconstruction defaulted the field.
        """
        profile = _profile(RetrievalMode.PROVIDER, _lexical(), _provider())

        runnable, _degradations = executable_view(profile, BindingSet({}))

        assert runnable.retrieval_mode is RetrievalMode.PROVIDER
        assert runnable.is_provider_exclusive is True


_ASSETS = "assets_tnt_0000000000000001_read"


def _caller_filters(body: dict) -> list:
    """The caller's clauses: content_indexes nests the caller's query under ``bool.must``."""
    return body["query"]["bool"]["must"][0]["bool"]["filter"]


class _Client:
    """Records the body it was handed and replays a canned hit list."""

    def __init__(self, admitted: list[str]) -> None:
        self.admitted = admitted
        self.body: dict[str, Any] | None = None
        self.index: str | None = None
        self.mget_calls = 0

    def search(self, *, index: str, body: dict) -> dict:
        self.index = index
        self.body = body
        return {
            "hits": {
                "hits": [
                    {"_id": doc_id, "_source": {"asset_id": doc_id}} for doc_id in self.admitted
                ]
            }
        }

    def mget(self, *, body: dict) -> dict:
        self.mget_calls += 1
        return {
            "docs": [
                {"_id": d["_id"], "found": True, "_source": {"asset_id": d["_id"]}}
                for d in body["docs"]
            ]
        }


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch):
    from infra import search_gateway

    def _install(admitted: list[str]) -> tuple[Any, _Client]:
        client = _Client(admitted)
        monkeypatch.setattr(search_gateway, "_client", lambda: client)
        return search_gateway, client

    return _install


class TestConstraintFetcher:
    """``fetch_documents_admitted``: the filter half of a provider-backed profile."""

    def test_documents_the_filters_exclude_are_omitted(self, gateway) -> None:
        search_gateway, _client = gateway(["a"])

        found = search_gateway.fetch_documents_admitted(
            [(_ASSETS, "a"), (_ASSETS, "b")],
            filter_clauses=[{"term": {"asset_type": "image"}}],
        )

        # `b` was asked for and not admitted, so it is absent rather than present-and-empty
        # — the same contract as a document that has been deleted.
        assert set(found) == {"a"}

    def test_the_clauses_are_sent_in_filter_context_with_the_ids(self, gateway) -> None:
        search_gateway, client = gateway(["a"])
        clause = {"term": {"asset_type": "image"}}

        search_gateway.fetch_documents_admitted(
            [(_ASSETS, "a"), (_ASSETS, "b")], filter_clauses=[clause]
        )

        assert client.body is not None
        sent = _caller_filters(client.body)
        assert {"ids": {"values": ["a", "b"]}} in sent
        assert clause in sent
        # Sized to the candidate set: a default size would silently drop candidates past
        # the tenth, which reads as "the filter excluded them".
        assert client.body["size"] == 2

    def test_no_clauses_falls_back_to_the_plain_fetch(self, gateway) -> None:
        """An empty filter list must not become a `search` with different paging."""
        search_gateway, client = gateway([])

        search_gateway.fetch_documents_admitted([(_ASSETS, "a")], filter_clauses=[])

        # The plain by-id fetch: an ``ids`` query and nothing the caller compiled.
        assert client.mget_calls == 0
        assert client.body["query"]["bool"]["must"] == [{"ids": {"values": ["a"]}}]

    def test_duplicate_refs_are_asked_for_once(self, gateway) -> None:
        search_gateway, client = gateway(["a"])

        search_gateway.fetch_documents_admitted(
            [(_ASSETS, "a"), (_ASSETS, "a")],
            filter_clauses=[{"term": {"asset_type": "image"}}],
        )

        assert _caller_filters(client.body)[0] == {"ids": {"values": ["a"]}}

    def test_nothing_requested_makes_no_call(self, gateway) -> None:
        search_gateway, client = gateway([])

        assert search_gateway.fetch_documents_admitted([], filter_clauses=[{"a": 1}]) == {}
        assert client.body is None
        assert client.mget_calls == 0


class TestTheEntityRailStillRanks:
    """Provider exclusivity is a claim about the ASSET rail, not about entities.

    Found in the test deployment, not by a unit test: on a provider-backed profile the
    `#` picker's name lookup returned zero rows while the response counts still reported
    ``byDocumentKind: {"entity": 1}`` — the entity document matched and was then dropped at
    admission, because the entity channel had been demoted to a constraint lane. A managed
    knowledge base embeds viewing proxies; it cannot rank an entity document, so demoting
    that lane did not hand its job to the provider, it deleted the job.
    """

    def test_entity_channel_is_a_relevance_lane_under_provider_mode(self):
        entity = _lexical("entity", projection="entity")
        profile = _profile(RetrievalMode.PROVIDER, _lexical("asset"), entity, _provider())
        relevance = profile.relevance_channels()
        assert entity in relevance, (
            "the entity rail must keep its own relevance under provider exclusivity — the "
            "provider cannot rank entity documents"
        )

    def test_entity_channel_is_not_also_a_constraint_lane(self):
        """Both would intersect entity ids against the provider's asset ids: admits nothing."""
        entity = _lexical("entity", projection="entity")
        profile = _profile(RetrievalMode.PROVIDER, _lexical("asset"), entity, _provider())
        assert entity not in profile.constraint_channels()
        # The asset lexical lane is still the constraint resolver, so filters keep working.
        assert [c.channel_id for c in profile.constraint_channels()] == ["asset"]

    def test_the_asset_lexical_lane_still_does_not_rank(self):
        """The original guarantee is untouched: the provider alone ranks ASSETS."""
        asset = _lexical("asset")
        profile = _profile(RetrievalMode.PROVIDER, asset, _provider())
        assert asset not in profile.relevance_channels()
        assert [c.channel_id for c in profile.relevance_channels()] == ["knowledge-base"]

    def test_channels_mode_is_unchanged(self):
        entity = _lexical("entity", projection="entity")
        profile = _profile(RetrievalMode.CHANNELS, _lexical("asset"), entity)
        assert profile.relevance_channels() == profile.channels
        assert profile.constraint_channels() == ()
