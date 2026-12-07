"""GET /entities/graph/model — catalog plus what the tenant's graph holds.

Covers the route (literal path wins over ``/entities/<entity_id>/*``, counts merged
from both read planes, a read-plane outage degrades to null counts and still 200s),
the edge-statistics aggregation parser, and the pure builder (observed endpoints,
asset edges, unlisted types).

"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — registers routes with the resolver
import pytest
from domain.entity_types import EntityType
from domain.graph_schema import build_graph_schema
from domain.relationship_types import RelationshipType
from infra.repositories import SYSTEM_TENANT_ID
from infra.search_gateway import SearchUnavailableError


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_TABLE_NAME", "test-entities-table")


def _event(tenant_id: str = "tenant-1") -> dict:
    return {
        "httpMethod": "GET",
        "path": "/entities/graph/model",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": tenant_id, "sub": "user-1"}},
            "requestId": "req-1",
        },
        "body": None,
        "isBase64Encoded": False,
    }


_PERSON_ROW = {"entity_type_id": "person", "display_name": "Person", "origin": "system"}
_LOCATION_ROW = {"entity_type_id": "location", "display_name": "Location", "origin": "system"}
_MENTIONS_ROW = {
    "relationship_type_id": "mentions",
    "display_name": "Mentions",
    "source_types": ["asset", "interview"],
    "target_types": ["person", "location"],
    "cardinality": "many_to_many",
    "origin": "system",
    "status": "active",
}

_EDGE_STATS = {
    "relationships": [
        {
            "relationshipType": "mentions",
            "count": 7,
            "endpoints": [
                {"sourceType": "interview", "targetType": "person", "count": 5},
                {"sourceType": "interview", "targetType": "location", "count": 2},
            ],
            "metadataKeys": ["evidenceModality"],
        },
        {"relationshipType": "legacy-link", "count": 3, "endpoints": [], "metadataKeys": []},
    ],
    "assetLinks": [
        {
            "relationshipType": "mentions",
            "count": 4,
            "assets": 2,
            "entities": 4,
            "metadataKeys": ["firstMentionAt"],
        }
    ],
    "truncated": False,
}


def _partitioned(system_rows, tenant_rows):
    def _impl(tenant_id):
        return list(system_rows) if tenant_id == SYSTEM_TENANT_ID else list(tenant_rows)

    return _impl


@pytest.fixture
def repos():
    with (
        patch("routes.list_entity_types._repository") as entity_repo,
        patch("routes.list_relationship_types._repository") as rel_repo,
        patch("routes.graph_schema.get_current_context") as ctx,
    ):
        ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        entity_repo.list_entity_types.side_effect = _partitioned([_PERSON_ROW, _LOCATION_ROW], [])
        rel_repo.list_relationship_types.side_effect = _partitioned([_MENTIONS_ROW], [])
        yield


class TestRoute:
    def test_literal_path_returns_catalog_with_counts(self, repos, lambda_context):
        from api.handler import handler

        with (
            patch(
                "routes.graph_schema.entity_facet_counts",
                return_value={
                    "total": 5,
                    "by_type": [
                        {"entity_type_id": "person", "count": 4},
                        {"entity_type_id": "location", "count": 1},
                    ],
                },
            ),
            patch("routes.graph_schema.graph_edge_statistics", return_value=_EDGE_STATS),
        ):
            response = handler(_event(), lambda_context)

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data["countsAvailable"] is True
        assert {t["id"]: t["count"] for t in data["entityTypes"]} == {"person": 4, "location": 1}
        (mentions,) = data["relationshipTypes"]
        assert mentions["sourceTypes"] == ["asset", "interview"]
        assert mentions["observed"]["count"] == 11
        assert mentions["observed"]["assetCount"] == 2
        assert mentions["observed"]["metadataKeys"] == ["evidenceModality", "firstMentionAt"]
        assert {"sourceType": "asset", "targetType": None, "count": 4} in mentions["observed"][
            "endpoints"
        ]
        assert data["unlistedRelationshipTypes"] == [{"id": "legacy-link", "count": 3}]
        assert [k["kind"] for k in data["segmentEvidence"]] == ["appearance", "speaker", "mention"]
        headers = response.get("headers") or {}
        multi = response.get("multiValueHeaders") or {}
        assert headers.get("Cache-Control") == "private" or multi.get("Cache-Control") == [
            "private"
        ]

    def test_read_plane_outage_keeps_the_catalog_with_null_counts(self, repos, lambda_context):
        from api.handler import handler

        with (
            patch(
                "routes.graph_schema.entity_facet_counts",
                side_effect=SearchUnavailableError("down"),
            ),
            patch(
                "routes.graph_schema.graph_edge_statistics",
                side_effect=SearchUnavailableError("down"),
            ),
        ):
            response = handler(_event(), lambda_context)

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data["countsAvailable"] is False
        assert all(t["count"] is None for t in data["entityTypes"])
        assert data["relationshipTypes"][0]["observed"] is None
        assert data["unlistedRelationshipTypes"] == []


class TestEdgeStatistics:
    def _response(self, rel_part, link_part):
        return {"responses": [rel_part, link_part]}

    def test_parses_both_planes(self):
        from infra import search_gateway

        rel = {
            "aggregations": {
                "types": {
                    "buckets": [
                        {
                            "key": "has-participant",
                            "doc_count": 3,
                            "sources": {
                                "buckets": [
                                    {
                                        "key": "interview",
                                        "targets": {"buckets": [{"key": "person", "doc_count": 3}]},
                                    }
                                ]
                            },
                            "sample": {
                                "hits": {
                                    "hits": [
                                        {"_source": {"edge_metadata": {"speakerId": "SPEAKER_00"}}},
                                        {
                                            "_source": {
                                                "edge_metadata": {"evidenceModality": "voice"}
                                            }
                                        },
                                        {"_source": {}},
                                    ]
                                }
                            },
                        }
                    ]
                }
            }
        }
        links = {
            "aggregations": {
                "types": {
                    "buckets": [
                        {
                            "key": "contains-interview",
                            "doc_count": 12,
                            "assets": {"value": 1},
                            "entities": {"value": 12},
                            "sample": {"hits": {"hits": []}},
                        }
                    ]
                }
            }
        }
        client = MagicMock()
        client.msearch.return_value = self._response(rel, links)
        with patch.object(search_gateway, "_client", return_value=client):
            stats = search_gateway.graph_edge_statistics("tnt_0123456789abcdef")

        (participant,) = stats["relationships"]
        assert participant["endpoints"] == [
            {"sourceType": "interview", "targetType": "person", "count": 3}
        ]
        assert participant["metadataKeys"] == ["evidenceModality", "speakerId"]
        assert stats["assetLinks"][0] == {
            "relationshipType": "contains-interview",
            "count": 12,
            "assets": 1,
            "entities": 12,
            "metadataKeys": [],
        }
        assert stats["truncated"] is False
        # Tenant isolation on both halves, and each half reads its own edge kind.
        body = client.msearch.call_args.kwargs["body"]
        for query in (body[1], body[3]):
            assert {"term": {"tenant_id": "tnt_0123456789abcdef"}} in query["query"]["bool"][
                "filter"
            ]
        asset_edge = {"term": {"source_type": "asset"}}
        assert body[1]["query"]["bool"]["must"][0]["bool"]["filter"] == [
            {"bool": {"must_not": [asset_edge]}}
        ]
        assert body[3]["query"]["bool"]["must"][0]["bool"]["filter"] == [asset_edge]

    def test_a_failed_half_raises_instead_of_reporting_zero_edges(self):
        from infra import search_gateway

        client = MagicMock()
        client.msearch.return_value = self._response(
            {"aggregations": {"types": {"buckets": []}}}, {"error": {"type": "index_not_found"}}
        )
        with (
            patch.object(search_gateway, "_client", return_value=client),
            pytest.raises(SearchUnavailableError),
        ):
            search_gateway.graph_edge_statistics("tnt_0123456789abcdef")

    def test_a_transport_error_raises(self):
        from infra import search_gateway

        client = MagicMock()
        client.msearch.side_effect = ConnectionError("refused")
        with (
            patch.object(search_gateway, "_client", return_value=client),
            pytest.raises(SearchUnavailableError),
        ):
            search_gateway.graph_edge_statistics("tnt_0123456789abcdef")


class TestBuilder:
    def test_type_with_no_edges_reports_zero_not_null(self):
        schema = build_graph_schema(
            entity_types=[
                EntityType(id="topic", display_name="Topic", plural_display_name="Topics")
            ],
            relationship_types=[RelationshipType(id="about-topic", display_name="About")],
            entity_counts={},
            edge_statistics={"relationships": [], "assetLinks": []},
        )
        assert schema["entityTypes"][0]["count"] == 0
        assert schema["relationshipTypes"][0]["observed"] == {
            "count": 0,
            "assetCount": 0,
            "endpoints": [],
            "metadataKeys": [],
        }
        assert schema["countsAvailable"] is True
