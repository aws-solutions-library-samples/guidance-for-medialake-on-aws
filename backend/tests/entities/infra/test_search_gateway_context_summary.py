"""Unit tests for search_gateway.context_summary_counts.

The OpenSearch client is mocked; assertions pin the ONE-round-trip contract:
a single ``msearch`` call whose URL is index-qualified (never top-level
``/_msearch``), NDJSON header/body pairs targeting both read-plane indexes,
tenant term + entity terms on every body, NO tombstone filter, the
bounded terms-agg size, the response flattening, and the absent-index /
per-response-error degrades.
"""

from unittest.mock import MagicMock, patch

import pytest

_T = "tnt_0123456789abcdef"
_ASSET_EDGE = {"term": {"source_type": "asset"}}
_ENTITY_EDGE = {"bool": {"must_not": [_ASSET_EDGE]}}


def _filters(body: dict) -> list:
    """The caller's filters: content_indexes nests the caller's query under ``bool.must``."""
    return body["query"]["bool"]["must"][0]["bool"]["filter"]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


@pytest.fixture
def mock_client():
    client = MagicMock()
    with patch("infra.search_gateway._client", return_value=client):
        yield client


def _msearch_response() -> dict:
    return {
        "responses": [
            {
                "hits": {"total": {"value": 4}},
                "aggregations": {
                    "outgoing": {"types": {"buckets": [{"key": "partOf", "doc_count": 1}]}},
                    "incoming": {
                        "types": {
                            "buckets": [
                                {"key": "partOf", "doc_count": 12},
                                {"key": "memberOf", "doc_count": 3},
                            ]
                        }
                    },
                },
            },
            {
                "hits": {"total": {"value": 42}},
                "aggregations": {
                    "by_type": {
                        "buckets": [
                            {"key": "video", "doc_count": 30},
                            {"key": "image", "doc_count": 12},
                        ]
                    }
                },
            },
        ]
    }


class TestOneRoundTrip:
    def test_single_msearch_call(self, mock_client):
        from infra.search_gateway import context_summary_counts

        mock_client.msearch.return_value = _msearch_response()

        context_summary_counts(_T, "ent-1")

        assert mock_client.msearch.call_count == 1
        assert mock_client.search.call_count == 0

    def test_body_is_header_body_pairs_on_the_tenant_read_alias(self, mock_client):
        from infra.search_gateway import context_summary_counts

        mock_client.msearch.return_value = _msearch_response()

        context_summary_counts(_T, "ent-1")

        body = mock_client.msearch.call_args.kwargs["body"]
        assert len(body) == 4
        assert body[0] == {"index": f"entities_{_T}_read"}
        assert body[2] == {"index": f"entities_{_T}_read"}
        system = [{"term": {"tenant_id": _T}}, {"term": {"document_kind": "relationship"}}]
        assert body[1]["query"]["bool"]["filter"] == system
        assert body[3]["query"]["bool"]["filter"] == system

    def test_relationships_body_filters_entity_edges_and_either_endpoint(self, mock_client):
        from infra.search_gateway import context_summary_counts

        mock_client.msearch.return_value = _msearch_response()

        context_summary_counts(_T, "ent-1")

        rel_body = mock_client.msearch.call_args.kwargs["body"][1]
        filters = _filters(rel_body)
        assert filters[0] == _ENTITY_EDGE
        either = filters[1]["bool"]
        assert {"term": {"source_id": "ent-1"}} in either["should"]
        assert {"term": {"target_id": "ent-1"}} in either["should"]
        assert either["minimum_should_match"] == 1
        assert rel_body["size"] == 0
        # Direction sub-aggs: outgoing filters source, incoming filters target.
        assert rel_body["aggs"]["outgoing"]["filter"] == {"term": {"source_id": "ent-1"}}
        assert rel_body["aggs"]["incoming"]["filter"] == {"term": {"target_id": "ent-1"}}

    def test_asset_links_body_filters_asset_edges_and_entity(self, mock_client):
        from infra.search_gateway import context_summary_counts

        mock_client.msearch.return_value = _msearch_response()

        context_summary_counts(_T, "ent-1")

        links_body = mock_client.msearch.call_args.kwargs["body"][3]
        filters = _filters(links_body)
        assert filters == [_ASSET_EDGE, {"term": {"target_id": "ent-1"}}]
        assert links_body["size"] == 0
        assert links_body["aggs"]["by_type"]["terms"]["field"] == "source_display.type"

    def test_no_tombstone_filter_anywhere(self, mock_client):
        """Tombstones count where rendered — no tombstone term may appear."""
        from infra.search_gateway import context_summary_counts

        mock_client.msearch.return_value = _msearch_response()

        context_summary_counts(_T, "ent-1")

        assert "tombstone" not in str(mock_client.msearch.call_args.kwargs["body"])

    def test_terms_aggs_are_bounded(self, mock_client):
        from infra.search_gateway import context_summary_counts

        mock_client.msearch.return_value = _msearch_response()

        context_summary_counts(_T, "ent-1")

        body = mock_client.msearch.call_args.kwargs["body"]
        rel_aggs = body[1]["aggs"]
        assert rel_aggs["outgoing"]["aggs"]["types"]["terms"]["size"] == 100
        assert rel_aggs["incoming"]["aggs"]["types"]["terms"]["size"] == 100
        assert body[3]["aggs"]["by_type"]["terms"]["size"] == 100


class TestResponseShaping:
    def test_flattens_direction_buckets_and_asset_totals(self, mock_client):
        from infra.search_gateway import context_summary_counts

        mock_client.msearch.return_value = _msearch_response()

        result = context_summary_counts(_T, "ent-1")

        assert result["relationships"] == [
            {"relationship_type": "partOf", "direction": "outgoing", "count": 1},
            {"relationship_type": "partOf", "direction": "incoming", "count": 12},
            {"relationship_type": "memberOf", "direction": "incoming", "count": 3},
        ]
        assert result["assets"] == {
            "total": 42,
            "by_type": [
                {"asset_type": "video", "count": 30},
                {"asset_type": "image", "count": 12},
            ],
        }

    def test_index_not_found_degrades_to_empty_counts(self, mock_client):
        """Projection not yet provisioned → degrade honestly, never 500."""
        from infra.search_gateway import context_summary_counts

        mock_client.msearch.side_effect = Exception(
            "NotFoundError(404, 'index_not_found_exception', 'no such index')"
        )

        result = context_summary_counts(_T, "ent-1")

        assert result == {"relationships": [], "assets": {"total": 0, "by_type": []}}

    def test_per_response_error_degrades_that_half_only(self, mock_client):
        from infra.search_gateway import context_summary_counts

        response = _msearch_response()
        response["responses"][0] = {"error": {"type": "index_not_found_exception"}}
        mock_client.msearch.return_value = response

        result = context_summary_counts(_T, "ent-1")

        assert result["relationships"] == []
        assert result["assets"]["total"] == 42

    def test_unrelated_error_raises(self, mock_client):
        from infra.search_gateway import context_summary_counts

        mock_client.msearch.side_effect = Exception("connection refused")

        with pytest.raises(Exception, match="connection refused"):
            context_summary_counts(_T, "ent-1")
