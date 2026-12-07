"""materialize-entity-graph 1.9.0 to 1.13.0: re-running a whole-asset chain on an asset it processed.

What is pinned:

* a stale asset -> interview link is removed through the interview, not the asset (an
  asset has no entity partition, so the removal answered NOT_FOUND and the replacement
  was refused with SCHEMA-024);
* ``root.matchOverlapping`` takes the asset's existing interview whose window is the
  item's when the start-keyed external id missed, and leaves a merely adjacent one alone;
* ``root.metadataNamespace`` rewrites an existing root's declared metadata when it
  differs, and ``root.rewriteWhen`` holds the rewrite back for a skipped summary;
* ``edges[].describeTargetPath`` describes a participant that has no description or a
  pipeline's, and never overwrites a user's edit.

1.10.0:

* ``edges[].replaceOverlapping`` replaces the asset's earlier participant link over the
  same window instead of adding another, and leaves a link in another window alone;
* a root rewrite and a participant description carry the run's contributions;
* ``targetUnverifiedMetadata`` keeps the spelling review flag when the description that
  held it is replaced.

1.11.0:

* with the whole edge set, a moved interview still replaces the person's appearance (the
  link cache no longer hides the rows of an entity whose link was just queued);
* ``replaceOverlapping.containedExceptWindowsOf`` replaces an appearance inside a grown
  interview and keeps one in another interview's window;
* ``edges[].replaceUnplanned`` removes the participant an earlier run resolved to another
  person, never one a person added, and not when a participant went unresolved.

1.12.0:

* ``replaceOverlapping.containedExceptWindowsOf`` replaces a pipeline's appearance whose
  window contains a shrunk interview's window, keeps one that is another interview's
  window, and never removes a person's.

1.13.0:

* ``replaceUnplanned.keepUnclaimed`` keeps the participant of a speaker this run left
  unnamed, and still replaces one whose speaker the run names as somebody else;
* ``replaceUnplanned.orphanWindowsOf`` removes a pipeline's appearance, of a person the
  run did not name, whose window contains the interview's and is no interview's window.
"""

from __future__ import annotations

import os
from typing import Any

import pytest
from handler import handler
from node_middleware import NodeContext, NodeInput

_ASSET = "asset-1"
_IV = "iv-1"


