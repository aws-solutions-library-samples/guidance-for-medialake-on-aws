"""Router consultation gating and the profile routing policy.

The router is a model call; the route must not make it when nothing it could say would
apply, and must say WHY it did not, so a profile-weighted page is explicable.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from domain.channel_weighting import (
    WEIGHT_SOURCE_ROUTER,
    WEIGHT_SOURCE_ROUTER_PRIOR,
    resolve_channel_weights,
)
from domain.profile import ChannelKind, FusionSettings, RoutingMode, SearchChannel

_ROUTE = "routes.content_search"


@dataclass
class _Target:
    channel_id: str
    channel: SearchChannel
    dispatch: bool


def _targets(*specs: tuple[str, ChannelKind]) -> list[_Target]:
    return [
        _Target(
            cid,
            SearchChannel(channel_id=cid, projection="asset", kind=kind),
            kind is ChannelKind.LEXICAL,
        )
        for cid, kind in specs
    ]


def _profile(mode: RoutingMode = RoutingMode.REPLACE, *, provider: bool = False):
    return SimpleNamespace(
        is_provider_exclusive=provider, fusion=replace(FusionSettings(), routing_mode=mode)
    )


TWO_LEXICAL = _targets(("asset", ChannelKind.LEXICAL), ("segment", ChannelKind.LEXICAL))
ONE_LEXICAL_ONE_VECTOR = _targets(("asset", ChannelKind.LEXICAL), ("visual", ChannelKind.VECTOR))


@pytest.fixture
def router():
    with patch(f"{_ROUTE}.intent_router_gateway") as gateway:
        gateway.is_enabled.return_value = True
        gateway.route_query.return_value = SimpleNamespace(cached=False, latency_ms=12)
        yield gateway


def _start(profile, targets, *, semantic=False, q="who said it"):
    from routes.content_search import _start_router_consultation

    return _start_router_consultation(
        profile, targets, query_text=q, tenant_id="t-1", semantic_requested=semantic
    )


class TestSkipped:
    @pytest.mark.parametrize(
        ("profile", "targets", "semantic", "reason"),
        [
            (_profile(provider=True), TWO_LEXICAL, False, "providerExclusive"),
            (_profile(RoutingMode.OFF), TWO_LEXICAL, False, "profileRoutingOff"),
            # A vector lane fuses only when semantic retrieval was requested.
            (_profile(), ONE_LEXICAL_ONE_VECTOR, False, "singleChannel"),
        ],
    )
    def test_no_model_call_and_a_reason(self, router, profile, targets, semantic, reason):
        answer, outcome = _start(profile, targets, semantic=semantic).result()
        assert answer is None
        assert outcome == {"outcome": "skipped", "reason": reason}
        router.route_query.assert_not_called()

    def test_deployment_kill_switch(self, router):
        router.is_enabled.return_value = False
        assert _start(_profile(), TWO_LEXICAL).result()[1]["reason"] == "deploymentDisabled"
        router.route_query.assert_not_called()

    def test_empty_query(self, router):
        assert _start(_profile(), TWO_LEXICAL, q="  ").result()[1]["reason"] == "emptyQuery"


class TestConsulted:
    def test_two_fusing_lanes_call_the_router(self, router):
        answer, outcome = _start(_profile(), ONE_LEXICAL_ONE_VECTOR, semantic=True).result()
        assert answer is router.route_query.return_value
        assert outcome == {"outcome": "answered", "latencyMs": 12}

    def test_a_cached_answer_is_reported_as_cached(self, router):
        router.route_query.return_value = SimpleNamespace(cached=True, latency_ms=3)
        assert _start(_profile(), TWO_LEXICAL).result()[1]["outcome"] == "cached"

    def test_none_is_unavailable(self, router):
        router.route_query.return_value = None
        assert _start(_profile(), TWO_LEXICAL).result() == (None, {"outcome": "unavailable"})

    def test_a_raising_router_is_unavailable_not_an_error(self, router):
        router.route_query.side_effect = RuntimeError("boom")
        assert _start(_profile(), TWO_LEXICAL).result() == (None, {"outcome": "unavailable"})


class TestMultiplyMode:
    def test_replace_ignores_the_prior_on_routed_channels(self):
        w = resolve_channel_weights(
            channel_ids=["a", "b"],
            profile_weights={"a": 1.0, "b": 0.25},
            router_weights={"a": 1.0, "b": 1.0},
        )
        assert w.source == WEIGHT_SOURCE_ROUTER
        assert w.weights == {"a": 1.0, "b": 1.0}

    def test_multiply_applies_the_prior_and_recentres(self):
        w = resolve_channel_weights(
            channel_ids=["a", "b", "c"],
            profile_weights={"a": 1.0, "b": 0.25, "c": 0.5},
            router_weights={"a": 1.0, "b": 1.0},
            multiply_prior=True,
        )
        assert w.source == WEIGHT_SOURCE_ROUTER_PRIOR
        # Routed set {a: 1*1, b: 1*0.25} recentred to mean 1.0; c is unrouted and keeps
        # the profile's value.
        assert w.weights["a"] == pytest.approx(1.6)
        assert w.weights["b"] == pytest.approx(0.4)
        assert w.weights["c"] == pytest.approx(0.5)

    def test_routing_mode_round_trips_through_the_profile(self):
        assert FusionSettings().as_dict()["routingMode"] == "replace"
        assert (
            replace(FusionSettings(), routing_mode=RoutingMode.MULTIPLY).as_dict()["routingMode"]
            == "multiply"
        )
