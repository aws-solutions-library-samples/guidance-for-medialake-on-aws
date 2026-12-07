"""Property-based tests for search gateway category filtering.

Category filtering — For any catalog and valid category,
all results from search_nodes(category=X) have category == X.
No nodes with a different category SHALL appear in the results.

"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.domain.models import NodeCategory, NodeDefinition
from nodes.infra.search_gateway import NodeSearchGateway

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Strategy: generate a valid NodeCategory
_valid_category = st.sampled_from(list(NodeCategory))

# Strategy: generate a random node_id (kebab-case)
_node_id = st.from_regex(r"[a-z][a-z0-9-]{0,14}[a-z0-9]", fullmatch=True)

# Strategy: generate a single OpenSearch hit source document


def _make_hit(node_id: str, category: str) -> dict:
    """Build a minimal OpenSearch hit dict for a node."""
    return {
        "_source": {
            "node_id": node_id,
            "category": category,
            "title": f"Node {node_id}",
            "description": "",
            "icon": "",
            "latest_version": "1.0.0",
            "deprecated": False,
            "deprecation_message": None,
            "execution_pattern": "lambda",
            "tags": [],
            "updated_at": "",
        },
        "sort": [node_id, node_id],
    }


# Strategy: generate a list of (node_id, category) pairs for a mixed catalog
_catalog_entry = st.tuples(_node_id, _valid_category)
_catalog = st.lists(_catalog_entry, min_size=1, max_size=30)


# ---------------------------------------------------------------------------
# Category filtering
# ---------------------------------------------------------------------------


class TestCategoryFiltering:
    """For any catalog and valid category, all results from
    search_nodes(category=X) have category == X.

    """

    @settings(max_examples=100, deadline=None)
    @given(catalog=_catalog, filter_category=_valid_category)
    def test_category_filter_returns_only_matching_nodes(
        self, catalog: list[tuple[str, str]], filter_category: NodeCategory
    ):
        """

        Given a catalog of nodes with random categories and a chosen
        filter category X, mocking OpenSearch to return only nodes
        matching category X, all returned NodeDefinition objects must
        have category == X.
        """
        # Build the subset that OpenSearch would return after applying
        # the category term filter — only nodes matching filter_category
        matching_hits = [_make_hit(nid, cat) for nid, cat in catalog if cat == filter_category]

        mock_response = {
            "hits": {
                "hits": matching_hits,
            }
        }

        mock_client = MagicMock()
        mock_client.search.return_value = mock_response

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gateway = NodeSearchGateway()
            results, _ = gateway.search_nodes(category=filter_category)

        # Property: every returned node has the requested category
        for node in results:
            assert isinstance(node, NodeDefinition)
            assert node.category == filter_category, (
                f"Expected category={filter_category}, got {node.category}"
            )

    @settings(max_examples=100, deadline=None)
    @given(catalog=_catalog, filter_category=_valid_category)
    def test_category_filter_query_includes_term_clause(
        self, catalog: list[tuple[str, str]], filter_category: NodeCategory
    ):
        """

        Verify that search_nodes(category=X) constructs an OpenSearch
        query body containing a term filter for the requested category.
        """
        mock_client = MagicMock()
        mock_client.search.return_value = {"hits": {"hits": []}}

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gateway = NodeSearchGateway()
            gateway.search_nodes(category=filter_category)

        # Inspect the query body passed to OpenSearch
        mock_client.search.assert_called_once()
        call_kwargs = mock_client.search.call_args
        body = call_kwargs.kwargs.get("body") or call_kwargs[1].get("body")

        # The bool query must contain a filter clause with the category term
        filter_clauses = body["query"]["bool"].get("filter", [])
        category_terms = [c for c in filter_clauses if "term" in c and "category" in c["term"]]
        assert len(category_terms) == 1, (
            f"Expected exactly one category term filter, got {category_terms}"
        )
        assert category_terms[0]["term"]["category"] == filter_category


# ---------------------------------------------------------------------------
# Helpers for
# ---------------------------------------------------------------------------


def _make_hit_with_deprecated(node_id: str, category: str, deprecated: bool) -> dict:
    """Build an OpenSearch hit dict for a node with explicit deprecated flag."""
    return {
        "_source": {
            "node_id": node_id,
            "category": category,
            "title": f"Node {node_id}",
            "description": "",
            "icon": "",
            "latest_version": "1.0.0",
            "deprecated": deprecated,
            "deprecation_message": "This node is deprecated" if deprecated else None,
            "execution_pattern": "lambda",
            "tags": [],
            "updated_at": "",
        },
        "sort": [node_id, node_id],
    }


# Strategy: generate a catalog with a mix of deprecated and non-deprecated nodes
_deprecated_flag = st.booleans()
_catalog_entry_with_deprecated = st.tuples(_node_id, _valid_category, _deprecated_flag)
_mixed_catalog = st.lists(_catalog_entry_with_deprecated, min_size=1, max_size=30)


# ---------------------------------------------------------------------------
# Deprecated node filtering
# ---------------------------------------------------------------------------


class TestDeprecatedNodeFiltering:
    """For any catalog containing both deprecated and non-deprecated nodes,
    search_nodes(deprecated=False) returns zero deprecated nodes, and
    search_nodes(deprecated=True) includes deprecated nodes.

    """

    @settings(max_examples=100, deadline=None)
    @given(catalog=_mixed_catalog)
    def test_deprecated_false_returns_zero_deprecated_nodes(
        self, catalog: list[tuple[str, str, bool]]
    ):
        """

        Given a catalog with a mix of deprecated and non-deprecated nodes,
        when deprecated=False, OpenSearch returns only non-deprecated nodes.
        All returned NodeDefinition objects must have deprecated == False.
        """
        # When deprecated=False, OpenSearch applies a term filter for deprecated: false,
        # so only non-deprecated nodes are returned.
        non_deprecated_hits = [
            _make_hit_with_deprecated(nid, cat, dep) for nid, cat, dep in catalog if not dep
        ]

        mock_response = {"hits": {"hits": non_deprecated_hits}}

        mock_client = MagicMock()
        mock_client.search.return_value = mock_response

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gateway = NodeSearchGateway()
            results, _ = gateway.search_nodes(deprecated=False)

        # Property: zero deprecated nodes in results
        for node in results:
            assert isinstance(node, NodeDefinition)
            assert node.deprecated is False, (
                f"Node {node.node_id} is deprecated but should have been excluded"
            )

    @settings(max_examples=100, deadline=None)
    @given(catalog=_mixed_catalog)
    def test_deprecated_true_includes_deprecated_nodes(self, catalog: list[tuple[str, str, bool]]):
        """

        Given a catalog with a mix of deprecated and non-deprecated nodes,
        when deprecated=True, OpenSearch returns all nodes (no deprecated filter).
        The results should include deprecated nodes when they exist.
        """
        # When deprecated=True, no deprecated filter is applied,
        # so all nodes are returned.
        all_hits = [_make_hit_with_deprecated(nid, cat, dep) for nid, cat, dep in catalog]

        mock_response = {"hits": {"hits": all_hits}}

        mock_client = MagicMock()
        mock_client.search.return_value = mock_response

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gateway = NodeSearchGateway()
            results, _ = gateway.search_nodes(deprecated=True)

        # Property: results include all nodes from the catalog
        assert len(results) == len(catalog)

        # Count deprecated nodes: catalog vs results must match
        deprecated_count_catalog = sum(1 for _, _, dep in catalog if dep)
        deprecated_count_results = sum(1 for n in results if n.deprecated)
        assert deprecated_count_catalog == deprecated_count_results, (
            f"Expected {deprecated_count_catalog} deprecated nodes in results, "
            f"got {deprecated_count_results}"
        )

    @settings(max_examples=100, deadline=None)
    @given(catalog=_mixed_catalog)
    def test_deprecated_false_query_includes_term_filter(
        self, catalog: list[tuple[str, str, bool]]
    ):
        """

        Verify that search_nodes(deprecated=False) constructs an OpenSearch
        query body containing a term filter for deprecated: false.
        """
        mock_client = MagicMock()
        mock_client.search.return_value = {"hits": {"hits": []}}

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gateway = NodeSearchGateway()
            gateway.search_nodes(deprecated=False)

        mock_client.search.assert_called_once()
        call_kwargs = mock_client.search.call_args
        body = call_kwargs.kwargs.get("body") or call_kwargs[1].get("body")

        # The bool query must contain a filter clause with deprecated: false
        filter_clauses = body["query"]["bool"].get("filter", [])
        deprecated_terms = [c for c in filter_clauses if "term" in c and "deprecated" in c["term"]]
        assert len(deprecated_terms) == 1, (
            f"Expected exactly one deprecated term filter, got {deprecated_terms}"
        )
        assert deprecated_terms[0]["term"]["deprecated"] is False

    @settings(max_examples=100, deadline=None)
    @given(catalog=_mixed_catalog)
    def test_deprecated_true_query_has_no_deprecated_filter(
        self, catalog: list[tuple[str, str, bool]]
    ):
        """

        Verify that search_nodes(deprecated=True) does NOT include a
        deprecated term filter in the OpenSearch query body.
        """
        mock_client = MagicMock()
        mock_client.search.return_value = {"hits": {"hits": []}}

        with patch("nodes.infra.search_gateway._get_client", return_value=mock_client):
            gateway = NodeSearchGateway()
            gateway.search_nodes(deprecated=True)

        mock_client.search.assert_called_once()
        call_kwargs = mock_client.search.call_args
        body = call_kwargs.kwargs.get("body") or call_kwargs[1].get("body")

        # The bool query must NOT contain a deprecated term filter
        filter_clauses = body["query"]["bool"].get("filter", [])
        deprecated_terms = [c for c in filter_clauses if "term" in c and "deprecated" in c["term"]]
        assert len(deprecated_terms) == 0, (
            f"Expected no deprecated term filter when deprecated=True, but found {deprecated_terms}"
        )