class Resp:
    def __init__(self, payload: dict[str, Any] | None = None, status_code: int = 200) -> None:
        self._payload = payload or {}
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeService:
    """Entities by id, links by entity, the asset's links, batches and metadata writes."""

    def __init__(
        self,
        *,
        entities: dict[str, dict[str, Any]] | None = None,
        links: dict[str, list[dict[str, Any]]] | None = None,
        asset_links: list[dict[str, Any]] | None = None,
        participant_links: list[dict[str, Any]] | None = None,
        versions: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.entities = entities or {}
        self.links = links or {}
        self.asset_links = asset_links or []
        self.participant_links = participant_links or []
        self.versions = versions or {}
        self.batches: list[dict[str, Any]] = []
        self.patches: list[tuple[str, dict[str, Any]]] = []
        self.creates: list[dict[str, Any]] = []

    def get(self, url: str, params: dict[str, Any] | None = None) -> Resp:
        path = url.split("/v1/", 1)[1]
        if path == "entities/relationship-types":
            return Resp(
                {
                    "data": {
                        "items": [
                            {"id": "contains-interview", "cardinality": "one_to_many"},
                            {"id": "has-participant", "cardinality": "many_to_many"},
                        ]
                    }
                }
            )
        if path == f"entities/assets/{_ASSET}/relationships":
            return Resp(
                {
                    "data": {
                        "groups": [
                            {"relationshipType": "contains-interview", "links": self.asset_links},
                            {
                                "relationshipType": "has-participant",
                                "links": self.participant_links,
                            },
                        ],
                        "pagination": {"nextCursor": None},
                    }
                }
            )
        if path.endswith("/versions"):
            entity_id = path.split("/")[1]
            if entity_id not in self.versions:
                return Resp({"error": {"code": "NOT_FOUND"}}, 404)
            return Resp({"data": self.versions[entity_id]})
        if path.endswith("/relationships"):
            return Resp({"data": {"items": self.links.get(path.split("/")[1], [])}})
        if path == "entities":
            query = (params or {}).get("q", "")
            hits = [
                e
                for e in self.entities.values()
                if query in {str(v) for v in (e.get("externalIds") or {}).values()}
            ]
            return Resp({"data": {"items": hits}})
        entity_id = path.split("/")[1]
        if entity_id in self.entities:
            return Resp({"data": self.entities[entity_id]})
        return Resp({"error": {"code": "NOT_FOUND"}}, 404)

    def patch(self, url: str, json: dict[str, Any] | None = None) -> Resp:  # noqa: A002
        entity_id = url.split("/v1/entities/", 1)[1].split("/")[0]
        self.patches.append((entity_id, json or {}))
        return Resp({"data": {}})

    def post(self, url: str, json: dict[str, Any] | None = None) -> Resp:  # noqa: A002
        body = json or {}
        assert url.endswith("/v1/entities/batch"), url
        self.batches.append(body)
        results = []
        for op in body["operations"]:
            result: dict[str, Any] = {}
            if op["type"] == "create":
                self.creates.append(op["payload"])
                result = {"entityId": f"ent-{len(self.creates)}"}
            elif op["type"] == "removeRelationship":
                entity_id = op["payload"]["entityId"]
                rel_id = op["payload"]["relationshipId"]
                rows = self.links.get(entity_id, [])
                if not any(r.get("relationshipId") == rel_id for r in rows):
                    results.append(
                        {
                            "ref": op["ref"],
                            "type": op["type"],
                            "status": "rejected",
                            "error": {"code": "NOT_FOUND", "message": "not found"},
                        }
                    )
                    continue
                rows[:] = [r for r in rows if r.get("relationshipId") != rel_id]
                result = {"relationshipId": rel_id}
            else:
                result = {"relationshipId": f"rel-new-{len(results)}"}
            results.append(
                {"ref": op["ref"], "type": op["type"], "status": "applied", "result": result}
            )
        return Resp({"data": {"batchId": body["batchId"], "results": results}})

    def ops(self, kind: str) -> list[dict[str, Any]]:
        return [op for batch in self.batches for op in batch["operations"] if op["type"] == kind]


@pytest.fixture(autouse=True)
def _service_url():
    os.environ["ENTITY_SERVICE_URL"] = "https://api.test"
    yield
    os.environ.pop("ENTITY_SERVICE_URL", None)


_ROOT = {
    "entityTypeId": "interview",
    "namePath": "subject",
    "externalIdKey": "medialake:interview",
    "externalIdTemplate": "{assetId}:{start_time}",
    "metadataPaths": {
        "description": "description",
        "summaryStatus": "summary_status",
        "startTime": "start_time",
        "endTime": "end_time",
    },
    "metadataNamespace": "entity.interview",
    "rewriteWhen": {"path": "summary_status", "equals": ["summarized"]},
    "matchOverlapping": {"relationshipType": "contains-interview"},
}

_CONTAINS = {
    "relationshipType": "contains-interview",
    "from": {"asset": True},
    "to": {"root": True},
    "metadataPaths": {"startTime": "start_time", "endTime": "end_time"},
}

_PARTICIPANT = {
    "relationshipType": "has-participant",
    "each": "participants",
    "to": {"lookupKey": "persona", "namePath": "name"},
    "describeTargetPath": "description",
}

_LOOKUP = {"persona": {"scarlet fen": {"entity_id": "p-1", "name": "Scarlet Fen"}}}

_SUMMARY = (
    "Scarlet Fen asked a guest about the Columbia campus protests. The guest described "
    "the divestment demands and the university's response, and said trustees would meet."
)


def _item(**overrides: Any) -> dict[str, Any]:
    item = {
        "kind": "interview",
        "subject": "Columbia campus protest and divestment",
        "start_time": "00:17:45.769",
        "end_time": "00:21:12.900",
        "description": _SUMMARY,
        "summary_status": "summarized",
        "participants": [
            {
                "name": "Scarlet Fen",
                "speaker_id": "SPEAKER_05",
                "description": "Scarlet Fen, Northwind anchor, led the interview.",
            }
        ],
    }
    item.update(overrides)
    return item


def _run(service: FakeService, item: dict[str, Any], edges: list[dict[str, Any]]) -> Any:
    ctx = NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="materialize-entity-graph",
        instance_id="n_materialize_graph",
        version="1.13.0",
        config={
            "itemPath": "items.0",
            "assetId": _ASSET,
            "root": _ROOT,
            "edges": edges,
            "lookupPath": "lookup",
        },
        http=service,
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )
    return handler.__wrapped__(ctx, NodeInput(data={"items": [item], "lookup": _LOOKUP}))


