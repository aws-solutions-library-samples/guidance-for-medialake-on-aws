"""collect-entities 1.3.0: the hour's names state, mint keys, resolve-only.. What is pinned:

* a person resolved by an earlier window of the hour is answered from the ``names``
  state document with no search and no create, and new resolutions are written back
  with ``update`` (merged by key, so a replay changes nothing);
* ``mintKeyTemplate`` puts a mint key on the create, and a 200 (the mint converged on
  an existing entity) counts as matched, not created;
* ``resolveOnly`` creates nothing and writes no edge, and reports what it could not
  resolve.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import handler as h
import pytest
from medialake_node_core.state import NO_CHANGE, StateDocument, StateStore, StateUnavailable
from node_middleware import NodeContext, NodeInput


class Resp:
    def __init__(self, payload: dict[str, Any], status_code: int = 201) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeHttp:
    def __init__(self, *, search: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.search = search or {}
        self.gets: list[dict[str, Any]] = []
        self.posts: list[dict[str, Any]] = []
        self.minted: dict[str, dict[str, Any]] = {}

    def get(self, url: str, params: dict[str, Any] | None = None) -> Resp:
        self.gets.append({"url": url, "params": params or {}})
        if "/v1/entities/asset/" in url:
            return Resp({"data": {"groups": [], "pagination": {}}}, 200)
        if url.endswith("/relationships"):
            return Resp({"data": {"items": []}}, 200)
        return Resp({"data": {"items": self.search.get((params or {}).get("q", ""), [])}}, 200)

    def post(self, url: str, json: dict[str, Any] | None = None) -> Resp:  # noqa: A002
        """``POST /v1/entities/batch`` (the layer's batch client, which 1.3.1 creates
        and links through). Each operation is recorded as the per-call route it
        replaces, so the assertions read the same; a converged mint is ``existed``."""
        body = json or {}
        assert url.endswith("/v1/entities/batch"), url
        base = url[: -len("/batch")]
        results = []
        for op in body["operations"]:
            payload = op["payload"]
            if op["type"] == "create":
                self.posts.append({"url": base, "body": payload})
                key = payload.get("mintKey")
                existed = bool(key and key in self.minted)
                if existed:
                    row = self.minted[key]
                else:
                    row = {
                        "entityId": f"ent-{len(self.posts)}",
                        "entityTypeId": payload.get("entityTypeId"),
                        "name": payload.get("name"),
                    }
                    if key:
                        self.minted[key] = row
                result = {"entityId": row["entityId"], "existed": existed, "coreVersion": 1}
            else:
                if op["type"] == "addAssetRelationship":
                    link = f"{base}/assets/{payload['assetId']}/relationships"
                else:
                    link = f"{base}/{payload.get('entityId')}/relationships"
                self.posts.append({"url": link, "body": payload})
                result = {"relationshipId": f"rel-{len(self.posts)}"}
            results.append(
                {"ref": op["ref"], "type": op["type"], "status": "applied", "result": result}
            )
        return Resp({"data": {"batchId": body["batchId"], "results": results}}, 200)


class FakeScope:
    def __init__(self, value: dict[str, Any] | None = None) -> None:
        self.value = value
        self.revision = 1 if value is not None else 0
        self.updates = 0

    def get(self, name: str) -> StateDocument | None:
        assert name == h.NAMES_SLOT
        if self.value is None:
            return None
        return StateDocument(name=name, value=self.value, revision=self.revision)

    def update(self, name: str, fn: Any, max_attempts: int = 5) -> Any:
        assert name == h.NAMES_SLOT
        result = fn(self.value)
        if result is NO_CHANGE:
            return None
        self.updates += 1
        self.value = result
        self.revision += 1
        return StateDocument(name=name, value=result, revision=self.revision)


class FakeState:
    enabled = True

    def __init__(self, scope: FakeScope) -> None:
        self.scope = scope

    def pipeline(self, group: str | None = None) -> FakeScope:
        return self.scope


def _ctx(http: FakeHttp, config: dict[str, Any], state: FakeState | None) -> NodeContext:
    log = logging.getLogger("test-collect-names")
    log.setLevel(logging.INFO)
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="collect-entities",
        instance_id="inst-1",
        version="1.3.0",
        config=config,
        http=http,
        logger=log,
        state=state,
    )


@pytest.fixture(autouse=True)
def _service_url(monkeypatch):
    # monkeypatch restores a value that was set before, or removes one that was not.
    monkeypatch.setenv("ENTITY_SERVICE_URL", "https://api.test")


_SPEC = {
    "key": "persona",
    "entityTypeId": "person",
    "itemsPath": "participants",
    "namePath": "name",
}


def _config(**overrides: Any) -> dict[str, Any]:
    config = {
        "collect": [dict(_SPEC)],
        "listPath": "segments",
        "assetId": "hour-1",
    }
    config.update(overrides)
    return config


def _data(*names: str) -> dict[str, Any]:
    return {"segments": [{"participants": [{"name": n} for n in names]}]}


def _run(http: FakeHttp, config: dict[str, Any], state: FakeState | None, data: dict[str, Any]):
    return h.handler.__wrapped__(_ctx(http, config, state), NodeInput(data=data)).data


class TestNamesState:
    def test_a_remembered_person_is_neither_searched_nor_created(self):
        scope = FakeScope(
            {
                "schema": "entity-names/1",
                "entries": {
                    "person|ada lovelace": {
                        "entity_id": "p-1",
                        "entity_type_id": "person",
                        "name": "Ada Lovelace",
                    }
                },
            }
        )
        http = FakeHttp()
        out = _run(http, _config(), FakeState(scope), _data("Ada Lovelace"))

        assert out["lookup"]["persona"]["ada lovelace"]["entity_id"] == "p-1"
        assert (out["from_names_state"], out["created"], out["matched"]) == (1, 0, 1)
        assert http.gets == [] and http.posts == []
        assert scope.updates == 0, "nothing new was resolved, so nothing is written"

    def test_a_new_resolution_is_written_back_and_a_replay_changes_nothing(self):
        scope = FakeScope()
        http = FakeHttp()
        out = _run(http, _config(), FakeState(scope), _data("Grace Hopper"))

        entity_id = out["lookup"]["persona"]["grace hopper"]["entity_id"]
        assert scope.value["entries"]["person|grace hopper"]["entity_id"] == entity_id
        assert scope.updates == 1

        again = _run(FakeHttp(), _config(), FakeState(scope), _data("Grace Hopper"))
        assert again["from_names_state"] == 1
        assert scope.updates == 1

    def test_without_wired_state_the_node_behaves_as_1_2(self):
        http = FakeHttp()
        out = _run(http, _config(), None, _data("Ada Lovelace"))
        assert out["created"] == 1
        assert out["from_names_state"] == 0

    def test_the_names_slot_is_optional_in_the_manifest(self):
        manifest = json.loads((Path(h.__file__).parents[1] / "node-manifest.json").read_text())
        (slot,) = manifest["state"]["pipeline"]
        assert (slot["slot"], slot["access"], slot.get("optional")) == (
            h.NAMES_SLOT,
            "read_write",
            True,
        )

    def test_a_pipeline_without_state_runs_the_node_without_memory(self):
        # What the middleware builds for a node the compiler gave no state block:
        # a pipeline without settings.state, or without its pipeline scope.
        store = StateStore(None)
        assert not store.enabled
        http = FakeHttp()
        out = _run(http, _config(), store, _data("Ada Lovelace"))
        assert out["created"] == 1
        assert out["from_names_state"] == 0

    def test_a_state_failure_is_never_read_as_no_names(self):
        class Refusing(FakeState):
            def pipeline(self, group: str | None = None) -> FakeScope:
                raise StateUnavailable("state table unreachable")

        with pytest.raises(StateUnavailable):
            _run(FakeHttp(), _config(), Refusing(FakeScope()), _data("Ada Lovelace"))


class TestMintKey:
    def test_a_created_entity_carries_its_mint_key(self):
        spec = {**_SPEC, "mintKeyTemplate": "{entityTypeId}:{assetId}:{normalizedName}"}
        http = FakeHttp()
        _run(http, _config(collect=[spec]), None, _data("Anne -Katrine Smith"))

        create = next(p for p in http.posts if p["url"].endswith("/v1/entities"))
        assert create["body"]["mintKey"] == "person:hour-1:anne-katrine-smith"

    def test_a_converged_mint_counts_as_matched_not_created(self):
        spec = {**_SPEC, "mintKeyTemplate": "{entityTypeId}:{assetId}:{normalizedName}"}
        http = FakeHttp()
        _run(http, _config(collect=[spec]), None, _data("Ada Lovelace"))
        out = _run(http, _config(collect=[spec]), None, _data("Ada Lovelace"))

        assert (out["created"], out["matched"]) == (0, 1)


class TestResolveOnly:
    def test_nothing_is_created_and_no_edge_is_written(self):
        spec = {**_SPEC, "assetEdge": {"relationshipType": "appearsIn"}}
        http = FakeHttp(
            search={"Ada Lovelace": [{"entityId": "p-1", "name": "Ada Lovelace", "aliases": []}]}
        )
        out = _run(
            http,
            _config(collect=[spec], resolveOnly=True),
            None,
            _data("Ada Lovelace", "Unknown Guest"),
        )

        assert out["lookup"]["persona"]["ada lovelace"]["entity_id"] == "p-1"
        assert "unknown guest" not in out["lookup"]["persona"]
        assert out["unresolved"] == [
            {"key": "persona", "entity_type_id": "person", "name": "Unknown Guest"}
        ]
        assert http.posts == [], "resolve-only writes nothing"
        assert out["created"] == 0
