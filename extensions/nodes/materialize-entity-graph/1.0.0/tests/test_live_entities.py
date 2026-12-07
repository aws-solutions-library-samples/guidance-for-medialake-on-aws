"""materialize-entity-graph 1.4.0: mint-key roots, open-identity links, outbox actions.. What is pinned:

* a root with ``mintKeyTemplate`` is minted by key and never searched; a replay that
  finds it unchanged writes nothing more, and one whose declared metadata moved is
  rewritten through the governed metadata envelope;
* an ``open`` edge is always posted (the service updates it in place), carries
  ``positionIdentity: open``, and is refused here when an identity field is missing;
* ``mode: actions`` applies every action kind idempotently, reports a permanent
  per-action error instead of raising, fails a dependant with its dependency, and
  retries the step on a 5xx.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

import actions as actions_module
import pytest
from handler import handler
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput, NodePermanentError, NodeTransientError

_TENANT = "t-1"


class Resp:
    def __init__(self, payload: dict[str, Any] | None = None, status_code: int = 200) -> None:
        self._payload = payload or {}
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


def _entity_id(mint_key: str) -> str:
    return f"entity-{uuid.uuid5(uuid.NAMESPACE_URL, f'{_TENANT}:{mint_key}')}"


class FakeService:
    """Entities by mint key, links posted, metadata envelopes, evidence."""

    def __init__(self) -> None:
        self.entities: dict[str, dict[str, Any]] = {}
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.patches: list[tuple[str, dict[str, Any]]] = []
        self.deletes: list[str] = []
        self.gets: list[str] = []
        self.fail: dict[str, Resp] = {}
        self.links: dict[str, list[dict[str, Any]]] = {}

    def _failure(self, url: str) -> Resp | None:
        for fragment, resp in self.fail.items():
            if fragment in url:
                return resp
        return None

    def get(self, url: str, params: dict[str, Any] | None = None) -> Resp:
        self.gets.append(url)
        if url.endswith("/relationship-types"):
            items = [{"id": r, "cardinality": "many_to_many"} for r in ("has-participant",)]
            return Resp({"data": {"items": items}})
        if url.endswith("/relationships"):
            entity_id = url.rsplit("/", 2)[-2]
            return Resp({"data": {"items": self.links.get(entity_id, [])}})
        entity_id = url.rsplit("/", 1)[-1]
        if entity_id in self.entities:
            return Resp({"data": self.entities[entity_id]})
        return Resp({"error": {"code": "NOT_FOUND"}}, 404)

    def post(self, url: str, json: dict[str, Any] | None = None) -> Resp:  # noqa: A002
        body = json or {}
        if url.endswith("/v1/entities/batch"):
            return self._batch(url, body)
        self.posts.append((url, body))
        failure = self._failure(url)
        if failure is not None:
            return failure
        if url.endswith("/v1/entities"):
            row, created = self._mint(body)
            return Resp({"data": row}, 201 if created else 200)
        return Resp({"data": {}}, 201)

    def _mint(self, body: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        entity_id = _entity_id(body["mintKey"]) if body.get("mintKey") else "e-new"
        if entity_id in self.entities:
            return self.entities[entity_id], False
        row = {
            "entityId": entity_id,
            "entityTypeId": body.get("entityTypeId"),
            "name": body.get("name"),
            "aliases": body.get("aliases") or [],
            "metadata": body.get("metadata") or {},
        }
        self.entities[entity_id] = row
        return row, True

    def _batch(self, url: str, body: dict[str, Any]) -> Resp:
        """``POST /v1/entities/batch`` (the layer's batch client, which 1.7.1 creates
        through). Each operation is recorded as the per-call route it replaces, so the
        assertions read the same."""
        base = url[: -len("/batch")]
        results = []
        for op in body["operations"]:
            payload = op["payload"]
            if op["type"] == "create":
                self.posts.append((base, payload))
                row, created = self._mint(payload)
                result = {"entityId": row["entityId"], "existed": not created, "coreVersion": 1}
            elif op["type"] == "addAssetRelationship":
                edge = {k: v for k, v in payload.items() if k != "assetId"}
                self.posts.append((f"{base}/assets/{payload['assetId']}/relationships", edge))
                result = {"relationshipId": f"rel-{len(self.posts)}"}
            elif op["type"] == "addRelationship":
                edge = {k: v for k, v in payload.items() if k != "entityId"}
                self.posts.append((f"{base}/{payload['entityId']}/relationships", edge))
                result = {"relationshipId": f"rel-{len(self.posts)}"}
            else:
                result = {}
            results.append(
                {"ref": op["ref"], "type": op["type"], "status": "applied", "result": result}
            )
        return Resp({"data": {"batchId": body["batchId"], "results": results}})

    def patch(self, url: str, json: dict[str, Any] | None = None) -> Resp:  # noqa: A002
        self.patches.append((url, json or {}))
        failure = self._failure(url)
        return failure if failure is not None else Resp({"data": {}}, 200)

    def delete(self, url: str) -> Resp:
        self.deletes.append(url)
        return Resp({}, 204)


def _ctx(http: FakeService, config: dict[str, Any]) -> NodeContext:
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id=_TENANT,
        node_id="materialize-entity-graph",
        instance_id="inst-1",
        version="1.4.0",
        config=config,
        http=http,
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


@pytest.fixture(autouse=True)
def _service_url():
    os.environ["ENTITY_SERVICE_URL"] = "https://api.test"
    yield
    os.environ.pop("ENTITY_SERVICE_URL", None)


_SEGMENT = {
    "seq": 3,
    "subject": "Rate decision",
    "start_time": "00:16:20.000",
    "end_time": "00:20:50.500",
    "analysis_status": "final",
    "hour_asset_id": "hour-1",
    "source_asset_id": "src-1",
    "participants": [{"entity_id": "p-1", "name": "Ada"}],
}

_ROOT = {
    "entityTypeId": "interview",
    "nameTemplate": "{subject}",
    "mintKeyTemplate": "live-interview:{hour_asset_id}:{seq}",
    "metadataNamespace": "entity.interview",
    "metadataPaths": {
        "analysisStatus": "analysis_status",
        "startTime": "start_time",
        "endTime": "end_time",
    },
}


def _item_config(**overrides: Any) -> dict[str, Any]:
    config = {"root": dict(_ROOT), "edges": [], "itemPath": "items.0", "assetId": "hour-1"}
    config.update(overrides)
    return config


def _run(http: FakeService, config: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    return handler.__wrapped__(_ctx(http, config), NodeInput(data=data)).data


class TestRootByMintKey:
    def test_the_root_is_minted_by_key_and_never_searched(self):
        http = FakeService()
        out = _run(http, _item_config(), {"items": [_SEGMENT]})

        assert out["created"] is True
        assert out["entity_id"] == _entity_id("live-interview:hour-1:3")
        mint = next(body for url, body in http.posts if url.endswith("/v1/entities"))
        assert mint["mintKey"] == "live-interview:hour-1:3"
        assert not [u for u in http.gets if "/v1/entities?" in u or u.endswith("/v1/entities")]

    def test_a_replay_with_unchanged_metadata_writes_nothing_more(self):
        http = FakeService()
        _run(http, _item_config(), {"items": [_SEGMENT]})
        out = _run(http, _item_config(), {"items": [_SEGMENT]})

        assert (out["created"], out["updated"]) == (False, False)
        assert http.patches == []

    def test_a_moved_status_is_rewritten_through_the_metadata_envelope(self):
        http = FakeService()
        live = {**_SEGMENT, "analysis_status": "live"}
        _run(http, _item_config(), {"items": [live]})
        out = _run(http, _item_config(), {"items": [_SEGMENT]})

        assert out["updated"] is True
        url, body = http.patches[-1]
        assert url.endswith(f"/v1/entities/{out['entity_id']}/metadata")
        assert body["namespace"] == "entity.interview"
        assert body["value"]["analysisStatus"] == "final"

    def test_an_unresolvable_mint_key_fails_the_item(self):
        http = FakeService()
        with pytest.raises(Exception, match="mintKeyTemplate"):
            _run(http, _item_config(), {"items": [{**_SEGMENT, "seq": None}]})


_OPEN_EDGE = {
    "relationshipType": "has-participant",
    "each": "participants",
    "to": {"entityIdPath": "entity_id"},
    "positionIdentity": "open",
    "itemMetadataPaths": {
        "startTime": "start_time",
        "endTime": "end_time",
        "sourceAssetId": "source_asset_id",
        "hourAssetId": "hour_asset_id",
    },
}


class TestOpenIdentityEdges:
    def test_an_open_edge_is_always_posted_with_its_identity_marker(self):
        http = FakeService()
        config = _item_config(edges=[_OPEN_EDGE])
        _run(http, config, {"items": [_SEGMENT]})
        _run(http, config, {"items": [_SEGMENT]})

        links = [body for url, body in http.posts if url.endswith("/relationships")]
        assert len(links) == 2, "the service updates in place; the node never skips"
        assert links[0]["metadata"]["positionIdentity"] == "open"
        # No existing-link read: "already linked" is not the question for an open link.
        assert not [u for u in http.gets if u.endswith("/relationships")]

    def test_an_open_edge_without_its_identity_fields_is_refused(self):
        http = FakeService()
        edge = {**_OPEN_EDGE, "itemMetadataPaths": {"startTime": "start_time"}}
        with pytest.raises(ValueError, match="hourAssetId"):
            _run(http, _item_config(edges=[edge]), {"items": [_SEGMENT]})


def _actions_config(**overrides: Any) -> dict[str, Any]:
    config = {
        "mode": "actions",
        "itemPath": "actions",
        "assetId": "hour-1",
        "policyRef": "live-hour-interviews",
    }
    config.update(overrides)
    return config


_UPSERT = {
    "id": "a1",
    "kind": "upsert_interview",
    "entity": {
        "mintKey": "live-interview:hour-1:3",
        "entityTypeId": "interview",
        "name": "Rate decision",
        "metadata": {"analysisStatus": "final", "startTime": "00:16:20.000"},
    },
}
_PARTICIPANTS = {
    "id": "a2",
    "kind": "set_participants",
    "dependsOn": ["a1"],
    "links": [
        {
            "relationshipType": "has-participant",
            "from": {"mintKey": "live-interview:hour-1:3"},
            "to": {"entityId": "p-1"},
            "metadata": {"startTime": "00:16:20.000", "endTime": "00:20:50.500"},
        },
        {
            "relationshipType": "contains-interview",
            "from": {"asset": True},
            "to": {"mintKey": "live-interview:hour-1:3"},
        },
    ],
}


class TestOutboxActions:
    def test_an_interview_and_its_links_are_applied_in_order(self):
        http = FakeService()
        out = _run(http, _actions_config(), {"actions": [_UPSERT, _PARTICIPANTS]})

        assert out["applied"] == ["a1", "a2"]
        assert out["failed"] == []
        link_urls = [url for url, _ in http.posts if url.endswith("/relationships")]
        interview_id = _entity_id("live-interview:hour-1:3")
        assert link_urls == [
            f"https://api.test/v1/entities/{interview_id}/relationships",
            "https://api.test/v1/entities/assets/hour-1/relationships",
        ]

    def test_1_5_0_reads_the_batch_from_the_actions_value(self):
        http = FakeService()
        config = _actions_config(actions=[_UPSERT, _PARTICIPANTS])
        out = _run(http, config, {"asset_id": "hour-1", "vectors_written": 3})
        assert out["applied"] == ["a1", "a2"]

    def test_an_unresolved_actions_reference_is_refused(self):
        with pytest.raises(ValueError, match="did not resolve"):
            _run(FakeService(), _actions_config(actions="{{nodes.decide.output.x}}"), {})

    def test_a_permanent_error_is_reported_and_its_dependants_fail_with_it(self):
        http = FakeService()
        http.fail["/v1/entities"] = Resp(
            {"error": {"code": "ENTITY_VALIDATION", "message": "bad field"}}, 400
        )
        other = {**_UPSERT, "id": "a3", "entity": {**_UPSERT["entity"], "mintKey": "k-2"}}
        out = _run(http, _actions_config(), {"actions": [_UPSERT, _PARTICIPANTS, other]})

        failed = {f["id"]: f for f in out["failed"]}
        assert failed["a1"]["status"] == 400
        assert failed["a1"]["code"] == "ENTITY_VALIDATION"
        assert failed["a2"]["code"] == "ACTION_DEPENDENCY_FAILED"
        # The run kept going: the unrelated action was attempted too.
        assert "a3" in failed or "a3" in out["applied"]

    def test_a_server_error_retries_the_step(self):
        http = FakeService()
        http.fail["/v1/entities"] = Resp({}, 503)
        with pytest.raises(NodeTransientError):
            _run(http, _actions_config(), {"actions": [_UPSERT]})

    def test_voice_evidence_binds_each_voiceprint_and_a_conflict_fails_the_action(self):
        http = FakeService()
        action = {
            "id": "a9",
            "kind": "attach_voice_evidence",
            "evidence": [
                {
                    "entityRef": {"entityId": "p-1"},
                    "vectorIndexId": "vec-s3-0010",
                    "vectorKey": "hour-1#seg:H2:0",
                }
            ],
        }
        out = _run(http, _actions_config(), {"actions": [action]})
        url, body = next((u, b) for u, b in http.posts if u.endswith("/evidence"))
        assert out["applied"] == ["a9"]
        assert url.endswith("/v1/entities/p-1/evidence")
        assert body["modality"] == "voice"
        assert body["pointer"] == {
            "vector_index_id": "vec-s3-0010",
            "vector_key": "hour-1#seg:H2:0",
        }
        assert body["authorization"] == {"policyRef": "live-hour-interviews", "runId": "exec-1"}

        http.fail["/evidence"] = Resp({"error": {"code": "CONFLICT", "message": "held"}}, 409)
        out = _run(http, _actions_config(), {"actions": [action]})
        assert out["failed"][0]["status"] == 409

    def test_archive_uses_the_archive_route_and_tolerates_a_missing_entity(self):
        http = FakeService()
        action = {
            "id": "a5",
            "kind": "archive_interview",
            "entityRef": {"mintKey": "live-interview:hour-1:3"},
            "reason": "retracted",
        }
        http.fail["/archive"] = Resp({}, 404)
        out = _run(http, _actions_config(), {"actions": [action]})
        assert out["applied"] == ["a5"]
        url, body = http.posts[-1]
        assert url.endswith("/archive")
        assert body["reason"] == "retracted"

    def test_an_archive_with_closing_metadata_closes_the_live_interview_first(self):
        # Archiving leaves analysisStatus alone: a retracted on_open interview read live
        # on a final hour on a test deployment until the archive closed it first.
        http = FakeService()
        entity_id = _entity_id("live-interview:hour-1:3")
        http.entities[entity_id] = {"entityId": entity_id, "metadata": {"analysisStatus": "live"}}
        action = {
            "id": "a6",
            "kind": "archive_interview",
            "entityRef": {"mintKey": "live-interview:hour-1:3"},
            "reason": "retracted",
            "metadata": {"analysisStatus": "final", "closedReason": "complete"},
        }
        out = _run(http, _actions_config(), {"actions": [action]})
        assert out["applied"] == ["a6"]
        assert any(u.endswith("/metadata") for u, _ in http.patches)
        assert http.posts[-1][0].endswith("/archive")

    def test_merge_archives_the_loser_naming_the_survivor(self):
        # The merge route refuses every service principal (403), which left the loser
        # a live duplicate; the pipeline archives it instead.
        http = FakeService()
        action = {
            "id": "a9",
            "kind": "merge_interview",
            "entityRef": {"mintKey": "live-interview:hour-1:4"},
            "into": {"mintKey": "live-interview:hour-1:3"},
        }
        out = _run(http, _actions_config(), {"actions": [action]})
        assert out["applied"] == ["a9"]
        url, body = http.posts[-1]
        assert url.endswith(f"/entities/{_entity_id('live-interview:hour-1:4')}/archive")
        assert not any(u.endswith("/merge") for u, _ in http.posts)
        assert _entity_id("live-interview:hour-1:3") in body["reason"]
        assert body["authorization"] == {"policyRef": "live-hour-interviews", "runId": "exec-1"}

    def test_an_unknown_kind_is_a_failed_action_not_a_silent_skip(self):
        http = FakeService()
        out = _run(http, _actions_config(), {"actions": [{"id": "a7", "kind": "explode"}]})
        assert out["failed"][0]["code"] == "ACTION_UNKNOWN_KIND"

    def test_the_mint_key_id_matches_the_service_derivation(self):
        assert actions_module.entity_id_for_mint_key(_TENANT, "k") == _entity_id("k")


class TestFailureInjection:
    """1.6.0: fail_action."""

    def test_fail_action_refuses_its_kinds_before_any_call_and_their_dependants(self):
        http = FakeService()
        fault = [{"point": "fail_action", "hourAssetId": "hour-1", "kinds": ["upsert_interview"]}]
        out = _run(
            http, _actions_config(faultInjection=fault), {"actions": [_UPSERT, _PARTICIPANTS]}
        )
        failed = {f["id"]: f for f in out["failed"]}
        assert out["applied"] == []
        assert (failed["a1"]["status"], failed["a1"]["code"]) == (400, "FAULT_INJECTED")
        assert failed["a2"]["code"] == "ACTION_DEPENDENCY_FAILED"
        assert http.posts == []

    def test_fail_action_by_id_leaves_the_other_actions_applied(self):
        http = FakeService()
        other = {**_UPSERT, "id": "a3", "entity": {**_UPSERT["entity"], "mintKey": "k-2"}}
        fault = [{"point": "fail_action", "hourAssetId": "hour-1", "actionIds": ["a3"]}]
        out = _run(
            http,
            _actions_config(faultInjection=fault),
            {"actions": [_UPSERT, _PARTICIPANTS, other]},
        )
        assert out["applied"] == ["a1", "a2"]
        assert [f["id"] for f in out["failed"]] == ["a3"]

    def test_a_fault_for_another_hour_or_another_step_changes_nothing(self):
        http = FakeService()
        faults = [
            {"point": "fail_action", "hourAssetId": "hour-2", "kinds": ["upsert_interview"]},
            {"point": "kill_after_decide", "hourAssetId": "hour-1"},
        ]
        out = _run(
            http, _actions_config(faultInjection=faults), {"actions": [_UPSERT, _PARTICIPANTS]}
        )
        assert out["applied"] == ["a1", "a2"] and out["failed"] == []

    def test_a_malformed_fault_setting_fails_the_run(self):
        fault = [{"point": "fail_action", "hourAssetId": "hour-1"}]
        with pytest.raises(NodePermanentError, match="kinds or actionIds"):
            _run(FakeService(), _actions_config(faultInjection=fault), {"actions": [_UPSERT]})


def test_an_actions_output_matches_the_declared_schema() -> None:
    """Live-hour pipelines read ``applied`` and ``failed`` from this shape."""
    manifest = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
    out = _run(FakeService(), _actions_config(), {"actions": [_UPSERT, _PARTICIPANTS]})
    assert_output_matches_manifest(
        out,
        manifest,
        absent_ok=(
            "skipped_reason",
            "entity_id",
            "entity_type_id",
            "name",
            "external_id",
            "created",
            "updated",
            "edges_created",
            "edges_existing",
            "edges_replaced",
            "edges_unresolved",
            # 1.9.0: item mode only; the actions form describes no edge targets.
            "targets_described",
            # 1.17.0: item mode, only when the option is declared.
            "edges_superseded",
            "edges_without_root",
            "root_skipped",
            "root_match",
            "root_window_overlap",
            "root_renamed",
            "edges_moved",
            # 1.14.0: reconcile mode only.
            "roots_current",
            "roots_retired",
            "participants_removed",
            "appearances_removed",
            "appearances_added",
            "on_screen_removed",
            "described",
        ),
        label="actions",
    )
