"""Unit tests for the build-asset-relationship pipeline node.

Tests:
(a) targetKind=asset → POST /v1/assets/{id}/relationships {targetAssetId, type}
(b) targetKind=entity → POST /v1/entities/assets/{id}/relationships {relationshipType, targetEntityId}
(c) asset id fallback chain (config → detail.asset_id → asset_id)
(d) targetIdSourcePath wins over static targetId
(e) unknown asset edge type fails fast with the valid set
(f) output shapes per kind + asset_id passthrough
(g) server rejection surfaces the message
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


def _asset_edge_body() -> dict:
    return {
        "data": {
            "sourceAssetId": "asset-1",
            "targetAssetId": "asset-2",
            "type": "GROUPED_WITH",
            "metadata": {},
        }
    }


def _entity_edge_body() -> dict:
    return {
        "data": {
            "relationshipId": "rel-9",
            "relationshipType": "depicts",
            "sourceId": "asset-1",
            "targetId": "entity-b",
        }
    }


@dataclass
class FakeHttpResponse:
    status_code: int = 201
    body: dict = field(default_factory=_asset_edge_body)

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
    node_id: str = "build-asset-relationship"
    instance_id: str = "n_build_asset_rel"
    version: str = "1.0.0"
    node_run_id: str = "nr-run-44"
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
    monkeypatch.setenv("ASSET_SERVICE_URL", "https://gateway.test")
    monkeypatch.delenv("ENTITY_SERVICE_URL", raising=False)


def make_ctx(config: dict, http=None) -> FakeNodeContext:
    return FakeNodeContext(
        http=http or FakeHttpClient(), config=config, logger=MagicMock()
    )


ASSET_CONFIG = {
    "targetKind": "asset",
    "relationshipType": "GROUPED_WITH",
    "assetId": "asset-1",
    "targetId": "asset-2",
}
ENTITY_CONFIG = {
    "targetKind": "entity",
    "relationshipType": "depicts",
    "assetId": "asset-1",
    "targetId": "entity-b",
}


class TestAssetEdge:
    def test_posts_asset_relationship(self):
        http = FakeHttpClient()
        ctx = make_ctx(dict(ASSET_CONFIG), http=http)
        handler.__wrapped__(ctx, FakeNodeInput())
        call = http.post_calls[0]
        assert (
            call["endpoint"] == "https://gateway.test/v1/assets/asset-1/relationships"
        )
        assert call["json"] == {
            "targetAssetId": "asset-2",
            "type": "GROUPED_WITH",
            "metadata": {},
        }

    def test_lowercase_type_normalized(self):
        http = FakeHttpClient()
        ctx = make_ctx({**ASSET_CONFIG, "relationshipType": "grouped_with"}, http=http)
        handler.__wrapped__(ctx, FakeNodeInput())
        assert http.post_calls[0]["json"]["type"] == "GROUPED_WITH"

    def test_unknown_edge_type_fails_fast(self):
        ctx = make_ctx({**ASSET_CONFIG, "relationshipType": "FRIENDS_WITH"})
        with pytest.raises(ValueError, match="Unknown asset relationship type"):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_output_shape(self):
        ctx = make_ctx(dict(ASSET_CONFIG))
        out = handler.__wrapped__(ctx, FakeNodeInput())
        assert out.data["asset_id"] == "asset-1"
        assert out.data["relationship_created"] == {
            "source_asset_id": "asset-1",
            "target_asset_id": "asset-2",
            "type": "GROUPED_WITH",
        }


class TestEntityEdge:
    def test_posts_entity_relationship(self):
        http = FakeHttpClient(response=FakeHttpResponse(201, _entity_edge_body()))
        ctx = make_ctx(dict(ENTITY_CONFIG), http=http)
        handler.__wrapped__(ctx, FakeNodeInput())
        call = http.post_calls[0]
        assert (
            call["endpoint"]
            == "https://gateway.test/v1/entities/assets/asset-1/relationships"
        )
        assert call["json"] == {
            "relationshipType": "depicts",
            "targetEntityId": "entity-b",
            "metadata": {},
            "producedBy": {"runId": "nr-run-44"},
        }

    def test_entity_service_url_override(self, monkeypatch):
        monkeypatch.setenv("ENTITY_SERVICE_URL", "https://entities.test")
        http = FakeHttpClient(response=FakeHttpResponse(201, _entity_edge_body()))
        ctx = make_ctx(dict(ENTITY_CONFIG), http=http)
        handler.__wrapped__(ctx, FakeNodeInput())
        assert http.post_calls[0]["endpoint"].startswith("https://entities.test/")

    def test_output_shape(self):
        http = FakeHttpClient(response=FakeHttpResponse(201, _entity_edge_body()))
        ctx = make_ctx(dict(ENTITY_CONFIG), http=http)
        out = handler.__wrapped__(ctx, FakeNodeInput())
        assert out.data["relationship_created"] == {
            "relationship_id": "rel-9",
            "relationship_type": "depicts",
            "source_id": "asset-1",
            "target_id": "entity-b",
        }


class TestRunProvenance:
    """Activity rows show the pipeline run and step because the link carries the run."""

    def _entity_http(self):
        return FakeHttpClient(response=FakeHttpResponse(201, _entity_edge_body()))

    def test_entity_link_carries_the_node_run_id_and_no_identity_or_step(self):
        http = self._entity_http()
        handler.__wrapped__(make_ctx(dict(ENTITY_CONFIG), http=http), FakeNodeInput())
        produced_by = http.post_calls[0]["json"]["producedBy"]
        assert produced_by == {"runId": "nr-run-44"}
        assert not {"step", "actor", "userId"} & set(produced_by)

    def test_entity_link_carries_contributions_that_reached_the_node(self):
        http = self._entity_http()
        generation = [
            {
                "invocationId": "inv-1",
                "model": {"id": "model-a", "nameAtWrite": "Model A"},
                "role": "generation",
            }
        ]
        handler.__wrapped__(
            make_ctx(dict(ENTITY_CONFIG), http=http),
            FakeNodeInput(data={"generation": generation}),
        )
        produced_by = http.post_calls[0]["json"]["producedBy"]
        assert produced_by["runId"] == "nr-run-44"
        assert [c["invocationId"] for c in produced_by["contributions"]] == ["inv-1"]

    def test_entity_link_without_a_run_id_sends_no_provenance(self):
        http = self._entity_http()
        ctx = make_ctx(dict(ENTITY_CONFIG), http=http)
        ctx.node_run_id = ""
        handler.__wrapped__(ctx, FakeNodeInput())
        assert "producedBy" not in http.post_calls[0]["json"]

    def test_asset_to_asset_link_is_unchanged(self):
        http = FakeHttpClient()
        handler.__wrapped__(make_ctx(dict(ASSET_CONFIG), http=http), FakeNodeInput())
        assert "producedBy" not in http.post_calls[0]["json"]


class TestResolution:
    def test_asset_id_fallback_detail(self):
        http = FakeHttpClient()
        config = {k: v for k, v in ASSET_CONFIG.items() if k != "assetId"}
        ctx = make_ctx(config, http=http)
        handler.__wrapped__(
            ctx, FakeNodeInput(data={"detail": {"asset_id": "asset-77"}})
        )
        assert "assets/asset-77/" in http.post_calls[0]["endpoint"]

    def test_target_source_path_wins(self):
        http = FakeHttpClient(response=FakeHttpResponse(201, _entity_edge_body()))
        ctx = make_ctx(
            {
                **ENTITY_CONFIG,
                "targetIdSourcePath": "entity_id",
                "targetId": "static-loses",
            },
            http=http,
        )
        handler.__wrapped__(ctx, FakeNodeInput(data={"entity_id": "entity-dynamic"}))
        assert http.post_calls[0]["json"]["targetEntityId"] == "entity-dynamic"

    def test_missing_target_raises(self):
        ctx = make_ctx(
            {"targetKind": "asset", "relationshipType": "GROUPED_WITH", "assetId": "a"}
        )
        with pytest.raises(ValueError, match="Missing target id"):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_bad_target_kind_raises(self):
        ctx = make_ctx({"targetKind": "collection", "relationshipType": "GROUPED_WITH"})
        with pytest.raises(ValueError, match="targetKind"):
            handler.__wrapped__(ctx, FakeNodeInput())


class TestFailures:
    def test_rejection_surfaces_message(self):
        http = FakeHttpClient(
            response=FakeHttpResponse(
                404, {"error": {"message": "Target entity not found"}}
            )
        )
        ctx = make_ctx(dict(ENTITY_CONFIG), http=http)
        with pytest.raises(RuntimeError, match="Target entity not found"):
            handler.__wrapped__(ctx, FakeNodeInput())