def _interview(**metadata: Any) -> dict[str, Any]:
    return {
        "entityId": _IV,
        "entityTypeId": "interview",
        "name": "Columbia campus protest and divestment",
        "externalIds": {"medialake:interview": f"{_ASSET}:00:17:45.769"},
        "metadata": {"description": "Turn to Columbia protests", **metadata},
    }


def _contains_row(end: str) -> dict[str, Any]:
    return {
        "relationshipId": "rel-old",
        "relationshipType": "contains-interview",
        "sourceId": _ASSET,
        "targetId": _IV,
        "metadata": {"startTime": "00:17:45.769", "endTime": end},
    }


def test_a_moved_end_replaces_the_asset_link_through_the_interview() -> None:
    service = FakeService(
        entities={_IV: _interview()}, links={_IV: [_contains_row("00:21:12.768")]}
    )
    out = _run(service, _item(), [_CONTAINS])

    removals = service.ops("removeRelationship")
    assert [op["payload"]["entityId"] for op in removals] == [_IV]
    assert out.data["edges_replaced"] == 1
    assert out.data["created"] is False


def test_a_nudged_start_takes_the_existing_interview_instead_of_minting_one() -> None:
    service = FakeService(
        entities={_IV: _interview()},
        asset_links=[
            {
                "entityId": _IV,
                "entityType": "interview",
                "entityStatus": "active",
                "attributes": {"startTime": "00:17:45.769", "endTime": "00:21:12.768"},
            }
        ],
    )
    out = _run(service, _item(start_time="00:17:45.420"), [])

    assert service.creates == []
    assert out.data["entity_id"] == _IV
    assert out.data["created"] is False


def test_a_trashed_duplicate_is_passed_over_for_the_live_interview() -> None:
    trashed = {**_interview(), "entityId": "iv-dup", "status": "trashed"}
    trashed["externalIds"] = {"medialake:interview": f"{_ASSET}:00:17:45.420"}
    service = FakeService(
        entities={_IV: _interview(), "iv-dup": trashed},
        asset_links=[
            {
                "entityId": "iv-dup",
                "entityType": "interview",
                "entityStatus": "trashed",
                "attributes": {"startTime": "00:17:45.420", "endTime": "00:21:12.768"},
            },
            {
                "entityId": _IV,
                "entityType": "interview",
                "entityStatus": "active",
                "attributes": {"startTime": "00:17:45.769", "endTime": "00:21:12.768"},
            },
        ],
    )
    out = _run(service, _item(start_time="00:17:45.420"), [])

    assert out.data["entity_id"] == _IV
    assert service.creates == []


def test_an_adjacent_interview_is_not_taken_over() -> None:
    service = FakeService(
        asset_links=[
            {
                "entityId": "iv-before",
                "entityType": "interview",
                "entityStatus": "active",
                "attributes": {"startTime": "00:13:18.457", "endTime": "00:17:50.000"},
            }
        ]
    )
    out = _run(service, _item(), [])

    assert len(service.creates) == 1
    assert out.data["created"] is True


