"""Unit tests for the build-entity-relationship pipeline node.

Tests:
(a) POST /v1/entities/{source}/relationships with {relationshipType, targetEntityId, metadata}
(b) source resolution: static > sourcePath > inputs.data.entity_id fallback
(c) target resolution: static > sourcePath; missing → ValueError
(d) relationship_created block + entity_id passthrough on output
(e) contract rejection (4xx) surfaces the server message
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import handler  # noqa: E402


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


def _created_body() -> dict:
    return {
        "data": {
            "relationshipId": "rel-123",
            "relationshipType": "member-of",
            "sourceId": "entity-a",
            "targetId": "entity-b",
        }
    }


@dataclass
class FakeHttpResponse:
    status_code: int = 201
    body: dict = field(default_factory=_created_body)

    def json(self) -> Any:
        return self.body


@dataclass
class FakeHttpClient:
    response: FakeHttpResponse = field(default_factory=FakeHttpResponse)
    post_calls: list = field(default_factory=list)

    def post(
        self, endpoint: str, json: dict | None = None, **kwargs: Any
    ) -> FakeHttpResponse:  # noqa: A002
        self.post_calls.append({"endpoint": endpoint, "json": json, **kwargs})
        return self.response


@dataclass
class FakeNodeContext:
    pipeline_id: str = "pipe-def456"
    execution_id: str = "exec-ghi789"
    correlation_id: str = "corr-jkl012"
    tenant_id: str = "t-abc123"
    node_id: str = "build-entity-relationship"
    instance_id: str = "n_build_rel"
    version: str = "1.0.0"
    node_run_id: str = "nr-run-33"
    retry_attempt: int = 0
    parent_pipeline_id: str | None = None
    parent_execution_id: str | None = None
    config: dict = field(default_factory=dict)
    assets: Any = None
    s3: Any = None
    time: Any = None
    events: Any = None
    http: Any = None
    logger: Any = None
    data_bucket: str = "mlake-dev-pipeline-data"
    execution_prefix: str = "executions/t-abc123/pipe-def456/exec-ghi789/"


@dataclass
class FakeNodeInput:
    data: dict = field(default_factory=dict)
    source_instance_id: str = "n_upstream"
    source_handle: str = ""
    artifacts: dict = field(default_factory=dict)


@pytest.fixture(autouse=True)
def _service_urls(monkeypatch):
    monkeypatch.setenv("ENTITY_SERVICE_URL", "https://entity-service.test")


def make_ctx(config: dict, http=None) -> FakeNodeContext:
    return FakeNodeContext(
        http=http or FakeHttpClient(), config=config, logger=MagicMock()
    )


BASE_CONFIG = {
    "relationshipType": "member-of",
    "sourceEntityId": "entity-a",
    "targetEntityId": "entity-b",
}


class TestLinkCall:
    def test_posts_to_source_relationships(self):
        http = FakeHttpClient()
        ctx = make_ctx(dict(BASE_CONFIG), http=http)
        handler.__wrapped__(ctx, FakeNodeInput())
        call = http.post_calls[0]
        assert (
            call["endpoint"]
            == "https://entity-service.test/v1/entities/entity-a/relationships"
        )
        assert call["json"] == {
            "relationshipType": "member-of",
            "targetEntityId": "entity-b",
            "metadata": {},
        }

    def test_edge_metadata_carried(self):
        http = FakeHttpClient()
        ctx = make_ctx({**BASE_CONFIG, "metadata": {"confidence": 0.9}}, http=http)
        handler.__wrapped__(ctx, FakeNodeInput())
        assert http.post_calls[0]["json"]["metadata"] == {"confidence": 0.9}


class TestSourceResolution:
    def test_entity_id_fallback_from_inputs(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {"relationshipType": "member-of", "targetEntityId": "entity-b"}, http=http
        )
        handler.__wrapped__(
            ctx, FakeNodeInput(data={"entity_id": "entity-from-upstream"})
        )
        assert (
            http.post_calls[0]["endpoint"]
            == "https://entity-service.test/v1/entities/entity-from-upstream/relationships"
        )

    def test_source_path_resolution(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {
                "relationshipType": "member-of",
                "targetEntityId": "entity-b",
                "sourceEntityIdSourcePath": "match.entity_id",
            },
            http=http,
        )
        handler.__wrapped__(
            ctx, FakeNodeInput(data={"match": {"entity_id": "entity-x"}})
        )
        assert "entities/entity-x/" in http.post_calls[0]["endpoint"]

    def test_missing_source_raises(self):
        ctx = make_ctx({"relationshipType": "member-of", "targetEntityId": "entity-b"})
        with pytest.raises(ValueError, match="Missing source entity"):
            handler.__wrapped__(ctx, FakeNodeInput(data={}))


class TestTargetResolution:
    def test_target_source_path(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {
                "relationshipType": "member-of",
                "sourceEntityId": "entity-a",
                "targetEntityIdSourcePath": "other.entity_id",
            },
            http=http,
        )
        handler.__wrapped__(
            ctx, FakeNodeInput(data={"other": {"entity_id": "entity-z"}})
        )
        assert http.post_calls[0]["json"]["targetEntityId"] == "entity-z"

    def test_missing_target_raises(self):
        ctx = make_ctx({"relationshipType": "member-of", "sourceEntityId": "entity-a"})
        with pytest.raises(ValueError, match="Missing target entity"):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_missing_type_raises(self):
        ctx = make_ctx({"sourceEntityId": "a", "targetEntityId": "b"})
        with pytest.raises(ValueError, match="relationshipType"):
            handler.__wrapped__(ctx, FakeNodeInput())


class TestOutput:
    def test_relationship_block_and_passthrough(self):
        ctx = make_ctx(dict(BASE_CONFIG))
        out = handler.__wrapped__(ctx, FakeNodeInput())
        assert out.data["entity_id"] == "entity-a"
        assert out.data["relationship_created"] == {
            "relationship_id": "rel-123",
            "relationship_type": "member-of",
            "source_id": "entity-a",
            "target_id": "entity-b",
        }


class TestFailures:
    def test_contract_rejection_surfaces_message(self):
        http = FakeHttpClient(
            response=FakeHttpResponse(
                400, {"error": {"message": "Cardinality exceeded for 'member-of'"}}
            )
        )
        ctx = make_ctx(dict(BASE_CONFIG), http=http)
        with pytest.raises(RuntimeError, match="Cardinality exceeded"):
            handler.__wrapped__(ctx, FakeNodeInput())
