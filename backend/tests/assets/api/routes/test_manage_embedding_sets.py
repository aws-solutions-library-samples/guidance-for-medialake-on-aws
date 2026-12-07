"""EmbeddingSet routes — registration, single readiness
transition, list/detail, and the readiness announcement."""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


class FakeAssetRepo:
    """Stateful in-memory EmbeddingSet store — finalize needs real
    conditional-transition semantics, not MagicMock."""

    def __init__(self):
        self.sets: dict[tuple[str, str, str], dict] = {}

    def find_meta_core(self, tenant_id, asset_id):
        return {"asset_id": asset_id} if asset_id == "a1" else None

    def put_embedding_set(self, tenant_id, record):
        key = (tenant_id, record["asset_id"], record["embedding_set_id"])
        self.sets[key] = dict(record)

    def get_embedding_set(self, tenant_id, asset_id, set_id):
        record = self.sets.get((tenant_id, asset_id, set_id))
        return dict(record) if record else None

    def list_embedding_sets(self, tenant_id, asset_id):
        rows = [dict(r) for (t, a, _s), r in self.sets.items() if t == tenant_id and a == asset_id]
        return sorted(rows, key=lambda r: r["created_at"], reverse=True)

    def finalize_embedding_set(
        self,
        tenant_id,
        asset_id,
        set_id,
        *,
        status,
        vector_count,
        finalized_at,
        failure_reason="",
        provenance=None,
    ):
        record = self.sets.get((tenant_id, asset_id, set_id))
        if record is None or record["status"] != "pending":
            return False
        record.update(
            status=status,
            vector_count=vector_count,
            updated_at=finalized_at,
            ready_at=finalized_at if status == "ready" else "",
            failure_reason=failure_reason,
        )
        if provenance:
            record["provenance"] = provenance
        return True


def _ctx():
    ctx = MagicMock()
    ctx.tenant_id = "t1"
    ctx.user_id = "u1"
    ctx.correlation_id = "req-1"
    return ctx


def _event(method, path, body=None):
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {},
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _resolve(event):
    from api.handler import handler

    lambda_ctx = MagicMock()
    lambda_ctx.function_name = "test-function"
    lambda_ctx.memory_limit_in_mb = 128
    lambda_ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:test"
    lambda_ctx.aws_request_id = "test-request-id"
    result = handler(event, lambda_ctx)
    return result.get("statusCode", 200), json.loads(result.get("body") or "{}")


@pytest.fixture
def repo(monkeypatch):
    fake = FakeAssetRepo()
    monkeypatch.setattr("routes.manage_embedding_sets._repository", fake)
    return fake


@pytest.fixture
def published(monkeypatch):
    events = []
    monkeypatch.setattr("routes.manage_embedding_sets.publish_event", events.append)
    return events


def _create_body(**overrides):
    body = {
        "representation_id": "rep1",
        "version": 1,
        "model_id": "titan-embed",
        "model_version": "2.0",
        "sampling": {"window_ms": 6000},
        "manifest_uri": "s3://b/mr1/manifest.json",
        "expected_chunk_count": 3,
        "execution_id": "exec-1",
        "map_run_id": "mr1",
    }
    body.update(overrides)
    return body


@patch("routes.manage_embedding_sets.get_current_context")
def test_create_registers_a_pending_set_with_deterministic_id(mock_ctx, repo, published):
    mock_ctx.return_value = _ctx()
    status, body = _resolve(_event("POST", "/assets/a1/embedding-sets", _create_body()))
    assert status == 201
    first_id = body["data"]["embeddingSetId"]
    assert first_id.startswith("es_")
    assert body["data"]["status"] == "pending"

    # Same source + model + sampling ⇒ SAME id (supersede, not duplicate).
    status, body = _resolve(_event("POST", "/assets/a1/embedding-sets", _create_body()))
    assert body["data"]["embeddingSetId"] == first_id
    assert len(repo.sets) == 1

    # A different model version is a NEW set.
    status, body = _resolve(
        _event("POST", "/assets/a1/embedding-sets", _create_body(model_version="2.1"))
    )
    assert body["data"]["embeddingSetId"] != first_id