def test_an_existing_interview_gets_the_summary_it_lacked() -> None:
    service = FakeService(entities={_IV: _interview()})
    out = _run(service, _item(), [])

    assert out.data["updated"] is True
    ((entity_id, body),) = service.patches
    assert entity_id == _IV
    assert body["namespace"] == "entity.interview"
    assert body["value"]["description"] == _SUMMARY
    assert body["value"]["summaryStatus"] == "summarized"


def test_a_skipped_summary_never_replaces_an_earlier_one() -> None:
    service = FakeService(
        entities={_IV: _interview(description=_SUMMARY, summaryStatus="summarized")}
    )
    out = _run(
        service,
        _item(description="Turn to Columbia protests", summary_status="skipped"),
        [],
    )

    assert out.data["updated"] is False
    assert service.patches == []


def test_an_undescribed_participant_gets_the_sentence() -> None:
    service = FakeService(
        entities={
            _IV: _interview(),
            "p-1": {
                "entityId": "p-1",
                "entityTypeId": "person",
                "metadata": {"sortName": "Scarlet Fen"},
                "provenance": {"origin": "pipeline"},
            },
        }
    )
    out = _run(service, _item(), [_PARTICIPANT])

    person_writes = [(e, b) for e, b in service.patches if e == "p-1"]
    assert len(person_writes) == 1
    assert person_writes[0][1]["namespace"] == "entity.person"
    assert person_writes[0][1]["value"]["description"].startswith("Scarlet Fen, Northwind anchor")
    assert out.data["targets_described"]["written"] == ["p-1"]


def test_a_users_edit_of_a_participant_is_left_alone() -> None:
    service = FakeService(
        entities={
            _IV: _interview(),
            "p-1": {
                "entityId": "p-1",
                "entityTypeId": "person",
                "metadata": {"entity.person": {"description": "Written by an editor."}},
                "provenance": {"origin": "pipeline"},
            },
        },
        versions={
            "p-1": {
                "versions": [{"version": 2, "provenance": {"origin": "user"}}],
                "aliases": {"production": 2},
            }
        },
    )
    out = _run(service, _item(), [_PARTICIPANT])

    assert [e for e, _ in service.patches if e == "p-1"] == []
    assert out.data["targets_described"]["human_edit"] == ["p-1"]


_ASSET_PARTICIPANT = {
    "relationshipType": "has-participant",
    "from": {"asset": True},
    "to": {"lookupKey": "persona", "namePath": "name"},
    "each": "participants",
    "itemMetadataPaths": {"startTime": "start_time", "endTime": "end_time"},
    "replaceOverlapping": {},
}


def _person(**metadata: Any) -> dict[str, Any]:
    return {
        "entityId": "p-1",
        "entityTypeId": "person",
        "metadata": {"sortName": "Scarlet Fen", **metadata},
        "provenance": {"origin": "pipeline"},
    }


def _appearance(rel_id: str, start: str, end: str, source: str = _ASSET) -> dict[str, Any]:
    return {
        "relationshipId": rel_id,
        "relationshipType": "has-participant",
        "sourceId": source,
        "targetId": "p-1",
        "metadata": {"startTime": start, "endTime": end},
    }


def test_a_moved_end_replaces_the_persons_appearance_instead_of_adding_one() -> None:
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={
            "p-1": [
                _appearance("rel-a", "00:17:45.769", "00:21:12.768"),
                _appearance("rel-b", "00:17:45.769", "00:21:21.972"),
                _appearance("rel-other", "00:30:00.000", "00:35:00.000"),
                _appearance("rel-elsewhere", "00:17:45.769", "00:21:12.768", "asset-2"),
            ]
        },
    )
    out = _run(service, _item(end_time="00:21:47.365"), [_ASSET_PARTICIPANT])

    removals = service.ops("removeRelationship")
    assert sorted(op["payload"]["relationshipId"] for op in removals) == ["rel-a", "rel-b"]
    assert {op["payload"]["entityId"] for op in removals} == {"p-1"}
    (added,) = service.ops("addAssetRelationship")
    assert added["payload"]["metadata"]["endTime"] == "00:21:47.365"
    assert out.data["edges_replaced"] == 2
    remaining = {row["relationshipId"] for row in service.links["p-1"]}
    assert {"rel-other", "rel-elsewhere"} <= remaining


