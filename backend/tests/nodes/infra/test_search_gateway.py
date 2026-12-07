"""Unit tests for NodeSearchGateway with mocked OpenSearch client.

Tests cover:
- search_nodes with category filter
- search_nodes with search query
- search_nodes with deprecated filter
- search_nodes pagination (cursor)
- index_node
- index_nodes (bulk)
- delete_node (found + not found)

"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.domain.models import NodeDefinition
from nodes.infra.search_gateway import NodeSearchGateway

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_os_hit(node_id: str, category: str = "media_processing", **overrides) -> dict:
    """Build a minimal OpenSearch hit dict."""
    source = {
        "node_id": node_id,
        "category": category,
        "title": f"Node {node_id}",
        "description": f"Description for {node_id}",
        "icon": "icon",
        "latest_version": "1.0.0",
        "deprecated": False,
        "deprecation_message": None,
        "execution_pattern": "lambda",
        "tags": ["test"],
        "updated_at": "2025-01-01T00:00:00Z",
    }
    source.update(overrides)
    return {
        "_source": source,
        "sort": [source.get("title", node_id), node_id],
    }


def _mock_search_response(hits: list[dict]) -> dict:
    """Build a mock OpenSearch search response."""
    return {"hits": {"hits": hits}}


# ===========================================================================
# search_nodes — category filter
# ===========================================================================


class TestSearchNodesCategory:
    def test_category_filter_sends_term_clause(self):
        mock_client = MagicMock()
        mock_client.search.return_value = _mock_search_response([])

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gw = NodeSearchGateway()
            gw.search_nodes(category="content_analysis")

        body = mock_client.search.call_args.kwargs["body"]
        filters = body["query"]["bool"].get("filter", [])
        cat_terms = [f for f in filters if "term" in f and "category" in f["term"]]
        assert len(cat_terms) == 1
        assert cat_terms[0]["term"]["category"] == "content_analysis"

    def test_category_filter_returns_matching_nodes(self):
        hits = [
            _make_os_hit("ai-node-1", category="content_analysis"),
            _make_os_hit("ai-node-2", category="content_analysis"),
        ]
        mock_client = MagicMock()
        mock_client.search.return_value = _mock_search_response(hits)

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gw = NodeSearchGateway()
            results, cursor = gw.search_nodes(category="content_analysis")

        assert len(results) == 2
        for node in results:
            assert isinstance(node, NodeDefinition)
            assert node.category == "content_analysis"
        assert cursor is not None


# ===========================================================================
# search_nodes — search query
# ===========================================================================


class TestSearchNodesQuery:
    def test_search_query_sends_multi_match(self):
        mock_client = MagicMock()
        mock_client.search.return_value = _mock_search_response([])

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gw = NodeSearchGateway()
            gw.search_nodes(search="image generation")

        body = mock_client.search.call_args.kwargs["body"]
        must = body["query"]["bool"]["must"]
        assert len(must) == 1
        assert "multi_match" in must[0]
        assert must[0]["multi_match"]["query"] == "image generation"
        assert "title^3" in must[0]["multi_match"]["fields"]
        assert "description^2" in must[0]["multi_match"]["fields"]
        assert "tags" in must[0]["multi_match"]["fields"]

    def test_no_search_query_uses_match_all(self):
        mock_client = MagicMock()
        mock_client.search.return_value = _mock_search_response([])

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gw = NodeSearchGateway()
            gw.search_nodes()

        body = mock_client.search.call_args.kwargs["body"]
        must = body["query"]["bool"]["must"]
        assert len(must) == 1
        assert "match_all" in must[0]


# ===========================================================================
# search_nodes — deprecated filter
# ===========================================================================


class TestSearchNodesDeprecated:
    def test_deprecated_false_adds_filter(self):
        mock_client = MagicMock()
        mock_client.search.return_value = _mock_search_response([])

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gw = NodeSearchGateway()
            gw.search_nodes(deprecated=False)

        body = mock_client.search.call_args.kwargs["body"]
        filters = body["query"]["bool"].get("filter", [])
        dep_terms = [f for f in filters if "term" in f and "deprecated" in f["term"]]
        assert len(dep_terms) == 1
        assert dep_terms[0]["term"]["deprecated"] is False

    def test_deprecated_true_no_filter(self):
        mock_client = MagicMock()
        mock_client.search.return_value = _mock_search_response([])

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gw = NodeSearchGateway()
            gw.search_nodes(deprecated=True)

        body = mock_client.search.call_args.kwargs["body"]
        filters = body["query"]["bool"].get("filter", [])
        dep_terms = [f for f in filters if "term" in f and "deprecated" in f["term"]]
        assert len(dep_terms) == 0

    def test_deprecated_false_excludes_deprecated_nodes(self):
        # Only non-deprecated hits returned by OpenSearch
        hits = [_make_os_hit("active-node", deprecated=False)]
        mock_client = MagicMock()
        mock_client.search.return_value = _mock_search_response(hits)

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gw = NodeSearchGateway()
            results, _ = gw.search_nodes(deprecated=False)

        assert all(not n.deprecated for n in results)


# ===========================================================================
# search_nodes — pagination (cursor)
# ===========================================================================


class TestSearchNodesPagination:
    def test_returns_cursor_when_results_exist(self):
        hits = [_make_os_hit("node-a")]
        mock_client = MagicMock()
        mock_client.search.return_value = _mock_search_response(hits)

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gw = NodeSearchGateway()
            results, cursor = gw.search_nodes()

        assert len(results) == 1
        assert cursor is not None
        # Cursor should be base64-encoded JSON
        decoded = json.loads(base64.b64decode(cursor).decode())
        assert isinstance(decoded, list)

    def test_returns_none_cursor_when_no_results(self):
        mock_client = MagicMock()
        mock_client.search.return_value = _mock_search_response([])

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gw = NodeSearchGateway()
            results, cursor = gw.search_nodes()

        assert results == []
        assert cursor is None

    def test_cursor_passed_as_search_after(self):
        # Encode a cursor
        sort_values = ["Node A", "node-a"]
        cursor = base64.b64encode(json.dumps(sort_values).encode()).decode()

        mock_client = MagicMock()
        mock_client.search.return_value = _mock_search_response([])

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gw = NodeSearchGateway()
            gw.search_nodes(next_cursor=cursor)

        body = mock_client.search.call_args.kwargs["body"]
        assert body["search_after"] == sort_values


# ===========================================================================
# index_node
# ===========================================================================


class TestIndexNode:
    def test_index_node_calls_opensearch(self):
        mock_client = MagicMock()

        node = NodeDefinition(
            node_id="test-node",
            category="media_processing",
            title="Test Node",
            description="A test node",
            icon="test",
            latest_version="1.0.0",
            deprecated=False,
            execution_pattern="lambda",
            tags=["test"],
            updated_at="2025-01-01T00:00:00Z",
        )

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gw = NodeSearchGateway()
            gw.index_node(node)

        mock_client.index.assert_called_once()
        call_kwargs = mock_client.index.call_args.kwargs
        assert call_kwargs["index"] == "nodes"
        assert call_kwargs["id"] == "test-node"
        doc = call_kwargs["body"]
        assert doc["node_id"] == "test-node"
        assert doc["category"] == "media_processing"
        assert doc["title"] == "Test Node"
        assert doc["tags"] == ["test"]


def _node(node_id: str) -> NodeDefinition:
    return NodeDefinition(
        node_id=node_id,
        category="media_processing",
        title=f"Node {node_id}",
        description="A test node",
        icon="test",
        latest_version="1.0.0",
        deprecated=False,
        execution_pattern="lambda",
        tags=["test"],
        updated_at="2025-01-01T00:00:00Z",
    )


class TestIndexNodes:
    """The seeder's bulk path: one ``_bulk`` request per chunk, failures returned."""

    def test_sends_one_bulk_request_per_chunk(self):
        mock_client = MagicMock()
        mock_client.bulk.return_value = {"errors": False, "items": []}

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            failed = NodeSearchGateway().index_nodes([_node("a"), _node("b"), _node("c")], 2)

        assert failed == []
        assert mock_client.bulk.call_count == 2
        body = mock_client.bulk.call_args_list[0].kwargs["body"]
        assert body[0] == {"index": {"_index": "nodes", "_id": "a"}}
        assert body[1]["node_id"] == "a"
        assert body[3]["node_id"] == "b"

    def test_returns_ids_of_failed_documents_and_chunks(self):
        from opensearchpy.exceptions import ConnectionTimeout

        mock_client = MagicMock()
        mock_client.bulk.side_effect = [
            {
                "errors": True,
                "items": [
                    {"index": {"_id": "a", "status": 201}},
                    {"index": {"_id": "b", "status": 429, "error": {"type": "rejected"}}},
                ],
            },
            ConnectionTimeout("TIMEOUT", "read timed out", None),
        ]

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            failed = NodeSearchGateway().index_nodes([_node("a"), _node("b"), _node("c")], 2)

        assert failed == ["b", "c"]


# ===========================================================================
# delete_node
# ===========================================================================


class TestDeleteNode:
    def test_delete_node_found(self):
        mock_client = MagicMock()

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gw = NodeSearchGateway()
            gw.delete_node("test-node")

        mock_client.delete.assert_called_once_with(index="nodes", id="test-node")

    def test_delete_node_not_found_succeeds_silently(self):
        """delete_node should not raise when the document doesn't exist."""
        from opensearchpy.exceptions import NotFoundError

        mock_client = MagicMock()
        mock_client.delete.side_effect = NotFoundError(404, "not found", {})

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gw = NodeSearchGateway()
            # Should not raise
            gw.delete_node("nonexistent-node")

        mock_client.delete.assert_called_once()
