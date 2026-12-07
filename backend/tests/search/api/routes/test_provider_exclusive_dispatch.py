"""A profile channel that names a deleted provider is served, and says so.

The failure this covers was found in a live environment: a tenant may hold one search
provider, so reconfiguring means delete-then-add, which mints a new id and leaves every
profile channel naming the deleted one. Strict id matching then skipped the lane while
the knowledge base was healthy and fully indexed, the provider read ``ready``, and
nothing appeared in ``degradations`` — a silently empty lane.

"""

from __future__ import annotations

from typing import Any

import pytest
from api.routes import content_search
from domain.channel_execution import ChannelSkipReason
from domain.profile import ChannelKind, SearchChannel


class _Target:
    def __init__(self, channel: SearchChannel) -> None:
        self.channel_id = channel.channel_id
        self.projection = channel.projection
        self.index = "asset-search-000001"
        self.channel = channel
        self.dispatch = False
        self.skip_reason = ""
        self.skip_detail = ""


class _Outcome:
    def __init__(self, channel_id: str) -> None:
        self.channel_id = channel_id
        self.index = "asset-search-000001"
        self.searched = False
        self.documents: list[dict] = []


class _Provider:
    def __init__(self, provider_id: str) -> None:
        self.provider_id = provider_id
        self.queryable = True


def _provider_channel(provider_id: str) -> SearchChannel:
    return SearchChannel(
        channel_id="knowledge-base",
        projection="asset",
        kind=ChannelKind.PROVIDER,
        provider_id=provider_id,
        retrieve_depth=10,
    )


@pytest.fixture
def fan_out(monkeypatch: pytest.MonkeyPatch):
    """Run the fan-out with the provider lane stubbed, returning what it was handed."""
    seen: dict[str, Any] = {}

    def _run(*, channel_provider_id: str, active_provider_id: str | None):
        import sys
        import types

        import infra

        provider_store = types.SimpleNamespace(
            get_active_provider=lambda _tenant: (
                _Provider(active_provider_id) if active_provider_id else None
            )
        )
        monkeypatch.setattr(infra, "provider_store", provider_store, raising=False)
        monkeypatch.setitem(sys.modules, "infra.provider_store", provider_store)

        def _retrieve_provider_channel(channel, matching, **kwargs):
            seen["matching"] = matching
            seen["channel"] = channel
            outcome = _Outcome(channel.channel_id)
            outcome.searched = True
            return outcome

        monkeypatch.setitem(
            sys.modules,
            "infra.provider_retrieval",
            types.SimpleNamespace(retrieve_provider_channel=_retrieve_provider_channel),
        )
        monkeypatch.setitem(
            sys.modules, "infra.bedrock_kb_gateway", types.SimpleNamespace(retrieve=lambda **k: [])
        )
        monkeypatch.setitem(
            sys.modules,
            "infra.query_embedding_gateway",
            types.SimpleNamespace(
                embed_query=lambda *a, **k: [0.0],
                embed_query_with_source=lambda *a, **k: ([0.0], "model"),
            ),
        )
        monkeypatch.setitem(
            sys.modules,
            "infra.vector_retrieval",
            types.SimpleNamespace(retrieve_vector_channel=lambda *a, **k: _Outcome("v")),
        )
        monkeypatch.setitem(
            sys.modules,
            "infra.vector_route_gateway",
            types.SimpleNamespace(query_route=lambda *a, **k: []),
        )

        channel = _provider_channel(channel_provider_id)
        target = _Target(channel)
        rebound: list[tuple[str, str]] = []
        outcomes = content_search._retrieve_semantic_outcomes(
            (_Outcome("knowledge-base"),),
            (target,),
            query_text="eagle",
            tenant_id="t",
            semantic_requested=True,
            rebound_providers=rebound,
        )
        return seen, rebound, outcomes

    return _run


class TestDanglingProviderBinding:
    def test_a_live_named_provider_serves_its_own_lane(self, fan_out) -> None:
        seen, rebound, _outcomes = fan_out(channel_provider_id="sp-1", active_provider_id="sp-1")

        assert seen["matching"] is not None
        assert seen["matching"].provider_id == "sp-1"
        # Nothing was substituted, so nothing is reported.
        assert rebound == []

    def test_a_deleted_named_provider_is_served_by_the_active_one(self, fan_out) -> None:
        seen, rebound, _outcomes = fan_out(
            channel_provider_id="sp-deleted", active_provider_id="sp-new"
        )

        assert seen["matching"] is not None
        assert seen["matching"].provider_id == "sp-new"

    def test_the_substitution_names_the_stale_id(self, fan_out) -> None:
        """Named, not counted: the stale id is the value a profile edit would replace."""
        _seen, rebound, _outcomes = fan_out(
            channel_provider_id="sp-deleted", active_provider_id="sp-new"
        )

        assert rebound == [("knowledge-base", "sp-deleted")]

    def test_no_provider_at_all_leaves_the_lane_unserved(self, fan_out) -> None:
        """A tenant with no provider has nothing to substitute, and must not pretend."""
        seen, rebound, _outcomes = fan_out(
            channel_provider_id="sp-deleted", active_provider_id=None
        )

        assert seen["matching"] is None
        assert rebound == []


class TestProviderExclusiveSkips:
    def test_a_vector_lane_is_skipped_before_the_embed(self, monkeypatch) -> None:
        """The embed is the cost, so an excluded lane must not pay it."""
        import sys
        import types

        embedded: list[str] = []
        monkeypatch.setitem(
            sys.modules,
            "infra.query_embedding_gateway",
            types.SimpleNamespace(
                embed_query=lambda text, *a, **k: (embedded.append(text), [0.0])[1],
                embed_query_with_source=lambda text, *a, **k: (
                    (embedded.append(text), [0.0])[1],
                    "model",
                ),
            ),
        )
        monkeypatch.setitem(
            sys.modules,
            "infra.vector_retrieval",
            types.SimpleNamespace(retrieve_vector_channel=lambda *a, **k: _Outcome("v")),
        )
        monkeypatch.setitem(
            sys.modules,
            "infra.vector_route_gateway",
            types.SimpleNamespace(query_route=lambda *a, **k: []),
        )

        vector = SearchChannel(
            channel_id="video-visual",
            projection="asset",
            kind=ChannelKind.VECTOR,
            route_alias="video-visual-segment",
            model_id="m",
            dimensions=4,
        )
        outcomes = content_search._retrieve_semantic_outcomes(
            (_Outcome("video-visual"),),
            (_Target(vector),),
            query_text="eagle",
            tenant_id="t",
            semantic_requested=True,
            relevance_channel_ids=frozenset({"knowledge-base"}),
        )

        assert embedded == []
        assert outcomes[0].reason == ChannelSkipReason.PROVIDER_EXCLUSIVE.value