def test_an_unchanged_window_still_clears_the_copies_earlier_re_runs_left() -> None:
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={
            "p-1": [
                _appearance("rel-current", "00:17:45.769", "00:21:12.900"),
                _appearance("rel-old", "00:17:45.769", "00:21:12.768"),
            ]
        },
    )
    out = _run(service, _item(), [_ASSET_PARTICIPANT])

    removals = service.ops("removeRelationship")
    assert [op["payload"]["relationshipId"] for op in removals] == ["rel-old"]
    assert service.ops("addAssetRelationship") == []
    assert out.data["edges_existing"] == 1


def test_without_replace_overlapping_the_old_appearance_is_kept() -> None:
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={"p-1": [_appearance("rel-a", "00:17:45.769", "00:21:12.768")]},
    )
    edge = {k: v for k, v in _ASSET_PARTICIPANT.items() if k != "replaceOverlapping"}
    _run(service, _item(end_time="00:21:47.365"), [edge])

    assert service.ops("removeRelationship") == []
    assert len(service.ops("addAssetRelationship")) == 1


_CONTRIBUTION = {
    "invocationId": "inv-summary",
    "prompt": {"kind": "prompt", "id": "p-summary", "coordinate": "interview-summary"},
    "model": {"kind": "model", "id": "bedrock/model"},
    "hops": 1,
}


def test_a_rewrite_and_a_description_credit_the_runs_contributions(monkeypatch) -> None:
    import handler as handler_module

    monkeypatch.setattr(
        handler_module,
        "produced_by",
        lambda *_a, **_k: {"runId": "run-1", "contributions": [_CONTRIBUTION]},
    )
    service = FakeService(entities={_IV: _interview(), "p-1": _person()})
    _run(service, _item(), [_PARTICIPANT])

    bodies = dict(service.patches)
    assert bodies[_IV]["contributions"] == [_CONTRIBUTION]
    assert bodies["p-1"]["contributions"] == [_CONTRIBUTION]


_NOTE = "Spelling normalised by the extraction model and NOT present in the transcript."


def _flagged_participant_edge() -> dict[str, Any]:
    return {
        **_PARTICIPANT,
        "targetUnverifiedWhenPath": "name_spelling_corrected",
        "targetUnverifiedMetadata": {"nameReviewNote": _NOTE},
    }


def test_replacing_the_spelling_note_keeps_it_as_the_review_flag() -> None:
    service = FakeService(entities={_IV: _interview(), "p-1": _person(description=_NOTE)})
    item = _item()
    item["participants"][0]["name_spelling_corrected"] = True
    out = _run(service, item, [_flagged_participant_edge()])

    ((_, body),) = [(e, b) for e, b in service.patches if e == "p-1"]
    assert body["value"]["description"].startswith("Scarlet Fen, Northwind anchor")
    assert body["value"]["nameReviewNote"] == _NOTE
    assert out.data["targets_described"]["written"] == ["p-1"]


def test_an_unflagged_participant_gets_no_review_note() -> None:
    service = FakeService(entities={_IV: _interview(), "p-1": _person()})
    _run(service, _item(), [_flagged_participant_edge()])

    ((_, body),) = [(e, b) for e, b in service.patches if e == "p-1"]
    assert "nameReviewNote" not in body["value"]


