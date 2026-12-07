"""Unit tests for opensearch_client.index_helpers module."""

import base64
from unittest.mock import MagicMock

import pytest
from opensearch_client.index_helpers import bulk_index, search_with_pagination


class TestBulkIndex:
    def test_bulk_index_builds_correct_body(self):
        client = MagicMock()
        client.bulk.return_value = {"errors": False, "items": []}

        docs = [{"title": "doc1"}, {"title": "doc2"}]
        response = bulk_index(client, "test-index", docs)

        call_body = client.bulk.call_args[1]["body"]
        assert call_body == [
            {"index": {"_index": "test-index"}},
            {"title": "doc1"},
            {"index": {"_index": "test-index"}},
            {"title": "doc2"},
        ]
        assert response == {"errors": False, "items": []}

    def test_bulk_index_raises_on_errors(self):
        client = MagicMock()
        client.bulk.return_value = {"errors": True, "items": [{"index": {"error": "fail"}}]}

        with pytest.raises(RuntimeError, match="Bulk indexing errors"):
            bulk_index(client, "test-index", [{"title": "doc1"}])


class TestSearchWithPagination:
    def _make_response(self, total: int, hits_count: int):
        return {
            "hits": {
                "total": {"value": total},
                "hits": [{"_id": str(i)} for i in range(hits_count)],
            }
        }

    def test_first_page_with_more_results(self):
        client = MagicMock()
        client.search.return_value = self._make_response(total=25, hits_count=10)

        hits, next_cursor, has_more = search_with_pagination(
            client, "test-index", {"query": {"match_all": {}}}, page_size=10
        )

        client.search.assert_called_once_with(
            index="test-index", body={"query": {"match_all": {}}}, size=10, from_=0
        )
        assert len(hits) == 10
        assert has_more is True
        assert next_cursor == base64.b64encode(b"10").decode()

    def test_with_cursor(self):
        client = MagicMock()
        client.search.return_value = self._make_response(total=25, hits_count=10)
        cursor = base64.b64encode(b"10").decode()

        hits, next_cursor, has_more = search_with_pagination(
            client, "test-index", {"query": {"match_all": {}}}, page_size=10, cursor=cursor
        )

        client.search.assert_called_once_with(
            index="test-index", body={"query": {"match_all": {}}}, size=10, from_=10
        )
        assert has_more is True
        assert next_cursor == base64.b64encode(b"20").decode()

    def test_last_page_no_more_results(self):
        client = MagicMock()
        client.search.return_value = self._make_response(total=15, hits_count=5)
        cursor = base64.b64encode(b"10").decode()

        hits, next_cursor, has_more = search_with_pagination(
            client, "test-index", {"query": {"match_all": {}}}, page_size=10, cursor=cursor
        )

        assert has_more is False
        assert next_cursor is None

    def test_exact_boundary(self):
        client = MagicMock()
        client.search.return_value = self._make_response(total=20, hits_count=10)
        cursor = base64.b64encode(b"10").decode()

        hits, next_cursor, has_more = search_with_pagination(
            client, "test-index", {"query": {"match_all": {}}}, page_size=10, cursor=cursor
        )

        assert has_more is False
        assert next_cursor is None
