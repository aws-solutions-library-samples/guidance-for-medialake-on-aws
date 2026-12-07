"""Unit tests for the EntityAnalyticsGateway infrastructure adapter.

Tests cover:
- Graph traversal logic and hop limit enforcement
- Empty GraphResult on entity-not-found
- Find related entities with optional relationship filter
- Structural match scoring with multiple candidates
- Shortest path by iterative deepening (Neptune Database has no shortestPath())
- Tenant isolation — tenant_id is always passed to the underlying client
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Module-level fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _neptune_env(monkeypatch):
    """Set environment variables required by the Neptune client factory."""
    monkeypatch.setenv(
        "NEPTUNE_ENDPOINT", "ml2-test-neptune.cluster-test.us-east-1.neptune.amazonaws.com"
    )
    monkeypatch.setenv("NEPTUNE_PORT", "8182")
    monkeypatch.setenv("AWS_REGION", "us-east-1")


def _make_mock_client(
    *,
    execute_query_result: dict | None = None,
    execute_query_side_effect=None,
) -> MagicMock:
    """Build a MagicMock NeptuneClient with async methods.

    The gateway drives ``client.execute_query(...)`` and ``client.close()`` inside
    one ``asyncio.run``, so both must return coroutines. ``AsyncMock`` provides that.
    """
    client = MagicMock(name="NeptuneClient")
    client.execute_query = AsyncMock(
        return_value=execute_query_result or {"results": []},
        side_effect=execute_query_side_effect,
    )
    client.close = AsyncMock(return_value=None)
    return client


_TENANT_ID = "tenant-abc"
_OTHER_TENANT_ID = "tenant-xyz"


# ===================================================================
# get_entity_graph
# ===================================================================


def _row(fid: str, degree: int, page: list[dict]) -> dict:
    """One per-hop result row, as Neptune answers ``_neighbour_page_query``."""
    return {
        "fid": fid,
        "fl": ["Entity"],
        "fp": {"id": fid, "name": fid, "tenantId": _TENANT_ID},
        "degree": degree,
        "page": page,
    }


def _hit(edge_id: str, src: str, dst: str, *, other: str | None = None) -> dict:
    other = other or dst
    return {
        "rid": edge_id,
        "type": "related-to",
        "rp": {},
        "src": src,
        "dst": dst,
        "nl": ["Entity"],
        "np": {"id": other, "name": other, "tenantId": _TENANT_ID},
    }


class TestGetEntityGraph:
    @patch("infra.graph_gateway._get_client")
    def test_walks_one_query_per_hop_and_returns_degrees(self, mock_get_client):
        """Hop 1 expands the focus; hop 2 expands the neighbours it found, in one query."""
        from domain.graph_models import GraphResult
        from infra.graph_gateway import EntityAnalyticsGateway

        hop1 = {"results": [_row("ent-1", 1, [_hit("e1", "ent-1", "ent-2")])]}
        hop2 = {
            "results": [
                _row(
                    "ent-2",
                    3,
                    [
                        _hit("e1", "ent-1", "ent-2", other="ent-1"),
                        _hit("e2", "ent-2", "ent-3", other="ent-3"),
                    ],
                )
            ]
        }
        client = _make_mock_client(execute_query_side_effect=[hop1, hop2])
        mock_get_client.return_value = client

        result = EntityAnalyticsGateway().get_entity_graph("ent-1", _TENANT_ID, hops=2)

        assert isinstance(result, GraphResult)
        assert {n.id for n in result.nodes} == {"ent-1", "ent-2", "ent-3"}
        assert {(e.id, e.source, e.target) for e in result.edges} == {
            ("e1", "ent-1", "ent-2"),
            ("e2", "ent-2", "ent-3"),
        }
        assert result.degrees == {"ent-1": 1, "ent-2": 3}
        frontiers = [c.args[1]["ids"] for c in client.execute_query.call_args_list]
        assert frontiers == [["ent-1"], ["ent-2"]]

    @patch("infra.graph_gateway._get_client")
    def test_a_hub_neighbour_costs_one_page_not_its_whole_neighbourhood(self, mock_get_client):
        """Test deployment: an organisation with 197 links made depth 2 return 15,576 paths (93 MB)."""
        from infra.graph_gateway import EntityAnalyticsGateway

        hop1 = {"results": [_row("focus", 1, [_hit("e-hub", "focus", "hub")])]}
        page = [_hit(f"e{i:04d}", "hub", f"leaf-{i:04d}", other=f"leaf-{i:04d}") for i in range(25)]
        hop2 = {"results": [_row("hub", 1000, page)]}
        client = _make_mock_client(execute_query_side_effect=[hop1, hop2])
        mock_get_client.return_value = client

        result = EntityAnalyticsGateway().get_entity_graph(
            "focus", _TENANT_ID, hops=2, edge_page_size=25
        )

        assert client.execute_query.call_count == 2
        # The page bound is in the query itself, so Neptune never ships the rest.
        assert "hits[0..25]" in client.execute_query.call_args_list[1].args[0]
        assert len(result.edges) == 26
        assert result.degrees["hub"] == 1000

    @patch("infra.graph_gateway._get_client")
    def test_the_node_cap_stops_expansion_but_counts_what_it_found(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway

        page = [_hit(f"e{i}", "focus", f"n{i}", other=f"n{i}") for i in range(5)]
        client = _make_mock_client(
            execute_query_side_effect=[{"results": [_row("focus", 5, page)]}, {"results": []}]
        )
        mock_get_client.return_value = client

        result = EntityAnalyticsGateway().get_entity_graph("focus", _TENANT_ID, hops=2, max_nodes=3)

        assert len(result.nodes) == 6  # the focus and all five found
        assert client.execute_query.call_args_list[1].args[1]["ids"] == ["n0", "n1"]

    @patch("infra.graph_gateway._get_client")
    def test_stops_early_when_the_frontier_is_empty(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _make_mock_client(execute_query_result={"results": []})
        mock_get_client.return_value = client

        result = EntityAnalyticsGateway().get_entity_graph("ent-1", _TENANT_ID, hops=5)

        assert result.nodes == [] and result.edges == []
        assert client.execute_query.call_count == 1

    @patch("infra.graph_gateway._get_client")
    def test_relationship_types_filter_the_walk_in_the_query(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _make_mock_client(execute_query_result={"results": []})
        mock_get_client.return_value = client

        EntityAnalyticsGateway().get_entity_graph(
            "ent-1", _TENANT_ID, hops=1, relationship_types=["employs", "employs"]
        )

        query, params = client.execute_query.call_args.args[:2]
        assert "type(r) IN $types" in query
        assert params["types"] == ["employs"]

    @patch("infra.graph_gateway._get_client")
    def test_each_hop_reads_within_the_api_gateway_limit(self, mock_get_client):
        """The client's 30 s default read outlasts API Gateway's 29 s; a hop reads for at
        most 8 s per attempt, so a hung hop is retried before the request returns 504."""
        from infra.graph_gateway import _HOP_READ_TIMEOUT_SECONDS, EntityAnalyticsGateway

        client = _make_mock_client(execute_query_result={"results": []})
        mock_get_client.return_value = client

        EntityAnalyticsGateway().get_entity_graph("ent-1", _TENANT_ID, hops=2)

        assert client.execute_query.call_args.kwargs["read_timeout"] == _HOP_READ_TIMEOUT_SECONDS
        assert _HOP_READ_TIMEOUT_SECONDS * 3 + 0.6 < 29

    def test_query_follows_only_entity_and_asset_neighbours(self):
        from infra.graph_gateway import _neighbour_page_query

        query = _neighbour_page_query(25, typed=False)
        assert "(n:Entity OR n:Asset)" in query
        assert "$tenant" in query and "$types" not in query
        # The frontier is matched with IN; the UNWIND form missed the id index (2.8 s).
        assert "f.id IN $ids" in query and "UNWIND" not in query
        # Neptune supports none of these (feature-opencypher-compliance).
        for unsupported in ("CALL", "all(", "any(", "[*"):
            assert unsupported not in query
        with pytest.raises(ValueError):
            _neighbour_page_query(0, typed=False)

    @patch("infra.graph_gateway._get_client")
    def test_rejects_hops_greater_than_five(self, mock_get_client):
        """Hop count limited to maximum of 5."""
        from infra.graph_gateway import EntityAnalyticsGateway

        mock_get_client.return_value = _make_mock_client()
        gateway = EntityAnalyticsGateway()

        with pytest.raises(ValueError, match=r"hops must not exceed 5"):
            gateway.get_entity_graph("ent-1", _TENANT_ID, hops=6)

        # Client must NOT be invoked when validation fails.
        mock_get_client.assert_not_called()

    @patch("infra.graph_gateway._get_client")
    def test_rejects_hops_less_than_one(self, mock_get_client):
        """Hops must be at least 1."""
        from infra.graph_gateway import EntityAnalyticsGateway

        mock_get_client.return_value = _make_mock_client()
        gateway = EntityAnalyticsGateway()

        with pytest.raises(ValueError, match=r"hops must be at least 1"):
            gateway.get_entity_graph("ent-1", _TENANT_ID, hops=0)

    @patch("infra.graph_gateway._get_client")
    def test_accepts_hops_at_boundary_max(self, mock_get_client):
        """Hops=5 is accepted (inclusive max)."""
        from infra.graph_gateway import EntityAnalyticsGateway

        mock_get_client.return_value = _make_mock_client(execute_query_result={"results": []})
        gateway = EntityAnalyticsGateway()

        # Should not raise
        result = gateway.get_entity_graph("ent-1", _TENANT_ID, hops=5)
        assert result.nodes == []
        assert result.edges == []

    @patch("infra.graph_gateway._get_client")
    def test_returns_empty_graph_result_on_404(self, mock_get_client):
        """Entity not found returns empty GraphResult."""
        from domain.graph_models import GraphResult
        from infra.graph_gateway import EntityAnalyticsGateway
        from neptune_client import NeptuneClientError

        not_found = NeptuneClientError(
            "Entity not found",
            status_code=404,
            response_body="Not Found",
        )
        mock_get_client.return_value = _make_mock_client(execute_query_side_effect=not_found)

        gateway = EntityAnalyticsGateway()
        result = gateway.get_entity_graph("does-not-exist", _TENANT_ID)

        assert isinstance(result, GraphResult)
        assert result.nodes == []
        assert result.edges == []

    @patch("infra.graph_gateway._get_client")
    def test_returns_empty_graph_result_on_no_results(self, mock_get_client):
        """Empty result set returns empty GraphResult."""
        from domain.graph_models import GraphResult
        from infra.graph_gateway import EntityAnalyticsGateway

        mock_get_client.return_value = _make_mock_client(execute_query_result={"results": []})

        gateway = EntityAnalyticsGateway()
        result = gateway.get_entity_graph("ent-1", _TENANT_ID)

        assert isinstance(result, GraphResult)
        assert result.nodes == []
        assert result.edges == []

    @patch("infra.graph_gateway._get_client")
    def test_propagates_non_404_neptune_errors(self, mock_get_client):
        """Non-404 NeptuneClientError must propagate; only 404 maps to empty."""
        from infra.graph_gateway import EntityAnalyticsGateway
        from neptune_client import NeptuneClientError

        server_error = NeptuneClientError(
            "Internal Server Error",
            status_code=500,
            response_body="boom",
        )
        mock_get_client.return_value = _make_mock_client(execute_query_side_effect=server_error)

        gateway = EntityAnalyticsGateway()
        with pytest.raises(NeptuneClientError):
            gateway.get_entity_graph("ent-1", _TENANT_ID)

    @patch("infra.graph_gateway._get_client")
    def test_filters_out_cross_tenant_nodes(self, mock_get_client):
        """Cross-tenant nodes filtered out (defense in depth)."""
        from infra.graph_gateway import EntityAnalyticsGateway

        leaked = _hit("e-leak", "ent-1", "ent-leaked", other="ent-leaked")
        leaked["np"]["tenantId"] = _OTHER_TENANT_ID
        client_response = {"results": [_row("ent-1", 2, [_hit("e1", "ent-1", "ent-2"), leaked])]}
        mock_get_client.return_value = _make_mock_client(execute_query_result=client_response)

        gateway = EntityAnalyticsGateway()
        result = gateway.get_entity_graph("ent-1", _TENANT_ID, hops=1)

        node_ids = {n.id for n in result.nodes}
        assert "ent-1" in node_ids
        assert "ent-leaked" not in node_ids
        assert {e.id for e in result.edges} == {"e1"}


# ===================================================================
# find_related_entities
# ===================================================================


class TestFindRelatedEntities:
    """(related entities discovery), 2.4 (tenant isolation)."""

    @patch("infra.graph_gateway._get_client")
    def test_returns_entity_nodes(self, mock_get_client):
        from domain.graph_models import EntityNode
        from infra.graph_gateway import EntityAnalyticsGateway

        client_response = {
            "results": [
                {
                    "neighbor": {
                        "properties": {
                            "id": "ent-2",
                            "name": "Beta",
                            "entity_type": "Person",
                            "tenantId": _TENANT_ID,
                        }
                    }
                },
                {
                    "neighbor": {
                        "properties": {
                            "id": "ent-3",
                            "name": "Gamma",
                            "entity_type": "Org",
                            "tenantId": _TENANT_ID,
                        }
                    }
                },
            ]
        }
        client = _make_mock_client(execute_query_result=client_response)
        mock_get_client.return_value = client

        gateway = EntityAnalyticsGateway()
        related = gateway.find_related_entities("ent-1", _TENANT_ID)

        assert len(related) == 2
        assert all(isinstance(e, EntityNode) for e in related)
        assert {e.id for e in related} == {"ent-2", "ent-3"}
        assert any(e.name == "Beta" and e.entity_type == "Person" for e in related)

    @patch("infra.graph_gateway._get_client")
    def test_returns_empty_list_when_no_neighbors(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway

        mock_get_client.return_value = _make_mock_client(execute_query_result={"results": []})
        gateway = EntityAnalyticsGateway()

        assert gateway.find_related_entities("ent-1", _TENANT_ID) == []

    @patch("infra.graph_gateway._get_client")
    def test_returns_empty_list_on_404(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway
        from neptune_client import NeptuneClientError

        not_found = NeptuneClientError("Not found", status_code=404)
        mock_get_client.return_value = _make_mock_client(execute_query_side_effect=not_found)

        gateway = EntityAnalyticsGateway()
        assert gateway.find_related_entities("missing", _TENANT_ID) == []

    @patch("infra.graph_gateway._get_client")
    def test_optional_relationship_type_appears_in_query(self, mock_get_client):
        """When relationship_type is provided, the generated query restricts the edge label."""
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _make_mock_client(execute_query_result={"results": []})
        mock_get_client.return_value = client

        gateway = EntityAnalyticsGateway()
        gateway.find_related_entities("ent-1", _TENANT_ID, relationship_type="ABOUT")

        client.execute_query.assert_awaited_once()
        positional_args, _ = client.execute_query.await_args
        query_string = positional_args[0]
        assert ":ABOUT" in query_string

    @patch("infra.graph_gateway._get_client")
    def test_no_relationship_filter_omits_edge_label(self, mock_get_client):
        """When relationship_type is None, no edge label restriction is added."""
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _make_mock_client(execute_query_result={"results": []})
        mock_get_client.return_value = client

        gateway = EntityAnalyticsGateway()
        gateway.find_related_entities("ent-1", _TENANT_ID)

        client.execute_query.assert_awaited_once()
        positional_args, _ = client.execute_query.await_args
        query_string = positional_args[0]
        # No edge-label filter — bracket should not contain a colon-prefixed label.
        assert "-[r]-" in query_string


# ===================================================================
# structural_match
# ===================================================================


class TestStructuralMatch:
    """Multi-candidate structural scoring."""

    @patch("infra.graph_gateway._get_client")
    def test_returns_match_scores_for_each_candidate(self, mock_get_client):
        from domain.graph_models import MatchScore
        from infra.graph_gateway import EntityAnalyticsGateway

        client_response = {
            "results": [
                {
                    "candidate_id": "cand-1",
                    "shared_ext_ids": 2,
                    "shared_edges": 5,
                    "proximity": 0.5,
                    "combined_score": 2.45,
                },
                {
                    "candidate_id": "cand-2",
                    "shared_ext_ids": 0,
                    "shared_edges": 1,
                    "proximity": 0.33,
                    "combined_score": 0.40,
                },
            ]
        }
        mock_get_client.return_value = _make_mock_client(execute_query_result=client_response)

        gateway = EntityAnalyticsGateway()
        scores = gateway.structural_match("new-ent", ["cand-1", "cand-2"], _TENANT_ID)

        assert len(scores) == 2
        assert all(isinstance(s, MatchScore) for s in scores)
        first = next(s for s in scores if s.candidate_id == "cand-1")
        assert first.shared_external_ids == 2
        assert first.shared_edges == 5
        assert first.graph_proximity == pytest.approx(0.5)
        assert first.combined_score == pytest.approx(2.45)

    @patch("infra.graph_gateway._get_client")
    def test_empty_candidates_short_circuits_without_client_call(self, mock_get_client):
        """Empty candidate list returns [] without invoking the Neptune client."""
        from infra.graph_gateway import EntityAnalyticsGateway

        gateway = EntityAnalyticsGateway()
        assert gateway.structural_match("new-ent", [], _TENANT_ID) == []
        mock_get_client.assert_not_called()

    @patch("infra.graph_gateway._get_client")
    def test_shared_external_ids_uses_framed_containment_not_list_iteration(self, mock_get_client):
        """The shared-id term must read the scalar property, not iterate it as a list.

        Neptune Analytics stores scalars only, so ``external_ids`` is a framed
        delimited string. The former
        ``size([x IN e.external_ids WHERE x IN c.external_ids])`` could never
        match — a list-valued property is rejected at write time, so the property
        was absent from every vertex.
        """
        from infra.graph_gateway import EntityAnalyticsGateway

        mock_get_client.return_value = _make_mock_client(execute_query_result={"results": []})

        gateway = EntityAnalyticsGateway()
        gateway.structural_match(
            "new-ent",
            ["cand-1"],
            _TENANT_ID,
            external_ids=["medialake:interview:asset-1", "other:beta"],
        )

        query = mock_get_client.return_value.execute_query.call_args[0][0]
        assert "size([x IN e.external_ids" not in query
        assert "c.external_ids CONTAINS '|medialake:interview:asset-1|'" in query
        assert "c.external_ids CONTAINS '|other:beta|'" in query
        assert "AS shared_ext_ids" in query

    @patch("infra.graph_gateway._get_client")
    def test_shared_external_ids_is_zero_when_the_entity_has_none(self, mock_get_client):
        """No external ids means a literal 0, keeping the projection shape identical."""
        from infra.graph_gateway import EntityAnalyticsGateway

        mock_get_client.return_value = _make_mock_client(execute_query_result={"results": []})

        gateway = EntityAnalyticsGateway()
        gateway.structural_match("new-ent", ["cand-1"], _TENANT_ID, external_ids=[])

        query = mock_get_client.return_value.execute_query.call_args[0][0]
        assert "0 AS shared_ext_ids" in query
        assert "CONTAINS" not in query

    @patch("infra.graph_gateway._get_client")
    def test_query_includes_all_candidate_ids(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _make_mock_client(execute_query_result={"results": []})
        mock_get_client.return_value = client

        gateway = EntityAnalyticsGateway()
        gateway.structural_match("new-ent", ["c1", "c2", "c3"], _TENANT_ID)

        positional_args, _ = client.execute_query.await_args
        query_string = positional_args[0]
        for cid in ("c1", "c2", "c3"):
            assert f"'{cid}'" in query_string

    @patch("infra.graph_gateway._get_client")
    def test_query_is_ascii_only(self, mock_get_client):
        """openCypher must be ASCII — a unicode arrow is a MALFORMED_QUERY.

        A '←' (U+2190) had replaced '<-' in the shared-neighbour pattern, so
        Neptune rejected EVERY structural-match call with 400 MALFORMED_QUERY.
        Pass 2 therefore always raised, no candidate was ever scored, and
        identity resolution silently stopped auto-merging duplicates.
        """
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _make_mock_client(execute_query_result={"results": []})
        mock_get_client.return_value = client

        gateway = EntityAnalyticsGateway()
        gateway.structural_match("new-ent", ["c1"], _TENANT_ID)

        query_string = client.execute_query.await_args[0][0]
        non_ascii = {ch for ch in query_string if ord(ch) > 127}
        assert not non_ascii, f"non-ASCII characters in openCypher query: {non_ascii}"
        assert "<-" in query_string


# ===================================================================
# Algorithm methods (task 7.2 — may not be implemented yet)
# ===================================================================


# ===================================================================
# run_shortest_path — iterative deepening over bounded VLP probes
# ===================================================================


def _path(*ids: str, tenant: str = _TENANT_ID) -> dict:
    return {
        "results": [
            {
                "path": [
                    {"~id": i, "~labels": ["Entity"], "~properties": {"id": i, "tenantId": tenant}}
                    for i in ids
                ]
            }
        ]
    }


class TestRunShortestPath:
    @patch("infra.graph_gateway._get_client")
    def test_stops_at_the_first_length_that_connects(self, mock_get_client):
        """Length 1 and 2 find nothing, length 3 does: the 3-hop path is returned
        and no longer path is ever probed."""
        client = _make_mock_client(
            execute_query_side_effect=[
                {"results": []},
                {"results": []},
                _path("ent-a", "x", "y", "ent-d"),
            ]
        )
        mock_get_client.return_value = client
        from infra.graph_gateway import EntityAnalyticsGateway

        result = EntityAnalyticsGateway().run_shortest_path("ent-a", "ent-d", _TENANT_ID)

        assert [n.id for n in result] == ["ent-a", "x", "y", "ent-d"]
        queries = [call.args[0] for call in client.execute_query.await_args_list]
        assert len(queries) == 3
        # One intermediate vertex per extra hop, each constrained to the tenant.
        for hops, query in enumerate(queries, start=1):
            assert query.count("-[]-") == hops
            assert query.count(f"tenantId: '{_TENANT_ID}'") == 2 + (hops - 1)

    @patch("infra.graph_gateway._get_client")
    def test_returns_empty_when_nothing_connects_within_the_bound(self, mock_get_client):
        from infra.graph_gateway import _MAX_SHORTEST_PATH_HOPS, EntityAnalyticsGateway

        client = _make_mock_client(execute_query_result={"results": []})
        mock_get_client.return_value = client

        assert EntityAnalyticsGateway().run_shortest_path("ent-a", "ent-z", _TENANT_ID) == []
        assert client.execute_query.await_count == _MAX_SHORTEST_PATH_HOPS

    @patch("infra.graph_gateway._get_client")
    def test_probe_uses_no_neptune_unsupported_constructs(self, mock_get_client):
        """No shortestPath(), no CALL, no all(): none exist in Neptune Database openCypher."""
        client = _make_mock_client(execute_query_result=_path("ent-a", "ent-b"))
        mock_get_client.return_value = client
        from infra.graph_gateway import EntityAnalyticsGateway

        EntityAnalyticsGateway().run_shortest_path("ent-a", "ent-b", _TENANT_ID)

        query = client.execute_query.await_args.args[0]
        for forbidden in ("shortestPath", "CALL ", "all("):
            assert forbidden not in query
        assert "LIMIT 1" in query
        assert f"tenantId: '{_TENANT_ID}'" in query

    @pytest.mark.parametrize("hops", [1, 2, 4, 6])
    def test_probe_filters_while_matching_so_limit_can_stop_it(self, hops):
        """No aggregation before LIMIT 1, and no variable-length pattern whose
        intermediate vertices the tenant predicate cannot reach (CodeRabbit run 1)."""
        from infra.graph_gateway import _shortest_path_probe

        query = _shortest_path_probe("a", "b", _TENANT_ID, hops)
        assert "count(" not in query and "UNWIND" not in query and "WITH" not in query
        assert "[*" not in query
        intermediates = [f"(n{i} {{tenantId: '{_TENANT_ID}'}})" for i in range(1, hops)]
        assert all(node in query for node in intermediates)
        assert query.rstrip().endswith("LIMIT 1")

    @patch("infra.graph_gateway._get_client")
    def test_stops_deepening_once_the_time_budget_is_used(self, mock_get_client):
        """An unreachable pair must not run every probe regardless of elapsed time
        (CodeRabbit run 2); running out of time is reported, not returned as "no path"."""
        from infra import graph_gateway as gg

        client = _make_mock_client(execute_query_result={"results": []})
        mock_get_client.return_value = client
        # Start, then each pre-probe check: the second check is past the deadline.
        clock = iter([0.0, gg._SHORTEST_PATH_BUDGET_SECONDS + 0.1])
        with (
            patch.object(gg, "_clock", side_effect=lambda: next(clock)),
            pytest.raises(gg.ShortestPathBudgetExceededError, match="after 1 hop"),
        ):
            gg.EntityAnalyticsGateway().run_shortest_path("a", "z", _TENANT_ID)
        assert client.execute_query.await_count == 1
        client.close.assert_awaited()

    @patch("infra.graph_gateway._get_client")
    def test_within_budget_probes_every_length(self, mock_get_client):
        from infra import graph_gateway as gg

        client = _make_mock_client(execute_query_result={"results": []})
        mock_get_client.return_value = client
        with patch.object(gg, "_clock", return_value=0.0):
            assert gg.EntityAnalyticsGateway().run_shortest_path("a", "z", _TENANT_ID) == []
        assert client.execute_query.await_count == gg._MAX_SHORTEST_PATH_HOPS

    def test_probe_rejects_a_non_positive_length(self):
        from infra.graph_gateway import _shortest_path_probe

        with pytest.raises(ValueError):
            _shortest_path_probe("a", "b", _TENANT_ID, 0)

    @patch("infra.graph_gateway._get_client")
    def test_escapes_ids(self, mock_get_client):
        client = _make_mock_client(execute_query_result=_path("a", "b"))
        mock_get_client.return_value = client
        from infra.graph_gateway import EntityAnalyticsGateway

        EntityAnalyticsGateway().run_shortest_path("a'}) DETACH DELETE (n", "b", _TENANT_ID)

        query = client.execute_query.await_args.args[0]
        assert "\\'" in query
        assert "'a'})" not in query

    @patch("infra.graph_gateway._get_client")
    def test_passes_tenant_id_to_client(self, mock_get_client):
        client = _make_mock_client(execute_query_result=_path("a", "b"))
        mock_get_client.return_value = client
        from infra.graph_gateway import EntityAnalyticsGateway

        EntityAnalyticsGateway().run_shortest_path("a", "b", _TENANT_ID)

        assert client.execute_query.await_args.kwargs["tenant_id"] == _TENANT_ID

    @patch("infra.graph_gateway._get_client")
    def test_same_endpoint_needs_no_query(self, mock_get_client):
        client = _make_mock_client()
        mock_get_client.return_value = client
        from infra.graph_gateway import EntityAnalyticsGateway

        assert EntityAnalyticsGateway().run_shortest_path("a", "a", _TENANT_ID) == []
        client.execute_query.assert_not_awaited()

    def test_requires_a_tenant(self):
        from infra.graph_gateway import EntityAnalyticsGateway
        from neptune_client import TenantIsolationError

        with pytest.raises(TenantIsolationError):
            EntityAnalyticsGateway().run_shortest_path("a", "b", "")


# ===================================================================
# Tenant isolation — tenant_id is always passed to the underlying client
# ===================================================================


class TestTenantIsolation:
    """Tenant_id always reaches the client."""

    @patch("infra.graph_gateway._get_client")
    def test_get_entity_graph_passes_tenant_id_to_client(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _make_mock_client(execute_query_result={"results": []})
        mock_get_client.return_value = client

        gateway = EntityAnalyticsGateway()
        gateway.get_entity_graph("ent-1", _TENANT_ID)

        client.execute_query.assert_awaited_once()
        _, kwargs = client.execute_query.await_args
        assert kwargs["tenant_id"] == _TENANT_ID

    @patch("infra.graph_gateway._get_client")
    def test_find_related_entities_passes_tenant_id_to_client(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _make_mock_client(execute_query_result={"results": []})
        mock_get_client.return_value = client

        gateway = EntityAnalyticsGateway()
        gateway.find_related_entities("ent-1", _TENANT_ID)

        client.execute_query.assert_awaited_once()
        _, kwargs = client.execute_query.await_args
        assert kwargs["tenant_id"] == _TENANT_ID

    @patch("infra.graph_gateway._get_client")
    def test_structural_match_passes_tenant_id_to_client(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _make_mock_client(execute_query_result={"results": []})
        mock_get_client.return_value = client

        gateway = EntityAnalyticsGateway()
        gateway.structural_match("ent-1", ["cand-1"], _TENANT_ID)

        client.execute_query.assert_awaited_once()
        _, kwargs = client.execute_query.await_args
        assert kwargs["tenant_id"] == _TENANT_ID

    @patch("infra.graph_gateway._get_client")
    def test_missing_tenant_id_raises_tenant_isolation_error_get_entity_graph(
        self, mock_get_client
    ):
        """Missing tenant_id is rejected at gateway layer."""
        from infra.graph_gateway import EntityAnalyticsGateway
        from neptune_client import TenantIsolationError

        gateway = EntityAnalyticsGateway()

        with pytest.raises(TenantIsolationError):
            gateway.get_entity_graph("ent-1", "")

        with pytest.raises(TenantIsolationError):
            gateway.get_entity_graph("ent-1", None)  # type: ignore[arg-type]

        # Client must NOT be invoked when tenant_id is missing.
        mock_get_client.assert_not_called()

    @patch("infra.graph_gateway._get_client")
    def test_missing_tenant_id_raises_tenant_isolation_error_find_related(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway
        from neptune_client import TenantIsolationError

        gateway = EntityAnalyticsGateway()

        with pytest.raises(TenantIsolationError):
            gateway.find_related_entities("ent-1", "")

        mock_get_client.assert_not_called()

    @patch("infra.graph_gateway._get_client")
    def test_missing_tenant_id_raises_tenant_isolation_error_structural_match(
        self, mock_get_client
    ):
        from infra.graph_gateway import EntityAnalyticsGateway
        from neptune_client import TenantIsolationError

        gateway = EntityAnalyticsGateway()

        with pytest.raises(TenantIsolationError):
            gateway.structural_match("ent-1", ["cand-1"], "")

        mock_get_client.assert_not_called()


# ===================================================================
# Real Neptune openCypher response shape (BUG-REL-2 regression)
#
# Neptune openCypher responses carry raw graph elements with
# tilde-prefixed keys: a node carries ``~id`` / ``~labels`` (a list) /
# ``~properties``; a relationship carries ``~id`` / ``~start`` / ``~end`` /
# ``~type`` / ``~properties``. The parser previously read the plain keys
# (id/label/properties) so nodes came back with empty labels/properties,
# an opaque id, and the cross-tenant defense-in-depth filter never fired.
# ===================================================================


class TestRealNeptuneResponseShape:
    """Validates BUG-REL-2 — parser handles the real ``~``-prefixed shape."""

    @patch("infra.graph_gateway._get_client")
    def test_graph_result_maps_tilde_keyed_nodes_and_edges(self, mock_get_client):
        """Nodes/edges returned as raw Neptune elements are mapped correctly."""
        from domain.graph_models import GraphResult
        from infra.graph_gateway import EntityAnalyticsGateway

        # Neptune assigns its own internal ~id to each vertex; the domain
        # entity id is stored as a property (~properties.id).
        neptune_a = "neptune-vertex-a"
        neptune_b = "neptune-vertex-b"
        client_response = {
            "results": [
                {
                    "nodes": [
                        {
                            "~id": neptune_a,
                            "~entityType": "node",
                            "~labels": ["Entity"],
                            "~properties": {
                                "id": "entity-aaa",
                                "name": "Acme",
                                "entity_type": "org",
                                "tenantId": _TENANT_ID,
                            },
                        },
                        {
                            "~id": neptune_b,
                            "~entityType": "node",
                            "~labels": ["Entity"],
                            "~properties": {
                                "id": "entity-bbb",
                                "name": "Beta",
                                "entity_type": "org",
                                "tenantId": _TENANT_ID,
                            },
                        },
                    ],
                    "edges": [
                        {
                            "~id": "neptune_reserved_1_123",
                            "~entityType": "relationship",
                            "~start": neptune_a,
                            "~end": neptune_b,
                            "~type": "qareportsto",
                            "~properties": {"id": "rel-xyz", "tenantId": _TENANT_ID},
                        }
                    ],
                }
            ]
        }
        mock_get_client.return_value = _make_mock_client(execute_query_result=client_response)

        gateway = EntityAnalyticsGateway()
        # The path-shaped parser now serves the asset graph only.
        result = gateway.get_asset_graph("entity-aaa", _TENANT_ID, depth=2)

        assert isinstance(result, GraphResult)
        # Node id is the Neptune ~id (edges reference it); label comes from
        # ~labels[0]; the domain id/name/entity_type ride in properties.
        by_id = {n.id: n for n in result.nodes}
        assert set(by_id) == {neptune_a, neptune_b}
        assert by_id[neptune_a].label == "Entity"
        assert by_id[neptune_a].properties["id"] == "entity-aaa"
        assert by_id[neptune_a].properties["name"] == "Acme"
        assert by_id[neptune_a].properties["entity_type"] == "org"

        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.source == neptune_a
        assert edge.target == neptune_b
        assert edge.label == "qareportsto"
        assert edge.properties["id"] == "rel-xyz"

    @patch("infra.graph_gateway._get_client")
    def test_graph_result_filters_cross_tenant_via_tilde_properties(self, mock_get_client):
        """Cross-tenant node is filtered via ``~properties.tenantId`` (defense in depth)."""
        from infra.graph_gateway import EntityAnalyticsGateway

        client_response = {
            "results": [
                {
                    "nodes": [
                        {
                            "~id": "v-own",
                            "~labels": ["Entity"],
                            "~properties": {"id": "entity-own", "tenantId": _TENANT_ID},
                        },
                        {
                            "~id": "v-leak",
                            "~labels": ["Entity"],
                            "~properties": {"id": "entity-leak", "tenantId": _OTHER_TENANT_ID},
                        },
                    ],
                    "edges": [],
                }
            ]
        }
        mock_get_client.return_value = _make_mock_client(execute_query_result=client_response)

        gateway = EntityAnalyticsGateway()
        result = gateway.get_asset_graph("entity-own", _TENANT_ID)

        node_ids = {n.id for n in result.nodes}
        assert "v-own" in node_ids
        assert "v-leak" not in node_ids

    @patch("infra.graph_gateway._get_client")
    def test_find_related_entities_reads_tilde_properties(self, mock_get_client):
        """``RETURN neighbor`` raw node exposes domain fields from ~properties."""
        from infra.graph_gateway import EntityAnalyticsGateway

        client_response = {
            "results": [
                {
                    "neighbor": {
                        "~id": "v-2",
                        "~labels": ["Entity"],
                        "~properties": {
                            "id": "entity-2",
                            "name": "Beta",
                            "entity_type": "Person",
                            "tenantId": _TENANT_ID,
                        },
                    }
                }
            ]
        }
        mock_get_client.return_value = _make_mock_client(execute_query_result=client_response)

        gateway = EntityAnalyticsGateway()
        related = gateway.find_related_entities("entity-1", _TENANT_ID)

        assert len(related) == 1
        assert related[0].id == "entity-2"
        assert related[0].name == "Beta"
        assert related[0].entity_type == "Person"

    @patch("infra.graph_gateway._get_client")
    def test_shortest_path_reads_tilde_keyed_nodes(self, mock_get_client):
        """Shortest-path nodes returned as raw Neptune elements map correctly."""
        from infra.graph_gateway import EntityAnalyticsGateway

        client_response = {
            "results": [
                {
                    "path": [
                        {
                            "~id": "v-a",
                            "~labels": ["Entity"],
                            "~properties": {"id": "entity-a", "tenantId": _TENANT_ID},
                        },
                        {
                            "~id": "v-b",
                            "~labels": ["Entity"],
                            "~properties": {"id": "entity-b", "tenantId": _TENANT_ID},
                        },
                    ]
                }
            ]
        }
        mock_get_client.return_value = _make_mock_client(execute_query_result=client_response)

        gateway = EntityAnalyticsGateway()
        result = gateway.run_shortest_path("entity-a", "entity-b", _TENANT_ID)

        assert [n.id for n in result] == ["v-a", "v-b"]
        assert result[0].label == "Entity"
        assert result[0].properties["id"] == "entity-a"


# ---------------------------------------------------------------------------
# get_asset_graph
# ---------------------------------------------------------------------------


class TestGetAssetGraph:
    """Asset-rooted traversal reuses the vertex-generic machinery."""

    @patch("infra.graph_gateway._get_client")
    def test_traverses_from_the_asset_vertex(self, mock_get_client):
        from domain.graph_models import GraphResult
        from infra.graph_gateway import EntityAnalyticsGateway

        client_response = {
            "results": [
                {
                    "nodes": [
                        {
                            "id": "asset-1",
                            "label": "Asset",
                            "properties": {"title": "Master.mov", "tenantId": _TENANT_ID},
                        }
                    ],
                    "edges": [],
                }
            ]
        }
        client = _make_mock_client(execute_query_result=client_response)
        mock_get_client.return_value = client

        result = EntityAnalyticsGateway().get_asset_graph("asset-1", _TENANT_ID, depth=1)

        assert isinstance(result, GraphResult)
        assert [n.id for n in result.nodes] == ["asset-1"]
        # the traversal query is rooted at the asset id
        query_arg = client.execute_query.call_args.args[0]
        assert "asset-1" in query_arg

    @patch("infra.graph_gateway._get_client")
    def test_missing_asset_vertex_returns_empty(self, mock_get_client):
        from domain.graph_models import GraphResult
        from infra.graph_gateway import EntityAnalyticsGateway
        from neptune_client import NeptuneClientError

        client = _make_mock_client()
        client.execute_query.side_effect = NeptuneClientError("not found", status_code=404)
        mock_get_client.return_value = client

        result = EntityAnalyticsGateway().get_asset_graph("ghost", _TENANT_ID)

        assert isinstance(result, GraphResult)
        assert result.nodes == [] and result.edges == []


# ===================================================================
# Event-loop lifecycle regression (the 502 fix)
# ===================================================================


class _LoopBoundFakeClient:
    """A fake Neptune client that reproduces httpx's loop-affinity contract.

    The real :class:`httpx.AsyncClient` binds its connection pool to the event
    loop it is first used on, and ``aclose()`` raises if it runs on a different
    loop. This fake models exactly that: the "HTTP resource" is lazily created
    (bound to) the loop running ``execute_query``, and ``close`` raises ``RuntimeError`` if awaited on a
    different loop.

    The pre-fix gateway drove the query and the close with two SEPARATE
    ``asyncio.run`` calls — two different loops — so ``close`` would raise here,
    exactly as it did against real httpx in the Lambda (surfacing as 502). The
    single-loop driver keeps both on one loop, so ``close`` succeeds.
    """

    def __init__(self):
        self._bound_loop = None
        self.closed = False

    def _bind(self):
        loop = asyncio.get_running_loop()
        if self._bound_loop is None:
            self._bound_loop = loop

    async def execute_query(self, *_args, **_kwargs):
        self._bind()
        return {"results": []}

    async def close(self):
        if self._bound_loop is not None:
            running = asyncio.get_running_loop()
            if running is not self._bound_loop:
                raise RuntimeError("Event loop is closed")
        self.closed = True


class TestClientLifecycleSingleLoop:
    """Regression: query and client teardown must share one event loop.

    Guards the 502 Bad Gateway fix. Each gateway method is exercised with a
    client whose teardown fails if it runs on a loop other than the one that
    issued the request — so a return to the two-``asyncio.run`` pattern fails
    these outright rather than only in production.
    """

    @patch("infra.graph_gateway._get_client")
    def test_get_entity_graph_closes_on_same_loop(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _LoopBoundFakeClient()
        mock_get_client.return_value = client

        EntityAnalyticsGateway().get_entity_graph("ent-1", _TENANT_ID, hops=2)

        assert client.closed is True

    @patch("infra.graph_gateway._get_client")
    def test_get_asset_graph_closes_on_same_loop(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _LoopBoundFakeClient()
        mock_get_client.return_value = client

        EntityAnalyticsGateway().get_asset_graph("asset-1", _TENANT_ID, depth=1)

        assert client.closed is True

    @patch("infra.graph_gateway._get_client")
    def test_find_related_entities_closes_on_same_loop(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _LoopBoundFakeClient()
        mock_get_client.return_value = client

        EntityAnalyticsGateway().find_related_entities("ent-1", _TENANT_ID)

        assert client.closed is True

    @patch("infra.graph_gateway._get_client")
    def test_structural_match_closes_on_same_loop(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _LoopBoundFakeClient()
        mock_get_client.return_value = client

        EntityAnalyticsGateway().structural_match("ent-1", ["cand-1"], _TENANT_ID)

        assert client.closed is True

    @patch("infra.graph_gateway._get_client")
    def test_run_shortest_path_closes_on_same_loop(self, mock_get_client):
        from infra.graph_gateway import EntityAnalyticsGateway

        client = _LoopBoundFakeClient()
        mock_get_client.return_value = client

        EntityAnalyticsGateway().run_shortest_path("a", "b", _TENANT_ID)

        assert client.closed is True