def test_a_described_person_missing_only_the_flag_gets_it() -> None:
    sentence = "Scarlet Fen, Northwind anchor, led the interview."
    service = FakeService(entities={_IV: _interview(), "p-1": _person(description=sentence)})
    item = _item()
    item["participants"][0]["name_spelling_corrected"] = True
    out = _run(service, item, [_flagged_participant_edge()])

    ((_, body),) = [(e, b) for e, b in service.patches if e == "p-1"]
    assert body["value"] == {"description": sentence, "nameReviewNote": _NOTE}
    assert out.data["targets_described"]["written"] == ["p-1"]


# --- 1.11.0 -------------------------------------------------------------------------


def _participant_row(rel_id: str, target: str, origin: str = "pipeline") -> dict[str, Any]:
    return {
        "relationshipId": rel_id,
        "relationshipType": "has-participant",
        "sourceId": _IV,
        "targetId": target,
        "metadata": {"speakerId": "SPEAKER_05"},
        "provenance": {"origin": origin},
    }


def test_a_moved_interview_replaces_appearances_with_the_whole_edge_set() -> None:
    # The live chain's shape: the moved contains-interview link is replaced first, which
    # up to 1.10.0 left the interview's and the person's cached rows empty, so the old
    # appearance was never found.
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={
            _IV: [_contains_row("00:21:12.768"), _participant_row("rel-iv-p1", "p-1")],
            "p-1": [
                _participant_row("rel-iv-p1", "p-1"),
                _appearance("rel-a", "00:17:45.769", "00:21:12.768"),
            ],
        },
    )
    out = _run(
        service,
        _item(end_time="00:21:47.365"),
        [_CONTAINS, _PARTICIPANT, _ASSET_PARTICIPANT],
    )

    removed = sorted(op["payload"]["relationshipId"] for op in service.ops("removeRelationship"))
    assert removed == ["rel-a", "rel-old"]
    assert service.ops("addRelationship") == []
    (added,) = [
        op
        for op in service.ops("addAssetRelationship")
        if op["payload"]["relationshipType"] == "has-participant"
    ]
    assert added["payload"]["metadata"]["endTime"] == "00:21:47.365"
    assert out.data["edges_replaced"] == 2


def _grown_edge() -> dict[str, Any]:
    return {
        **_ASSET_PARTICIPANT,
        "replaceOverlapping": {"containedExceptWindowsOf": "contains-interview"},
    }


def _root_link(entity_id: str, start: str, end: str, status: str = "active") -> dict[str, Any]:
    return {
        "entityId": entity_id,
        "entityType": "interview",
        "entityStatus": status,
        "attributes": {"startTime": start, "endTime": end},
    }


def test_an_interview_that_grew_replaces_the_appearance_inside_it() -> None:
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={
            "p-1": [
                _appearance("rel-inside", "00:17:45.769", "00:19:00.000"),
                _appearance("rel-other-iv", "00:19:30.000", "00:21:40.000"),
            ]
        },
        asset_links=[
            _root_link(_IV, "00:17:45.769", "00:21:12.768"),
            _root_link("iv-2", "00:19:30.000", "00:21:40.000"),
        ],
    )
    out = _run(service, _item(end_time="00:21:47.365"), [_grown_edge()])

    removed = [op["payload"]["relationshipId"] for op in service.ops("removeRelationship")]
    assert removed == ["rel-inside"]
    assert out.data["edges_replaced"] == 1


def test_without_contained_the_appearance_inside_is_kept() -> None:
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={"p-1": [_appearance("rel-inside", "00:17:45.769", "00:19:00.000")]},
    )
    _run(service, _item(end_time="00:21:47.365"), [_ASSET_PARTICIPANT])

    assert service.ops("removeRelationship") == []


def _reconciled_participant() -> dict[str, Any]:
    return {**_PARTICIPANT, "replaceUnplanned": {}}


