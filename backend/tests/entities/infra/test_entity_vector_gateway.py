"""Unit tests for EntityVectorGateway (semantic entity search over OpenSearch k-NN).

Tests cover:
- The k-NN body: vector, k, and the tenant filter INSIDE the knn clause
- Hit mapping to ScoredEntity in descending score order
- Defence in depth: a hit outside the tenant's id space is dropped
- Input validation: tenant, vector width, k bounds — before any network call
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

_TENANT = "tenant-abc"


def _vector(dim: int = 1024) -> list[float]:
    return [0.02] * dim


def _hit(entity_id: str, score: float, *, tenant: str = _TENANT, name: str = "", kind: str = ""):
    return {
        "_id": f"{tenant}:{entity_id}",
        "_score": score,
        "_source": {"entity_id": entity_id, "name": name, "entity_type_id": kind},
    }


def _response(*hits: dict) -> dict:
    return {"hits": {"hits": list(hits)}}


@pytest.fixture
def os_client():
    client = MagicMock()
    client.search.return_value = _response()
    with patch("infra.entity_vector_gateway._get_client", return_value=client):
        yield client


class TestQuery:
    def test_filters_the_tenant_inside_the_knn_clause(self, os_client):
        from infra.entity_vector_gateway import EntityVectorGateway

        EntityVectorGateway().semantic_search(_vector(), _TENANT, k=7)

        kwargs = os_client.search.call_args.kwargs
        assert kwargs["index"] == "entities-vectors-0001"
        body = kwargs["body"]
        assert body["size"] == 7
        knn = body["query"]["knn"]["embedding"]
        assert knn["k"] == 7
        assert len(knn["vector"]) == 1024
        assert knn["filter"] == {"term": {"tenant_id": _TENANT}}

    def test_reads_only_the_display_fields(self, os_client):
        """The 1024-float vector is never shipped back in hits."""
        from infra.entity_vector_gateway import EntityVectorGateway

        EntityVectorGateway().semantic_search(_vector(), _TENANT)
        assert os_client.search.call_args.kwargs["body"]["_source"] == [
            "entity_id",
            "name",
            "entity_type_id",
        ]

    def test_entity_type_adds_a_type_term_beside_the_tenant_term(self, os_client):
        from infra.entity_vector_gateway import EntityVectorGateway

        EntityVectorGateway().semantic_search(_vector(), _TENANT, k=5, entity_type="story")

        knn = os_client.search.call_args.kwargs["body"]["query"]["knn"]["embedding"]
        assert knn["filter"] == {
            "bool": {
                "filter": [
                    {"term": {"tenant_id": _TENANT}},
                    {"term": {"entity_type_id": "story"}},
                ]
            }
        }

    @pytest.mark.parametrize("entity_type", [None, ""])
    def test_no_entity_type_keeps_the_tenant_only_filter(self, entity_type):
        from infra.entity_vector_gateway import build_knn_query

        body = build_knn_query(_vector(), _TENANT, 3, entity_type)
        assert body["query"]["knn"]["embedding"]["filter"] == {"term": {"tenant_id": _TENANT}}

    @pytest.mark.parametrize("entity_type", [None, "story", "person"])
    def test_tenant_term_is_always_present(self, entity_type):
        import json as _json

        from infra.entity_vector_gateway import build_knn_query

        body = build_knn_query(_vector(), _TENANT, 3, entity_type)
        knn_filter = _json.dumps(body["query"]["knn"]["embedding"]["filter"])
        assert _json.dumps({"term": {"tenant_id": _TENANT}}) in knn_filter


class TestResults:
    def test_maps_hits_best_first(self, os_client):
        from domain.graph_models import ScoredEntity
        from infra.entity_vector_gateway import EntityVectorGateway

        os_client.search.return_value = _response(
            _hit("e-2", 0.71, name="Grace", kind="person"),
            _hit("e-1", 0.93, name="Ada", kind="person"),
        )
        results = EntityVectorGateway().semantic_search(_vector(), _TENANT)

        assert results == [
            ScoredEntity(entity_id="e-1", name="Ada", entity_type="person", score=0.93),
            ScoredEntity(entity_id="e-2", name="Grace", entity_type="person", score=0.71),
        ]

    def test_drops_a_hit_from_another_tenant(self, os_client):
        from infra.entity_vector_gateway import EntityVectorGateway

        os_client.search.return_value = _response(
            _hit("e-1", 0.9), _hit("e-x", 0.99, tenant="tenant-other")
        )
        results = EntityVectorGateway().semantic_search(_vector(), _TENANT)
        assert [r.entity_id for r in results] == ["e-1"]

    def test_tenant_prefix_must_match_exactly(self, os_client):
        """``tenant-abc:`` must not accept ``tenant-abcd:`` ids."""
        from infra.entity_vector_gateway import EntityVectorGateway

        os_client.search.return_value = _response(_hit("e-1", 0.9, tenant="tenant-abcd"))
        assert EntityVectorGateway().semantic_search(_vector(), _TENANT) == []

    def test_empty_response(self, os_client):
        from infra.entity_vector_gateway import EntityVectorGateway

        os_client.search.return_value = {}
        assert EntityVectorGateway().semantic_search(_vector(), _TENANT) == []


class TestValidation:
    @pytest.mark.parametrize("tenant", ["", None])
    def test_requires_a_tenant(self, os_client, tenant):
        from infra.entity_vector_gateway import EntityVectorGateway
        from neptune_client import TenantIsolationError

        with pytest.raises(TenantIsolationError):
            EntityVectorGateway().semantic_search(_vector(), tenant)
        os_client.search.assert_not_called()

    @pytest.mark.parametrize("dim", [1536, 512, 0])
    def test_rejects_a_vector_of_another_width(self, os_client, dim):
        from infra.entity_vector_gateway import EntityVectorGateway

        with pytest.raises(ValueError, match="1024"):
            EntityVectorGateway().semantic_search(_vector(dim), _TENANT)
        os_client.search.assert_not_called()

    @pytest.mark.parametrize("k", [0, 1001, -1])
    def test_rejects_k_out_of_bounds(self, os_client, k):
        from infra.entity_vector_gateway import EntityVectorGateway

        with pytest.raises(ValueError, match="k must be"):
            EntityVectorGateway().semantic_search(_vector(), _TENANT, k=k)
        os_client.search.assert_not_called()

    @pytest.mark.parametrize("k", [1, 1000])
    def test_accepts_k_at_the_bounds(self, os_client, k):
        from infra.entity_vector_gateway import EntityVectorGateway

        EntityVectorGateway().semantic_search(_vector(), _TENANT, k=k)
        assert os_client.search.call_args.kwargs["body"]["size"] == k