@patch("routes.manage_embedding_sets.get_current_context")
def test_create_404s_for_a_missing_asset(mock_ctx, repo, published):
    mock_ctx.return_value = _ctx()
    status, _ = _resolve(_event("POST", "/assets/ghost/embedding-sets", _create_body()))
    assert status == 404


@patch("routes.manage_embedding_sets.get_current_context")
def test_finalize_transitions_once_and_announces_once(mock_ctx, repo, published):
    mock_ctx.return_value = _ctx()
    _, created = _resolve(_event("POST", "/assets/a1/embedding-sets", _create_body()))
    set_id = created["data"]["embeddingSetId"]

    status, body = _resolve(
        _event(
            "POST",
            f"/assets/a1/embedding-sets/{set_id}/finalize",
            {"status": "ready", "accounted_chunk_count": 3, "vector_count": 300},
        )
    )
    assert status == 200
    assert body["data"]["status"] == "ready"
    assert body["data"]["vectorCount"] == 300
    assert len(published) == 1
    event = published[0]
    assert event.detail_type == "EmbeddingSetReady"
    assert event.status == "ready"
    # The set's one provenance stamp: no run was claimed, so the principal, and the
    # representation it embedded as what it was derived from.
    assert event.provenance["origin"] == "user"
    assert event.provenance["derivedFrom"] == [{"kind": "representation", "id": "rep1"}]
    assert event.vector_count == 300
    assert event.map_run_id == "mr1"

    # Readiness is written exactly once — the duplicate is a 409, no re-announce.
    status, _ = _resolve(
        _event(
            "POST",
            f"/assets/a1/embedding-sets/{set_id}/finalize",
            {"status": "failed", "accounted_chunk_count": 0, "vector_count": 0},
        )
    )
    assert status == 409
    assert len(published) == 1


@patch("routes.manage_embedding_sets.get_current_context")
def test_ready_requires_all_expected_chunks_accounted(mock_ctx, repo, published):
    mock_ctx.return_value = _ctx()
    _, created = _resolve(_event("POST", "/assets/a1/embedding-sets", _create_body()))
    set_id = created["data"]["embeddingSetId"]

    status, _ = _resolve(
        _event(
            "POST",
            f"/assets/a1/embedding-sets/{set_id}/finalize",
            {"status": "ready", "accounted_chunk_count": 2, "vector_count": 200},
        )
    )
    assert status == 409
    assert published == []

    # The honest outcome for partial accounting is `failed`.
    status, body = _resolve(
        _event(
            "POST",
            f"/assets/a1/embedding-sets/{set_id}/finalize",
            {
                "status": "failed",
                "accounted_chunk_count": 2,
                "vector_count": 200,
                "failure_reason": "2/3 chunks accounted",
            },
        )
    )
    assert status == 200
    assert body["data"]["status"] == "failed"
    assert published[0].status == "failed"
    assert published[0].failure_reason == "2/3 chunks accounted"


@patch("routes.manage_embedding_sets.get_current_context")
def test_list_and_detail(mock_ctx, repo, published):
    mock_ctx.return_value = _ctx()
    _, created = _resolve(_event("POST", "/assets/a1/embedding-sets", _create_body()))
    set_id = created["data"]["embeddingSetId"]

    status, body = _resolve(_event("GET", "/assets/a1/embedding-sets"))
    assert status == 200
    assert [s["embeddingSetId"] for s in body["data"]["items"]] == [set_id]

    status, body = _resolve(_event("GET", f"/assets/a1/embedding-sets/{set_id}"))
    assert status == 200
    assert body["data"]["embeddingSetId"] == set_id

    status, _ = _resolve(_event("GET", "/assets/a1/embedding-sets/es_missing"))
    assert status == 404