def test_a_participant_resolved_to_another_person_replaces_the_old_one() -> None:
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={
            _IV: [_participant_row("rel-iv-old", "p-old")],
            "p-old": [
                _participant_row("rel-iv-old", "p-old"),
                {
                    **_appearance("rel-old-here", "00:17:45.769", "00:21:12.768"),
                    "targetId": "p-old",
                    "provenance": {"origin": "pipeline"},
                },
                {
                    **_appearance("rel-old-elsewhere", "00:02:54.120", "00:08:48.030"),
                    "targetId": "p-old",
                    "provenance": {"origin": "pipeline"},
                },
            ],
        },
    )
    out = _run(service, _item(), [_reconciled_participant(), _ASSET_PARTICIPANT])

    removals = service.ops("removeRelationship")
    assert sorted(op["payload"]["relationshipId"] for op in removals) == [
        "rel-iv-old",
        "rel-old-here",
    ]
    assert {op["payload"]["entityId"] for op in removals} == {_IV, "p-old"}
    assert out.data["edges_replaced"] == 2


def test_a_participant_a_person_added_is_never_removed() -> None:
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={_IV: [_participant_row("rel-iv-human", "p-human", origin="user")]},
    )
    _run(service, _item(), [_reconciled_participant()])

    assert service.ops("removeRelationship") == []


def test_an_unresolved_participant_holds_the_reconciliation_back() -> None:
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={_IV: [_participant_row("rel-iv-old", "p-old")]},
    )
    item = _item()
    item["participants"].append({"name": "Nobody Known", "speaker_id": "SPEAKER_01"})
    out = _run(service, item, [_reconciled_participant()])

    assert service.ops("removeRelationship") == []
    assert out.data["edges_unresolved"]


# --- 1.12.0 -------------------------------------------------------------------------


def _wide(rel_id: str, start: str, end: str, origin: str = "pipeline") -> dict[str, Any]:
    return {**_appearance(rel_id, start, end), "provenance": {"origin": origin}}


def test_an_interview_that_shrank_replaces_the_wider_appearance() -> None:
    # a5 in round 4: 22:46-37:17 shrank back to 22:46-29:24 (overlap 0.46) and
    # 29:25-36:53 is a separate interview the person is not in. That neighbour covers
    # 0.51 of the wide window, under the 0.6 that would make the wide window its own;
    # 21:13.5-28:00 keeps the same proportion (0.48).
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={"p-1": [_wide("rel-wide", "00:17:45.769", "00:32:00.000")]},
        asset_links=[
            _root_link(_IV, "00:17:45.769", "00:21:12.900"),
            _root_link("iv-2", "00:21:13.500", "00:28:00.000"),
        ],
    )
    out = _run(service, _item(), [_grown_edge()])

    removed = [op["payload"]["relationshipId"] for op in service.ops("removeRelationship")]
    assert removed == ["rel-wide"]
    assert out.data["edges_replaced"] == 1
    (added,) = service.ops("addAssetRelationship")
    assert added["payload"]["metadata"]["endTime"] == "00:21:12.900"


def test_a_wider_window_that_is_another_interviews_is_kept() -> None:
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={"p-1": [_wide("rel-iv-2", "00:17:00.000", "00:30:00.000")]},
        asset_links=[
            _root_link(_IV, "00:17:45.769", "00:21:12.900"),
            _root_link("iv-2", "00:17:00.000", "00:30:00.000"),
        ],
    )
    _run(service, _item(), [_grown_edge()])

    assert service.ops("removeRelationship") == []


def test_a_wider_appearance_a_person_added_is_kept() -> None:
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={"p-1": [_wide("rel-human", "00:17:45.769", "00:32:00.000", origin="user")]},
    )
    _run(service, _item(), [_grown_edge()])

    assert service.ops("removeRelationship") == []


# --- 1.13.0 -------------------------------------------------------------------------


def _slotted_participant(**spec: Any) -> dict[str, Any]:
    return {
        **_PARTICIPANT,
        "metadataPaths": {"speakerId": "speaker_id"},
        "replaceUnplanned": {"keepUnclaimed": "speakerId", **spec},
    }


