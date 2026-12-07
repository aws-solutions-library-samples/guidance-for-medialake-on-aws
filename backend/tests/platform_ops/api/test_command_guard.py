"""Unit tests for the service-console security guard.

The guard decides whether a free-form OpenSearch REST request or a Neptune
openCypher query would mutate state. It is the security-critical surface, so
classification is exhaustively tested and biased to fail closed.
"""

import pytest
from services.command_guard import (
    classify_neptune_query,
    classify_opensearch_request,
    normalize_os_path,
)


class TestNormalizeOsPath:
    def test_strips_leading_slash(self):
        assert normalize_os_path("/_cat/indices") == "_cat/indices"

    def test_preserves_query_string(self):
        assert normalize_os_path("_search?size=0") == "_search?size=0"

    def test_rejects_absolute_url(self):
        with pytest.raises(ValueError):
            normalize_os_path("http://evil.example.com/_search")

    def test_rejects_protocol_relative(self):
        with pytest.raises(ValueError):
            normalize_os_path("//evil.example.com/_search")

    def test_rejects_parent_traversal(self):
        with pytest.raises(ValueError):
            normalize_os_path("foo/../bar")

    def test_rejects_empty(self):
        with pytest.raises(ValueError):
            normalize_os_path("   ")


class TestOpenSearchClassification:
    @pytest.mark.parametrize(
        "method,path",
        [
            ("GET", "_cat/indices"),
            ("GET", "assets-0001/_search"),
            ("HEAD", "assets-0001"),
            ("get", "_cluster/health"),  # lowercase normalized
        ],
    )
    def test_reads(self, method, path):
        assert classify_opensearch_request(method, path).is_mutation is False

    @pytest.mark.parametrize(
        "method,path",
        [
            ("POST", "assets-0001/_search"),
            ("POST", "_msearch"),
            ("POST", "_mget"),
            ("POST", "assets-0001/_count"),
            ("POST", "_search/template"),
            ("POST", "_render/template"),
            ("POST", "assets-0001/_analyze"),
        ],
    )
    def test_read_post_endpoints(self, method, path):
        assert classify_opensearch_request(method, path).is_mutation is False

    @pytest.mark.parametrize(
        "method,path",
        [
            ("PUT", "assets-0001"),
            ("DELETE", "assets-0001"),
            ("PATCH", "assets-0001/_mapping"),
            ("POST", "_bulk"),
            ("POST", "assets-0001/_doc"),
            ("POST", "assets-0001/_update/abc"),
            ("POST", "assets-0001/_delete_by_query"),
            ("POST", "_cluster/reroute"),
            ("POST", "_reindex"),
            ("POST", "my-index"),  # bare index POST → fail closed
        ],
    )
    def test_mutations(self, method, path):
        assert classify_opensearch_request(method, path).is_mutation is True

    def test_normalized_path_returned(self):
        result = classify_opensearch_request("GET", "/assets-0001/_search")
        assert result.normalized_path == "assets-0001/_search"


class TestNeptuneClassification:
    @pytest.mark.parametrize(
        "query",
        [
            "MATCH (n {tenantId: $t}) RETURN n LIMIT 10",
            "MATCH (n)-[r]->(m) RETURN r",
            "CALL neptune.algo.pageRank.mutate.stream() YIELD node RETURN node",
            "RETURN 1 AS ok",
        ],
    )
    def test_reads(self, query):
        assert classify_neptune_query(query).is_mutation is False

    @pytest.mark.parametrize(
        "query",
        [
            "CREATE (n:Entity {id: '1'})",
            "MATCH (n) DETACH DELETE n",
            "MATCH (n {id: '1'}) SET n.name = 'x'",
            "MERGE (n:Entity {id: '1'})",
            "MATCH (n) REMOVE n.flag",
            "DROP INDEX foo",
        ],
    )
    def test_mutations(self, query):
        assert classify_neptune_query(query).is_mutation is True

    def test_keyword_inside_string_is_ignored(self):
        # 'DELETE' appears only inside a string literal → still read-only.
        query = "MATCH (n) WHERE n.note = 'please DELETE me later' RETURN n"
        assert classify_neptune_query(query).is_mutation is False

    def test_keyword_inside_comment_is_ignored(self):
        query = "MATCH (n) RETURN n // TODO: CREATE index later"
        assert classify_neptune_query(query).is_mutation is False

    def test_block_comment_ignored(self):
        query = "/* CREATE (x) */ MATCH (n) RETURN n"
        assert classify_neptune_query(query).is_mutation is False

    def test_empty_query_raises(self):
        with pytest.raises(ValueError):
            classify_neptune_query("   ")
