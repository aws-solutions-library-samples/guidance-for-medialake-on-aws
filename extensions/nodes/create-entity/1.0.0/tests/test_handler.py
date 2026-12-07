"""Unit tests for the create-entity pipeline node (1.2.0).

Tests:
(a) POST /v1/entities with the camelCase wire body
(b) name resolution: nameSourcePath wins over static name; neither → ValueError
(c) externalIds / metadata sourcePath merge semantics (extracted wins)
(d) entity_id surfaced top-level + entity_created block on step output
(e) non-2xx → RuntimeError carrying the server message
(f) missing entityTypeId → ValueError
(g) env base URL: ENTITY_SERVICE_URL preferred, ASSET_SERVICE_URL fallback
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
from node_middleware import NodeContractError  # noqa: E402

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass
class FakeHttpResponse:
    status_code: int = 201
    body: dict = field(default_factory=dict)

    def json(self) -> Any:
        return self.body


def _created_body(entity_id: str = "entity-abc123") -> dict:
    return {
        "data": {
            "entityId": entity_id,
            "entityTypeId": "person",
            "name": "Ada Lovelace",
            "aliases": [],
            "externalIds": {"tmdb": "42"},
            "status": "active",
        }
    }


@dataclass
class FakeHttpClient:
    response: FakeHttpResponse = field(
        default_factory=lambda: FakeHttpResponse(201, _created_body())
    )
    post_calls: list = field(default_factory=list)

    def post(self, endpoint: str, json: dict | None = None, **kwargs: Any) -> FakeHttpResponse:  # noqa: A002
        self.post_calls.append({"endpoint": endpoint, "json": json, **kwargs})
        return self.response


@dataclass
class FakeNodeContext:
    pipeline_id: str = "pipe-def456"
    execution_id: str = "exec-ghi789"
    correlation_id: str = "corr-jkl012"
    tenant_id: str = "t-abc123"
    node_id: str = "create-entity"
    instance_id: str = "n_create_entity"
    version: str = "1.0.0"
    node_run_id: str = "nr-run-11"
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
    return FakeNodeContext(http=http or FakeHttpClient(), config=config, logger=MagicMock())


BASE_CONFIG = {"entityTypeId": "person", "name": "Ada Lovelace"}


# ---------------------------------------------------------------------------
# (a) the create call
# ---------------------------------------------------------------------------


class TestCreateCall:
    def test_posts_to_entities_endpoint(self):
        http = FakeHttpClient()
        ctx = make_ctx(dict(BASE_CONFIG), http=http)
        handler.__wrapped__(ctx, FakeNodeInput())
        assert len(http.post_calls) == 1
        call = http.post_calls[0]
        assert call["endpoint"] == "https://entity-service.test/v1/entities"
        assert call["json"]["entityTypeId"] == "person"
        assert call["json"]["name"] == "Ada Lovelace"

    def test_asset_service_url_fallback(self, monkeypatch):
        monkeypatch.delenv("ENTITY_SERVICE_URL", raising=False)
        monkeypatch.setenv("ASSET_SERVICE_URL", "https://gateway.test")
        http = FakeHttpClient()
        ctx = make_ctx(dict(BASE_CONFIG), http=http)
        handler.__wrapped__(ctx, FakeNodeInput())
        assert http.post_calls[0]["endpoint"] == "https://gateway.test/v1/entities"

    def test_no_base_url_raises(self, monkeypatch):
        monkeypatch.delenv("ENTITY_SERVICE_URL", raising=False)
        monkeypatch.delenv("ASSET_SERVICE_URL", raising=False)
        ctx = make_ctx(dict(BASE_CONFIG))
        with pytest.raises(RuntimeError, match="ENTITY_SERVICE_URL"):
            handler.__wrapped__(ctx, FakeNodeInput())


# ---------------------------------------------------------------------------
# (b) name resolution
# ---------------------------------------------------------------------------


class TestNameResolution:
    def test_name_source_path_wins(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {
                "entityTypeId": "person",
                "name": "Static",
                "nameSourcePath": "analysis.person_name",
            },
            http=http,
        )
        handler.__wrapped__(ctx, FakeNodeInput(data={"analysis": {"person_name": "Grace Hopper"}}))
        assert http.post_calls[0]["json"]["name"] == "Grace Hopper"

    def test_static_name_when_path_unresolvable(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {"entityTypeId": "person", "name": "Static", "nameSourcePath": "nope.nope"},
            http=http,
        )
        handler.__wrapped__(ctx, FakeNodeInput(data={}))
        assert http.post_calls[0]["json"]["name"] == "Static"

    def test_missing_name_raises(self):
        ctx = make_ctx({"entityTypeId": "person"})
        with pytest.raises(ValueError, match="Missing entity name"):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_missing_entity_type_raises(self):
        ctx = make_ctx({"name": "Ada"})
        with pytest.raises(ValueError, match="entityTypeId"):
            handler.__wrapped__(ctx, FakeNodeInput())


# ---------------------------------------------------------------------------
# (c) merge semantics
# ---------------------------------------------------------------------------


class TestMerges:
    def test_external_ids_extraction_wins(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {
                **BASE_CONFIG,
                "externalIds": {"tmdb": "1", "imdb": "tt9"},
                "externalIdsSourcePath": "lookup.ids",
            },
            http=http,
        )
        handler.__wrapped__(ctx, FakeNodeInput(data={"lookup": {"ids": {"tmdb": "42"}}}))
        assert http.post_calls[0]["json"]["externalIds"] == {
            "tmdb": "42",
            "imdb": "tt9",
        }

    def test_metadata_source_path_wins(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {**BASE_CONFIG, "metadata": {"a": 1, "b": 2}, "sourcePath": "extracted"},
            http=http,
        )
        handler.__wrapped__(ctx, FakeNodeInput(data={"extracted": {"b": 3}}))
        assert http.post_calls[0]["json"]["metadata"] == {"a": 1, "b": 3}


# ---------------------------------------------------------------------------
# (d) step output
# ---------------------------------------------------------------------------


class TestOutput:
    def test_entity_id_top_level_and_block(self):
        ctx = make_ctx(dict(BASE_CONFIG))
        out = handler.__wrapped__(ctx, FakeNodeInput())
        assert out.data["entity_id"] == "entity-abc123"
        block = out.data["entity_created"]
        assert block["entity_id"] == "entity-abc123"
        assert block["entity_type_id"] == "person"
        assert block["name"] == "Ada Lovelace"
        assert block["entity"]["externalIds"] == {"tmdb": "42"}


# ---------------------------------------------------------------------------
# (e) failure surface
# ---------------------------------------------------------------------------


class TestFailures:
    def test_non_2xx_raises_with_server_message(self):
        http = FakeHttpClient(
            response=FakeHttpResponse(404, {"error": {"message": "Unknown entity type 'ghost'"}})
        )
        ctx = make_ctx(dict(BASE_CONFIG), http=http)
        with pytest.raises(RuntimeError, match="Unknown entity type 'ghost'"):
            handler.__wrapped__(ctx, FakeNodeInput())


class TestProvenance:
    def test_the_create_carries_this_run_and_the_upstream_contributions(self):
        """1.1.0: producedBy names this run and every model call whose output named
        the entity, so the Entity Service can stamp the record."""
        http = FakeHttpClient()
        ctx = make_ctx({"entityTypeId": "person", "name": "Grace Hopper"}, http=http)
        inputs = FakeNodeInput(data={"analysis": {}})
        inputs.generation = [
            {
                "role": "interview-extraction",
                "invocationId": "inv-1",
                "model": {
                    "kind": "model",
                    "id": "m",
                    "coordinate": "bedrock/claude",
                    "nameAtWrite": "Claude",
                },
                "prompt": {
                    "kind": "prompt",
                    "id": "01M3DIALOGUE",
                    "version": 1,
                    "nameAtWrite": "Dialogue",
                },
                "hops": 0,
            }
        ]
        handler.__wrapped__(ctx, inputs)
        produced_by = http.post_calls[0]["json"]["producedBy"]
        assert produced_by["runId"] == "nr-run-11"
        [c] = produced_by["contributions"]
        assert c["invocationId"] == "inv-1" and c["hops"] == 1

    def test_without_contributions_the_create_names_only_the_run(self):
        http = FakeHttpClient()
        ctx = make_ctx({"entityTypeId": "person", "name": "Grace Hopper"}, http=http)
        handler.__wrapped__(ctx, FakeNodeInput(data={}))
        assert http.post_calls[0]["json"]["producedBy"] == {"runId": "nr-run-11"}


# ---------------------------------------------------------------------------
# 1.2.0 — identity keys, resolution policy, outcome flags, Map chunks
# ---------------------------------------------------------------------------


@dataclass
class ScriptedHttp:
    """Answers each POST with the next (status, data) pair; records the bodies."""

    answers: list = field(default_factory=list)
    post_calls: list = field(default_factory=list)

    def post(self, endpoint: str, json: dict | None = None, **kwargs: Any):  # noqa: A002
        self.post_calls.append({"endpoint": endpoint, "json": json})
        status, data = self.answers.pop(0) if self.answers else (201, {})
        entity = {"entityId": f"e-{len(self.post_calls)}", "name": json["name"], **data}
        return FakeHttpResponse(status, {"data": entity})


def _key(http, i=0):
    return http.post_calls[i]["json"]["mintKey"]


class TestIdentityKeys:
    def test_organisation_keys_on_name_by_default(self):
        http = ScriptedHttp()
        out = handler.__wrapped__(
            make_ctx({"entityTypeId": "organization", "name": " Acme  Corp "}, http=http),
            FakeNodeInput(),
        )
        assert _key(http) == "identity:v1:organization:name:acme corp"
        assert out.data["resolution"] == {
            "outcome": "created",
            "resolved": False,
            "basis": "name",
            "identityKey": "identity:v1:organization:name:acme corp",
        }

    def test_external_id_wins(self):
        http = ScriptedHttp()
        handler.__wrapped__(
            make_ctx(
                {"entityTypeId": "person", "name": "Ada", "externalIds": {"wikidata": "Q7259"}},
                http=http,
            ),
            FakeNodeInput(),
        )
        assert _key(http) == "identity:v1:person:ext:wikidata:Q7259"

    def test_person_without_corroboration_is_run_scoped_and_flagged(self):
        """Two same-name people must never merge on the name alone."""
        http = ScriptedHttp(answers=[(201, {})])
        out = handler.__wrapped__(
            make_ctx({"entityTypeId": "person", "name": "John Smith"}, http=http), FakeNodeInput()
        )
        assert _key(http).startswith("run:exec-ghi789:n_create_entity:")
        assert out.data["resolution"]["outcome"] == "uncorroborated"
        assert out.data["resolution"]["resolved"] is False
        assert out.data["resolution"]["identityKey"] is None

    def test_person_with_corroboration_keys_on_name_and_field(self):
        http = ScriptedHttp()
        handler.__wrapped__(
            make_ctx(
                {
                    "entityTypeId": "person",
                    "nameSourcePath": "who.name",
                    "corroborateWith": ["affiliation"],
                    "corroborateSourcePath": "who",
                },
                http=http,
            ),
            FakeNodeInput(data={"who": {"name": "John Smith", "affiliation": "Acme"}}),
        )
        assert _key(http) == "identity:v1:person:name+affiliation:john smith|acme"

    def test_run_scoped_key_is_stable_across_retries(self):
        a, b = ScriptedHttp(), ScriptedHttp()
        for http in (a, b):
            handler.__wrapped__(
                make_ctx({"entityTypeId": "person", "name": "J"}, http=http), FakeNodeInput()
            )
        assert _key(a) == _key(b)

    def test_create_policy_never_shares_a_key_across_items(self):
        http = ScriptedHttp()
        ctx = make_ctx(
            {"entityTypeId": "topic", "resolution": "create", "nameSourcePath": "n"}, http=http
        )
        handler.__wrapped__(ctx, FakeNodeInput(data={"n": "Politics", "i": 1}))
        handler.__wrapped__(ctx, FakeNodeInput(data={"n": "Politics", "i": 2}))
        assert _key(http, 0) != _key(http, 1)
        assert all(k.startswith("run:") for k in (_key(http, 0), _key(http, 1)))

    def test_unknown_resolution_is_a_contract_error(self):
        with pytest.raises(NodeContractError, match="resolution"):
            handler.__wrapped__(
                make_ctx({"entityTypeId": "topic", "name": "x", "resolution": "merge"}),
                FakeNodeInput(),
            )

    def test_aliases_from_source_path_are_added_without_the_name(self):
        http = ScriptedHttp()
        handler.__wrapped__(
            make_ctx(
                {
                    "entityTypeId": "organization",
                    "name": "Federal Reserve",
                    "aliases": ["Fed"],
                    "aliasesSourcePath": "a",
                },
                http=http,
            ),
            FakeNodeInput(data={"a": ["FRB", "Fed", "Federal Reserve"]}),
        )
        assert http.post_calls[0]["json"]["aliases"] == ["Fed", "FRB"]


class TestOutcomes:
    def _run(self, answer, config=None):
        http = ScriptedHttp(answers=[answer])
        return handler.__wrapped__(
            make_ctx(config or {"entityTypeId": "topic", "name": "Politics"}, http=http),
            FakeNodeInput(),
        ).data["resolution"]

    def test_converged(self):
        r = self._run((200, {}))
        assert r["outcome"] == "converged" and r["resolved"] is True

    def test_merged_redirect(self):
        r = self._run((200, {"resolvedFrom": "e-old"}))
        assert r == {
            "outcome": "merged_redirect",
            "resolved": True,
            "basis": "name",
            "identityKey": "identity:v1:topic:name:politics",
            "resolvedFrom": "e-old",
        }

    def test_a_run_scoped_200_is_our_own_retry_not_a_resolution(self):
        r = self._run((200, {}), {"entityTypeId": "person", "name": "John Smith"})
        assert r["outcome"] == "uncorroborated" and r["resolved"] is False


class TestMapChunk:
    def _chunk_ctx(self, config, http):
        ctx = make_ctx(config, http=http)
        ctx.map_block = {"manifest_uri": "s3://b/x/manifest.json"}
        ctx.chunk_index = 0
        return ctx

    def test_one_entity_per_item_with_item_relative_paths(self):
        http = ScriptedHttp(answers=[(201, {}), (200, {}), (201, {})])
        out = handler.__wrapped__(
            self._chunk_ctx({"entityTypeId": "topic", "nameSourcePath": "name"}, http),
            FakeNodeInput(
                data={
                    "items": [{"name": "Politics"}, {"name": "politics"}, {"name": "Trade"}],
                    "chunk_index": 0,
                }
            ),
        )
        results = out.data["results"]
        assert [r["resolution"]["outcome"] for r in results] == ["created", "converged", "created"]
        assert _key(http, 0) == _key(http, 1)
        assert out.data["counts"] == {"created": 2, "converged": 1}

    def test_an_item_with_no_name_is_skipped_not_fatal(self):
        http = ScriptedHttp()
        out = handler.__wrapped__(
            self._chunk_ctx({"entityTypeId": "topic", "nameSourcePath": "name"}, http),
            FakeNodeInput(data={"items": [{"name": ""}, {"name": "Trade"}]}),
        )
        assert [r["resolution"]["outcome"] for r in out.data["results"]] == ["skipped", "created"]
        assert len(http.post_calls) == 1

    def test_oversized_chunk_is_refused(self):
        with pytest.raises(NodeContractError, match="items per chunk"):
            handler.__wrapped__(
                self._chunk_ctx(
                    {"entityTypeId": "topic", "nameSourcePath": "name"}, ScriptedHttp()
                ),
                FakeNodeInput(data={"items": [{"name": str(i)} for i in range(51)]}),
            )

    def test_without_a_map_block_items_is_ordinary_data(self):
        http = ScriptedHttp()
        out = handler.__wrapped__(
            make_ctx({"entityTypeId": "topic", "name": "Politics"}, http=http),
            FakeNodeInput(data={"items": [{"name": "x"}]}),
        )
        assert "results" not in out.data and out.data["entity_id"]


class TestManifest:
    def test_map_safe_declarations(self):
        import json as _json
        from pathlib import Path

        m = _json.loads((Path(__file__).parents[1] / "node-manifest.json").read_text())
        assert m["write_scope"] == "item_isolated" and m["map_compatible"] is True
