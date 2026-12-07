"""A profile with only vector channels runs (a dev environment, 2026-11-22).

Before: every search on such a profile answered 503 SEARCH_UNAVAILABLE, "video-visual:
skipped: semanticRetrievalUnavailable". The lexical multi-search ran first and refused the
request because none of ITS channels had been searched — the vector lanes, which run after it,
never got the chance. The check now runs over lexical and vector outcomes together.

The REAL ``execute_channels`` is used (nothing to dispatch, so no cluster call) because the
shared stub never raises and would pass with or without the fix.
"""

from __future__ import annotations

import json
import sys
import types
from unittest.mock import MagicMock, patch

import pytest
from domain.channel_execution import channel_ok
from domain.profile import ChannelKind, SearchChannel

from tests.search.api.routes.test_content_search_route import (
    _ROUTE,
    TAGS,
    _bindings,
    _post,
    _profile,
)

_DOC = {
    "document_kind": "segment",
    "asset_id": "a1",
    "doc_id": "tnt_0000000000000001:a1:s1",
    "score": 0.9,
    "segment_id": "s1",
    "start_ms": 0,
    "end_ms": 5000,
}


class _Calls(list):
    """The embedded texts, plus the patched gateway for hydration assertions."""

    gateway: MagicMock


def _vector_profile():
    return _profile(
        targets=("assets", "segments"),
        show_semantic_toggle=True,
        semantic_default=True,
        channels=(
            SearchChannel(
                channel_id="video-visual",
                projection="asset",
                kind=ChannelKind.VECTOR,
                route_alias="video-visual-segment",
                model_id="twelvelabs.marengo-embed-3-0-v1:0",
                dimensions=4,
            ),
        ),
    )


@pytest.fixture
def vector_only(monkeypatch):
    from infra import search_gateway as real_gateway

    embedded = _Calls()
    monkeypatch.setitem(
        sys.modules,
        "infra.query_embedding_gateway",
        types.SimpleNamespace(
            embed_query_with_source=lambda text, *a, **k: (
                (embedded.append(text), [0.1] * 4)[1],
                "model",
            )
        ),
    )
    monkeypatch.setitem(
        sys.modules, "infra.vector_route_gateway", types.SimpleNamespace(query_route=lambda **k: [])
    )

    def _retrieve_vector_channel(channel, **kw):
        kw["embed_query"](kw["query_text"], channel.model_id)
        # Hydrate through the fetcher the route chose, as the real lane does: that is where
        # the reader's narrowing is applied to vector hits.
        kw["fetch_documents"]([(kw["index"], _DOC["doc_id"])])
        return channel_ok(channel.channel_id, kw["index"], documents=[dict(_DOC)], total=1)

    monkeypatch.setitem(
        sys.modules,
        "infra.vector_retrieval",
        types.SimpleNamespace(retrieve_vector_channel=_retrieve_vector_channel),
    )
    with (
        patch(f"{_ROUTE}.profile_store") as store,
        patch(f"{_ROUTE}.search_gateway") as gateway,
        patch(f"{_ROUTE}.result_set_store") as result_store,
        patch(f"{_ROUTE}.get_current_context") as ctx_fn,
    ):
        store.list_profiles.return_value = [_vector_profile()]
        store.get_default_profile_id.return_value = "sp-content"
        store.latest_binding_projection.side_effect = lambda _t, p: _bindings(p)
        gateway.execute_channels.side_effect = real_gateway.execute_channels
        gateway.fetch_documents.side_effect = lambda refs, **_k: {d: dict(_DOC) for _i, d in refs}
        gateway.fetch_documents_admitted.side_effect = gateway.fetch_documents.side_effect
        result_store.load.return_value = None
        ctx = MagicMock()
        ctx.tenant_id = "tnt_0000000000000001"
        ctx.has_permission.return_value = True
        ctx_fn.return_value = ctx
        embedded.gateway = gateway
        yield embedded


def test_a_vector_only_profile_answers_with_its_vector_hits(vector_only):
    resp = _post({"q": "crowd cheering", "semantic": True})

    assert resp["statusCode"] == 200, resp["body"][:400]
    body = json.loads(resp["body"])["data"]
    assert vector_only == ["crowd cheering"]
    channels = {c["channelId"]: c for c in body["searchPlan"]["channels"]}
    assert channels["video-visual"]["searched"] is True
    timings = body["searchPlan"]["timings"]
    assert {"profile", "lexical", "vector", "materialize", "hydrate"} <= set(timings["phasesMs"])
    assert timings["queryVectorSource"] == "model"
    assert timings["totalMs"] > 0


def test_without_semantic_it_is_still_unavailable_and_says_why(vector_only):
    """No lane can run when semantic retrieval is not requested: a 503 naming the reason."""
    resp = _post({"q": "crowd cheering", "semantic": False})

    assert resp["statusCode"] == 503
    assert vector_only == []


def test_a_reader_filter_narrows_the_vector_hits(vector_only):
    """The vector-only profile is compiled for its narrowing, so a facet selection reaches
    hydration. Before, the narrowing was read only from dispatched (lexical) compilations,
    which a vector-only profile has none of: a filtered search answered unfiltered rows."""
    resp = _post({"q": "crowd cheering", "semantic": True, "filters": {"values": {TAGS: ["live"]}}})

    assert resp["statusCode"] == 200, resp["body"][:400]
    admitted = vector_only.gateway.fetch_documents_admitted
    assert admitted.called, "vector hits were hydrated without the reader's narrowing"
    clauses = admitted.call_args.kwargs["filter_clauses"]
    assert clauses
    assert "live" in json.dumps(clauses)
