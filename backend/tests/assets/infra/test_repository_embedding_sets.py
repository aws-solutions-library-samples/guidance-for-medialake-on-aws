"""Moto-backed tests for EmbeddingSet storage."""

import boto3
import pytest
from moto import mock_aws

TABLE = "test-assets-table"


def _create_table(ddb):
    return ddb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def repo():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(ddb)
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        yield AssetRepository(TABLE)


def _embedding_set(set_id="es_abc", asset_id="a1", **overrides):
    record = {
        "embedding_set_id": set_id,
        "asset_id": asset_id,
        "representation_id": "rep1",
        "version": 1,
        "model_id": "titan-embed",
        "model_version": "2.0",
        "sampling": {"window_ms": 6000, "stride_ms": 6000},
        "status": "pending",
        "manifest_uri": "s3://b/map-runs/mr1/manifest.json",
        "expected_chunk_count": 3,
        "vector_count": 0,
        "execution_id": "exec-1",
        "map_run_id": "mr1",
        "created_at": "2026-08-08T10:00:00+00:00",
        "updated_at": "2026-08-08T10:00:00+00:00",
    }
    record.update(overrides)
    return record


class TestEmbeddingSetStorage:
    def test_put_get_round_trip(self, repo):
        repo.put_embedding_set("t1", _embedding_set())
        found = repo.get_embedding_set("t1", "a1", "es_abc")
        assert found is not None
        assert found["status"] == "pending"
        assert found["model_id"] == "titan-embed"
        assert "PK" not in found

    def test_deterministic_supersede_resets_the_same_row(self, repo):
        repo.put_embedding_set("t1", _embedding_set())
        assert repo.finalize_embedding_set(
            "t1",
            "a1",
            "es_abc",
            status="ready",
            vector_count=42,
            finalized_at="2026-08-08T11:00:00+00:00",
        )
        # A re-run puts the SAME deterministic id — back to pending.
        repo.put_embedding_set("t1", _embedding_set())
        assert repo.get_embedding_set("t1", "a1", "es_abc")["status"] == "pending"
        assert len(repo.list_embedding_sets("t1", "a1")) == 1

    def test_list_newest_first(self, repo):
        repo.put_embedding_set("t1", _embedding_set("es_a", created_at="2026-08-08T10:00:00+00:00"))
        repo.put_embedding_set("t1", _embedding_set("es_b", created_at="2026-08-08T12:00:00+00:00"))
        sets = repo.list_embedding_sets("t1", "a1")
        assert [s["embedding_set_id"] for s in sets] == ["es_b", "es_a"]

    def test_finalize_is_written_exactly_once(self, repo):
        repo.put_embedding_set("t1", _embedding_set())
        first = repo.finalize_embedding_set(
            "t1",
            "a1",
            "es_abc",
            status="ready",
            vector_count=300,
            finalized_at="2026-08-08T11:00:00+00:00",
        )
        assert first is True
        # Duplicate finalize (retried finalizer) is a no-op, not a rewrite.
        second = repo.finalize_embedding_set(
            "t1",
            "a1",
            "es_abc",
            status="failed",
            vector_count=0,
            finalized_at="2026-08-08T12:00:00+00:00",
            failure_reason="late duplicate",
        )
        assert second is False
        found = repo.get_embedding_set("t1", "a1", "es_abc")
        assert found["status"] == "ready"
        assert found["vector_count"] == 300
        assert found["ready_at"] == "2026-08-08T11:00:00+00:00"

    def test_failed_finalize_records_the_reason_without_ready_at(self, repo):
        repo.put_embedding_set("t1", _embedding_set())
        assert repo.finalize_embedding_set(
            "t1",
            "a1",
            "es_abc",
            status="failed",
            vector_count=100,
            finalized_at="2026-08-08T11:00:00+00:00",
            failure_reason="2/3 chunks accounted",
        )
        found = repo.get_embedding_set("t1", "a1", "es_abc")
        assert found["status"] == "failed"
        assert found["failure_reason"] == "2/3 chunks accounted"
        assert found["ready_at"] == ""

    def test_tenant_partition_is_structural(self, repo):
        repo.put_embedding_set("t1", _embedding_set())
        assert repo.get_embedding_set("t2", "a1", "es_abc") is None

    def test_embedding_sets_never_flood_the_asset_tree(self, repo):
        repo.put_meta_core(
            "t1", "a1", {"asset_id": "a1", "tenant_id": "t1", "entity_type": "asset"}
        )
        repo.put_embedding_set("t1", _embedding_set())
        tree = repo.get_asset_tree("t1", "a1")
        assert all(row.get("entity_type") != "embedding_set" for row in tree)
