"""An edge to an endpoint that has no vertex on purpose is skipped, not retried.

Restore re-sends a trashed entity's links; when the other endpoint is itself in
Trash, purging or gone, the MERGE matches nothing. That is the wanted state, so
the record must not fail and block the FIFO queue until it dead-letters.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from entities.workers.graph_sync import handler as h

CTX = {"relationship_id": "r", "source_id": "live", "target_id": "binned"}


@pytest.fixture
def empty_merge(monkeypatch):
    monkeypatch.setattr(h, "_run_query", lambda q, t: {"results": []})


def test_skips_when_an_endpoint_is_trashed(empty_merge, monkeypatch):
    monkeypatch.setenv(h._CHECK_ENV, "1")
    cores = {"live": {"status": "active"}, "binned": {"status": "deleted"}}
    with patch.object(h, "_entity_core", side_effect=lambda t, e: cores.get(e)):
        h._run_edge_merge("q", "t", context=CTX)  # does not raise


def test_skips_when_an_endpoint_is_gone(empty_merge, monkeypatch):
    monkeypatch.setenv(h._CHECK_ENV, "1")
    with patch.object(h, "_entity_core", side_effect=lambda t, e: None if e == "binned" else {}):
        h._run_edge_merge("q", "t", context=CTX)


def test_still_raises_when_both_endpoints_are_live_and_rebuild_fails(empty_merge, monkeypatch):
    monkeypatch.setenv(h._CHECK_ENV, "1")
    with patch.object(h, "_entity_core", return_value={"status": "active", "entity_id": "x"}):
        with pytest.raises(h.MissingEdgeEndpointError):
            h._run_edge_merge("q", "t", context=CTX)


def test_a_live_endpoint_behind_is_rebuilt_then_the_edge_merges(monkeypatch):
    monkeypatch.setenv(h._CHECK_ENV, "1")
    queries = []
    answers = iter([{"results": []}, {}, {}, {"results": [{"edge_id": "r"}]}])

    def run(q, t):
        queries.append(q)
        return next(answers)

    monkeypatch.setattr(h, "_run_query", run)
    cores = {
        "live": {"status": "active", "entity_id": "live", "name": "L", "entity_type_id": "person"},
        "binned": {
            "status": "active",
            "entity_id": "binned",
            "name": "B",
            "entity_type_id": "person",
            "external_ids": {"wd": "Q1"},
        },
    }
    with patch.object(h, "_entity_core", side_effect=lambda t, e: cores[e]):
        h._run_edge_merge("EDGE", "t", context=CTX)
    assert queries[0] == "EDGE" and queries[-1] == "EDGE"
    assert len(queries) == 4  # edge, two vertex rebuilds, edge again
    assert "binned" in queries[2]


def test_vertex_properties_from_core():
    props = h._vertex_properties(
        {"entity_id": "e", "name": "N", "entity_type_id": "person", "external_ids": {"wd": "Q1"}}
    )
    assert props == {"id": "e", "name": "N", "entity_type": "person", "external_ids": ["wd:Q1"]}


def test_still_raises_without_the_state_check(empty_merge, monkeypatch):
    monkeypatch.delenv(h._CHECK_ENV, raising=False)
    with pytest.raises(h.MissingEdgeEndpointError):
        h._run_edge_merge("q", "t", context=CTX)
