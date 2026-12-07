"""A search embeds its query ONCE, however many vector lanes use the vector.

Measured on a dev environment (2026-11-22): the default profile's three Marengo lanes ran concurrently, each
missed the container cache at the same moment, and every new query made three identical
Marengo calls. The lanes now share one embedding per (model, text), and record where the time
went in the phase timings.
"""

from __future__ import annotations

import threading
import time

import pytest
from api.routes.content_search import _ChannelTarget, _retrieve_semantic_outcomes
from domain.channel_execution import channel_ok, channel_skipped
from domain.phase_timings import PhaseTimings


class _Channel:
    is_vector = True
    is_provider = False
    is_semantic = True
    retrieve_depth = 50

    def __init__(self, model_id: str = "marengo-3") -> None:
        self.model_id = model_id


def _target(channel_id: str, model_id: str = "marengo-3") -> _ChannelTarget:
    return _ChannelTarget(
        channel_id=channel_id,
        projection="asset",
        index=f"{channel_id}-index",
        channel=_Channel(model_id),
        dispatch=False,
    )


def _placeholder(channel_id: str):
    return channel_skipped(
        channel_id, f"{channel_id}-index", reason="vector_channel_not_dispatched"
    )


@pytest.fixture
def embed_calls(monkeypatch):
    calls: list[tuple[str, str]] = []
    lock = threading.Lock()

    def _embed(text, model_id, *, tenant_id):
        with lock:
            calls.append((text, model_id))
        time.sleep(0.05)  # long enough that every lane asks while the first is in flight
        return [0.1, 0.2], "model"

    monkeypatch.setattr(
        "infra.query_embedding_gateway.embed_query_with_source", _embed, raising=False
    )
    monkeypatch.setattr(
        "infra.vector_route_gateway.query_route", lambda *a, **k: None, raising=False
    )

    def _retrieve(channel, **kw):
        vector = kw["embed_query"](kw["query_text"], channel.model_id)
        kw["query_route"](alias="a", vector=vector, k=5, tenant_id="t-1")
        channel_id = kw["index"].removesuffix("-index")
        return channel_ok(channel_id, kw["index"], documents=[{"id": channel_id}])

    monkeypatch.setattr("infra.vector_retrieval.retrieve_vector_channel", _retrieve, raising=False)
    return calls


def test_three_lanes_share_one_embedding(embed_calls):
    lanes = ("visual", "audio", "text")
    timings = PhaseTimings()

    result = _retrieve_semantic_outcomes(
        tuple(_placeholder(c) for c in lanes),
        tuple(_target(c) for c in lanes),
        query_text="crowd cheering",
        tenant_id="t-1",
        semantic_requested=True,
        timings=timings,
    )

    assert embed_calls == [("crowd cheering", "marengo-3")]
    assert [o.channel_id for o in result] == list(lanes)
    recorded = timings.as_dict()
    assert recorded["queryVectorSource"] == "model"
    assert recorded["phasesMs"]["queryEmbed"] >= 40
    assert set(recorded["lanesMs"]) == set(lanes)
    for lane in lanes:
        assert recorded["lanesMs"][lane]["routeQueryCalls"] == 1
        assert recorded["lanesMs"][lane]["totalCalls"] == 1


def test_lanes_on_different_models_each_embed(embed_calls):
    _retrieve_semantic_outcomes(
        (_placeholder("m3"), _placeholder("m35")),
        (_target("m3", "marengo-3"), _target("m35", "marengo-3.5")),
        query_text="crowd cheering",
        tenant_id="t-1",
        semantic_requested=True,
    )

    assert sorted(embed_calls) == [
        ("crowd cheering", "marengo-3"),
        ("crowd cheering", "marengo-3.5"),
    ]


def test_an_embedding_failure_reaches_every_lane_once(monkeypatch):
    calls: list[str] = []

    def _embed(text, model_id, *, tenant_id):
        calls.append(text)
        time.sleep(0.05)
        raise RuntimeError("models service down")

    monkeypatch.setattr(
        "infra.query_embedding_gateway.embed_query_with_source", _embed, raising=False
    )
    monkeypatch.setattr(
        "infra.vector_route_gateway.query_route", lambda *a, **k: None, raising=False
    )
    seen: list[str] = []

    def _retrieve(channel, **kw):
        try:
            kw["embed_query"](kw["query_text"], channel.model_id)
        except RuntimeError as exc:
            seen.append(str(exc))
        channel_id = kw["index"].removesuffix("-index")
        return channel_ok(channel_id, kw["index"], documents=[])

    monkeypatch.setattr("infra.vector_retrieval.retrieve_vector_channel", _retrieve, raising=False)
    lanes = ("visual", "audio", "text")
    _retrieve_semantic_outcomes(
        tuple(_placeholder(c) for c in lanes),
        tuple(_target(c) for c in lanes),
        query_text="q",
        tenant_id="t-1",
        semantic_requested=True,
    )

    assert calls == ["q"]
    assert seen == ["models service down"] * 3
