"""Tests for the EmbeddingSet identity mirror + AssetAccessor client.

Wire contracts verified against
``backend/src/assets/api/routes/manage_embedding_sets.py``:

- POST /v1/assets/{id}/embedding-sets
  201 response: {"data": {"embeddingSetId", "status": "pending", ...}}
- POST /v1/assets/{id}/embedding-sets/{setId}/finalize
  200 response: {"data": {"embeddingSetId", "status", "vectorCount", ...}}
  409: duplicate finalize (readiness is written exactly once).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from medialake_node_core.embedding_set_helpers import compute_embedding_set_id
from node_middleware.assets import AssetAccessor


def _make_response(status_code: int, json_body: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_body
    return resp


def _accessor(fake_http: MagicMock) -> AssetAccessor:
    return AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        http_client=fake_http,
        asset_service_url="https://asset-service.internal",
    )


# ===========================================================================
# Identity mirror
# ===========================================================================


class TestIdentityMirror:
    def test_conformance_vector_matches_the_assets_domain(self):
        """Pinned digest — MUST byte-match
        backend/src/assets/domain/embedding_sets.py. The assets service
        derives the id server-side; a node pre-computing it for keys or
        logging must land on the SAME set."""
        assert (
            compute_embedding_set_id(
                "tenant-a",
                "asset-1",
                "rep-1",
                3,
                "titan-embed",
                "2.0",
                {"window_ms": 6000, "stride_ms": 3000},
            )
            == "es_a77495a91f8cee108c65fc9d0f9afbba"
        )

    def test_sampling_key_order_is_canonicalized(self):
        a = compute_embedding_set_id("t", "a", "r", 1, "m", "1", {"x": 1, "y": 2})
        b = compute_embedding_set_id("t", "a", "r", 1, "m", "1", {"y": 2, "x": 1})
        assert a == b

    def test_required_components_fail_closed(self):
        with pytest.raises(ValueError):
            compute_embedding_set_id("t", "a", "r", 1, "", "1")


# ===========================================================================
# AssetAccessor.create_embedding_set
# ===========================================================================


class TestCreateEmbeddingSet:
    def test_posts_the_registration_and_unwraps_the_id(self):
        http = MagicMock()
        http.post.return_value = _make_response(
            201, {"data": {"embeddingSetId": "es_abc", "status": "pending"}}
        )
        result = _accessor(http).create_embedding_set(
            "a1",
            model_id="titan-embed",
            model_version="2.0",
            representation_id="rep-1",
            version=3,
            sampling={"window_ms": 6000},
            manifest_uri="s3://b/mr/manifest.json",
            expected_chunk_count=3,
            execution_id="exec-1",
            map_run_id="mr-1",
        )
        assert result == {"embedding_set_id": "es_abc", "status": "pending"}
        endpoint, kwargs = http.post.call_args[0][0], http.post.call_args[1]
        assert endpoint == "https://asset-service.internal/v1/assets/a1/embedding-sets"
        body = kwargs["json"]
        assert body["model_id"] == "titan-embed"
        assert body["expected_chunk_count"] == 3
        assert body["map_run_id"] == "mr-1"

    def test_service_error_surfaces_with_the_message(self):
        http = MagicMock()
        http.post.return_value = _make_response(
            404, {"data": None, "error": {"code": "NOT_FOUND", "message": "Asset a1 not found"}}
        )
        with pytest.raises(RuntimeError, match="Asset a1 not found"):
            _accessor(http).create_embedding_set("a1", model_id="m", model_version="1")

    def test_requires_the_wired_http_client(self):
        accessor = AssetAccessor(content_bucket="b", tenant_id="t")
        with pytest.raises(RuntimeError, match="http_client"):
            accessor.create_embedding_set("a1", model_id="m", model_version="1")


# ===========================================================================
# AssetAccessor.finalize_embedding_set
# ===========================================================================


class TestFinalizeEmbeddingSet:
    def test_posts_the_single_readiness_transition(self):
        http = MagicMock()
        http.post.return_value = _make_response(
            200, {"data": {"embeddingSetId": "es_abc", "status": "ready", "vectorCount": 300}}
        )
        result = _accessor(http).finalize_embedding_set(
            "a1",
            "es_abc",
            status="ready",
            accounted_chunk_count=3,
            vector_count=300,
        )
        assert result == {"embedding_set_id": "es_abc", "status": "ready", "vector_count": 300}
        endpoint = http.post.call_args[0][0]
        assert endpoint == (
            "https://asset-service.internal/v1/assets/a1/embedding-sets/es_abc/finalize"
        )
        body = http.post.call_args[1]["json"]
        assert body == {
            "status": "ready",
            "accounted_chunk_count": 3,
            "vector_count": 300,
            "failure_reason": "",
        }

    def test_duplicate_finalize_conflict_is_the_distinct_idempotent_error(self):
        """409 = readiness was already written — a redriven finalize treats
        this as the idempotent case, so it is a DISTINCT error type rather
        than a message to parse."""
        from node_middleware.assets import EmbeddingSetAlreadyFinalizedError

        http = MagicMock()
        http.post.return_value = _make_response(
            409,
            {"data": None, "error": {"code": "CONFLICT", "message": "readiness already written"}},
        )
        with pytest.raises(EmbeddingSetAlreadyFinalizedError, match="readiness already written"):
            _accessor(http).finalize_embedding_set(
                "a1", "es_abc", status="failed", accounted_chunk_count=0, vector_count=0
            )