def _slot_row(rel_id: str, target: str, speaker: str) -> dict[str, Any]:
    return {**_participant_row(rel_id, target), "metadata": {"speakerId": speaker}}


def test_a_speaker_the_run_left_unnamed_keeps_its_person() -> None:
    # a5 in round 5: the two-name card was read with name null, so SPEAKER_00 (the
    # co-anchor) was planned to nobody and 1.12.0 removed her from every interview.
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={
            _IV: [_slot_row("rel-iv-host", "p-host", "SPEAKER_00")],
            "p-host": [
                _slot_row("rel-iv-host", "p-host", "SPEAKER_00"),
                {
                    **_appearance("rel-host-here", "00:17:45.769", "00:21:12.900"),
                    "targetId": "p-host",
                    "provenance": {"origin": "pipeline"},
                },
            ],
        },
    )
    out = _run(service, _item(), [_slotted_participant(), _ASSET_PARTICIPANT])

    assert service.ops("removeRelationship") == []
    assert out.data["edges_replaced"] == 0


def test_a_speaker_named_as_somebody_else_still_replaces_the_old_person() -> None:
    service = FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={_IV: [_slot_row("rel-iv-old", "p-old", "SPEAKER_05")]},
    )
    _run(service, _item(), [_slotted_participant()])

    removed = [op["payload"]["relationshipId"] for op in service.ops("removeRelationship")]
    assert removed == ["rel-iv-old"]


def _orphan_service(origin: str = "pipeline", other_end: str = "00:29:00.000") -> FakeService:
    # Round 5's residual: 22:46-37:17 shrank to 22:46-29:24 with 29:25-36:53 a separate
    # interview, and the co-anchor the run left unnamed kept the wide appearance.
    return FakeService(
        entities={_IV: _interview(), "p-1": _person()},
        links={
            "p-host": [
                {
                    **_appearance("rel-host-wide", "00:17:45.769", "00:32:00.000"),
                    "targetId": "p-host",
                    "provenance": {"origin": origin},
                }
            ]
        },
        asset_links=[
            _root_link(_IV, "00:17:45.769", "00:21:12.900"),
            _root_link("iv-2", "00:21:13.500", other_end),
        ],
        participant_links=[
            {
                "entityId": "p-host",
                "entityType": "person",
                "entityStatus": "active",
                "attributes": {"startTime": "00:17:45.769", "endTime": "00:32:00.000"},
            }
        ],
    )


def test_a_wide_appearance_of_a_person_the_run_did_not_name_is_removed() -> None:
    service = _orphan_service()
    out = _run(
        service,
        _item(),
        [_slotted_participant(orphanWindowsOf="contains-interview"), _ASSET_PARTICIPANT],
    )

    removed = [op["payload"]["relationshipId"] for op in service.ops("removeRelationship")]
    assert removed == ["rel-host-wide"]
    assert out.data["edges_replaced"] == 1


def test_a_wide_appearance_that_is_another_interviews_window_is_kept() -> None:
    service = _orphan_service(other_end="00:32:00.000")
    service.asset_links[1] = _root_link("iv-2", "00:17:00.000", "00:32:00.000")
    _run(
        service,
        _item(),
        [_slotted_participant(orphanWindowsOf="contains-interview"), _ASSET_PARTICIPANT],
    )

    assert service.ops("removeRelationship") == []


def test_a_wide_appearance_a_person_added_is_kept() -> None:
    service = _orphan_service(origin="user")
    _run(
        service,
        _item(),
        [_slotted_participant(orphanWindowsOf="contains-interview"), _ASSET_PARTICIPANT],
    )

    assert service.ops("removeRelationship") == []


def test_without_orphan_windows_the_wide_appearance_is_kept() -> None:
    service = _orphan_service()
    _run(service, _item(), [_slotted_participant(), _ASSET_PARTICIPANT])

    assert service.ops("removeRelationship") == []
