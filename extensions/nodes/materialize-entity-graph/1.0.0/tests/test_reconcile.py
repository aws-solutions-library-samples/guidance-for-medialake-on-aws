"""materialize-entity-graph 1.14.0 to 1.17.3: ``mode: reconcile``, one pass over the whole asset.

What is pinned:

* an earlier interview over a window no committed item has is archived, with its asset
  link and its outgoing links removed; the current interview is untouched;
* a participant whose speaker is not in the interview any more is removed, one whose
  speaker the run left unnamed is kept, and a person's own participant link is kept;
* the asset's appearances follow the interviews: a moved window is removed, a kept
  participant without one gets it, and a person's own appearance is never removed;
* an on-screen appearance the run did not place is removed, one it placed is kept, and
  an on-screen person is described from the card only when they have no description;
* nothing is written when no item passes ``onlyWhen`` or an item has no root;
* 1.15.0: a template part keeps its own spaces, the 1.14.0 text a pipeline wrote is
  replaced and a person's is not, and an earlier link kept for an unnamed speaker is
  removed when this run names that person as another speaker;
* 1.15.1: a link kept because this run names its person over the same window, but with
  an earlier run's speaker id, is replaced with this run's speaker id and name source, on
  the interview, the asset's windowed appearance and the on-screen appearance;
* 1.17.3: links kept for one unnamed speaker that name different people across the
  asset keep only the person most of them name, who takes the others' place, and
  neither on a tie.
"""

from __future__ import annotations

import os
from typing import Any

import pytest
from handler import handler
from node_middleware import NodeContext, NodeInput

_ASSET = "asset-1"
_CUR = "iv-current"
_OLD = "iv-stale"

_PIPELINE = {
    "origin": "pipeline",
    "writerRun": {"node": {"id": "materialize-entity-graph"}},
}
_PERSON = {"origin": "user"}


class Resp:
    def __init__(self, payload: dict[str, Any] | None = None, status_code: int = 200) -> None:
        self._payload = payload or {}
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeService:
    """Entity rows by entity id, the asset's grouped links, batches, archives, patches."""

    def __init__(
        self,
        *,
        rows: dict[str, list[dict[str, Any]]],
        entities: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.rows = rows
        self.entities = entities or {}
        self.batches: list[dict[str, Any]] = []
        self.archived: list[str] = []
        self.patches: list[tuple[str, dict[str, Any]]] = []

    def _asset_groups(self) -> list[dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        seen: set[str] = set()
        for entity_id, rows in self.rows.items():
            for row in rows:
                if row["sourceId"] != _ASSET or row["relationshipId"] in seen:
                    continue
                seen.add(row["relationshipId"])
                groups.setdefault(row["relationshipType"], []).append(
                    {
                        "relationshipId": row["relationshipId"],
                        "entityId": row["targetId"],
                        "entityType": "interview" if row["targetId"].startswith("iv") else "person",
                        "relationshipType": row["relationshipType"],
                        "attributes": {
                            k: v
                            for k, v in (row.get("metadata") or {}).items()
                            if k in ("startTime", "endTime", "speakerId")
                        },
                        "entityStatus": "active",
                    }
                )
        return [{"relationshipType": k, "links": v} for k, v in groups.items()]

    def get(self, url: str, params: dict[str, Any] | None = None) -> Resp:
        path = url.split("/v1/", 1)[1]
        if path == f"entities/assets/{_ASSET}/relationships":
            return Resp(
                {"data": {"groups": self._asset_groups(), "pagination": {"nextCursor": None}}}
            )
        if path.endswith("/relationships"):
            return Resp({"data": {"items": list(self.rows.get(path.split("/")[1], []))}})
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
        if url.endswith("/archive"):
            self.archived.append(url.split("/v1/entities/", 1)[1].split("/")[0])
            assert body["authorization"]["policyRef"]
            return Resp({"data": {}})
        assert url.endswith("/v1/entities/batch"), url
        self.batches.append(body)
        results = []
        for op in body["operations"]:
            if op["type"] == "removeRelationship":
                rel_id = op["payload"]["relationshipId"]
                for rows in self.rows.values():
                    rows[:] = [r for r in rows if r["relationshipId"] != rel_id]
            results.append(
                {
                    "ref": op["ref"],
                    "type": op["type"],
                    "status": "applied",
                    "result": {"relationshipId": f"rel-new-{len(results)}"},
                }
            )
        return Resp({"data": {"batchId": body["batchId"], "results": results}})

    def ops(self, kind: str) -> list[dict[str, Any]]:
        return [op for batch in self.batches for op in batch["operations"] if op["type"] == kind]

    def removed(self) -> set[str]:
        return {op["payload"]["relationshipId"] for op in self.ops("removeRelationship")}


@pytest.fixture(autouse=True)
def _service_url():
    os.environ["ENTITY_SERVICE_URL"] = "https://api.test"
    yield
    os.environ.pop("ENTITY_SERVICE_URL", None)


_RECONCILE = {
    "rootRelationshipType": "contains-interview",
    "participants": {
        "relationshipType": "has-participant",
        "each": "participants",
        "lookupKey": "persona",
        "namePath": "name",
    },
    "onScreen": {
        "relationshipType": "has-participant",
        "each": "on_screen_speakers",
        "lookupKey": "onScreenSpeaker",
        "describeTemplate": ["{name}, shown on a name card", " as {role}", ", {organization}", "."],
    },
}

_LOOKUP = {
    "persona": {
        "ronali varek": {"entity_id": "p-ronali"},
        "tim stanwick": {"entity_id": "p-tim"},
    },
    "onScreenSpeaker": {"jerold powers": {"entity_id": "p-powers"}},
}

_START, _END = "00:02:06.033", "00:03:36.000"


def _item(**overrides: Any) -> dict[str, Any]:
    item = {
        "kind": "interview",
        "start_time": _START,
        "end_time": _END,
        "participants": [
            {"name": "Ronali Varek", "speaker_id": "SPEAKER_00"},
            {"name": "Tim Stanwick", "speaker_id": "SPEAKER_01"},
            {"name": None, "speaker_id": "SPEAKER_04"},
        ],
        "on_screen_speakers": [
            {
                "name": "Jerold Powers",
                "role": "FEDERAL RESERVE CHAIR",
                "organization": "",
                "time": 77.25,
            }
        ],
    }
    item.update(overrides)
    return item


def _row(
    rel_id: str, rel: str, source: str, target: str, prov: dict[str, Any] | None = None, **meta: Any
) -> dict[str, Any]:
    return {
        "relationshipId": rel_id,
        "relationshipType": rel,
        "sourceId": source,
        "targetId": target,
        "metadata": meta,
        "provenance": prov if prov is not None else _PIPELINE,
    }


def _graph() -> dict[str, list[dict[str, Any]]]:
    """The asset as an earlier round left it, indexed by every entity a row touches."""
    rows = [
        _row("ci-cur", "contains-interview", _ASSET, _CUR, startTime=_START, endTime=_END),
        _row(
            "ci-old",
            "contains-interview",
            _ASSET,
            _OLD,
            startTime="00:29:29.207",
            endTime="00:37:17.001",
        ),
        # current interview -> people
        _row("hp-ronali", "has-participant", _CUR, "p-ronali", speakerId="SPEAKER_00"),
        _row("hp-tim", "has-participant", _CUR, "p-tim", speakerId="SPEAKER_01"),
        _row("hp-robert", "has-participant", _CUR, "p-robert", speakerId="SPEAKER_02"),
        _row("hp-kept", "has-participant", _CUR, "p-unnamed", speakerId="SPEAKER_04"),
        _row("hp-human", "has-participant", _CUR, "p-guest", _PERSON, speakerId="SPEAKER_09"),
        # stale interview -> person
        _row("hp-old", "has-participant", _OLD, "p-caroline", speakerId="SPEAKER_03"),
        # asset -> people (windowed)
        _row("a-ronali", "has-participant", _ASSET, "p-ronali", startTime=_START, endTime=_END),
        _row(
            "a-tim-moved",
            "has-participant",
            _ASSET,
            "p-tim",
            startTime="00:02:05.363",
            endTime=_END,
        ),
        _row("a-robert", "has-participant", _ASSET, "p-robert", startTime=_START, endTime=_END),
        _row(
            "a-caroline",
            "has-participant",
            _ASSET,
            "p-caroline",
            startTime="00:29:29.207",
            endTime="00:37:17.001",
        ),
        _row(
            "a-human",
            "has-participant",
            _ASSET,
            "p-guest",
            _PERSON,
            startTime="00:50:00.000",
            endTime="00:51:00.000",
        ),
        # asset -> people (on screen)
        _row(
            "s-powers",
            "has-participant",
            _ASSET,
            "p-powers",
            evidenceModality="image",
            startTime=77.25,
        ),
        _row(
            "s-austin",
            "has-participant",
            _ASSET,
            "p-austin",
            evidenceModality="image",
            startTime=634.597,
        ),
    ]
    graph: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        for end in (row["sourceId"], row["targetId"]):
            if end != _ASSET:
                graph.setdefault(end, []).append(row)
    return graph


def _run(service: FakeService, items: list[dict[str, Any]]) -> Any:
    ctx = NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="materialize-entity-graph",
        instance_id="n_reconcile_graph",
        version="1.15.1",
        config={
            "mode": "reconcile",
            "items": items,
            "assetId": _ASSET,
            "root": {"entityTypeId": "interview"},
            "onlyWhen": {"path": "kind", "equals": ["interview"]},
            "reconcile": _RECONCILE,
            "lookupPath": _LOOKUP,
        },
        http=service,
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )
    return handler.__wrapped__(ctx, NodeInput(data={}))


def _service() -> FakeService:
    return FakeService(
        rows=_graph(),
        entities={
            "p-powers": {"entityId": "p-powers", "entityTypeId": "person", "metadata": {}},
        },
    )


def test_a_stale_interview_is_archived_with_its_links() -> None:
    service = _service()
    out = _run(service, [_item()])

    assert service.archived == [_OLD]
    assert out.data["roots_retired"] == [_OLD]
    assert {"ci-old", "hp-old", "a-caroline"} <= service.removed()
    assert "ci-cur" not in service.removed()


def test_participants_follow_the_interview() -> None:
    service = _service()
    out = _run(service, [_item()])

    removed = service.removed()
    # SPEAKER_02 is not in this run's interview.
    assert {"hp-robert", "a-robert"} <= removed
    # SPEAKER_04 is in it, unnamed: the earlier person stays; a person's own link stays.
    assert not {"hp-ronali", "hp-tim", "hp-kept", "hp-human", "a-human", "a-ronali"} & removed
    assert out.data["participants_removed"] == 1


def test_appearances_follow_the_interview_windows() -> None:
    service = _service()
    out = _run(service, [_item()])

    assert "a-tim-moved" in service.removed()
    added = {
        (op["payload"]["targetEntityId"], op["payload"]["metadata"]["startTime"])
        for op in service.ops("addAssetRelationship")
    }
    # Tim's appearance over the current window, and the kept unnamed speaker's.
    assert added == {("p-tim", _START), ("p-unnamed", _START)}
    assert out.data["appearances_added"] == 2


def test_on_screen_appearances_follow_the_run_and_are_described_once() -> None:
    service = _service()
    out = _run(service, [_item()])

    assert "s-austin" in service.removed()
    assert "s-powers" not in service.removed()
    assert out.data["on_screen_removed"] == 1
    assert out.data["described"]["written"] == ["p-powers"]
    ((entity_id, body),) = service.patches
    assert entity_id == "p-powers"
    assert body["value"]["description"] == (
        "Jerold Powers, shown on a name card as FEDERAL RESERVE CHAIR."
    )


def test_a_described_on_screen_person_keeps_their_description() -> None:
    service = _service()
    service.entities["p-powers"]["metadata"] = {"description": "Chair of the Federal Reserve."}
    out = _run(service, [_item()])

    assert service.patches == []
    assert out.data["described"]["kept"] == ["p-powers"]


def test_no_committed_interview_writes_nothing() -> None:
    service = _service()
    out = _run(service, [_item(kind="studio")])

    assert out.data["skipped_reason"] == "no_items"
    assert service.batches == [] and service.archived == []


def test_an_item_without_a_root_writes_nothing() -> None:
    service = _service()
    out = _run(service, [_item(), _item(start_time="00:40:00.000", end_time="00:41:00.000")])

    assert out.data["skipped_reason"] == "unmatched_items"
    assert service.batches == [] and service.archived == []


def test_the_1_14_text_a_pipeline_wrote_is_replaced() -> None:
    service = _service()
    service.entities["p-powers"].update(
        metadata={"description": "Jerold Powers, shown on a name cardas FEDERAL RESERVE CHAIR."},
        provenance={"origin": "pipeline"},
    )
    out = _run(service, [_item()])

    assert out.data["described"]["written"] == ["p-powers"]
    ((_entity_id, body),) = service.patches
    assert body["value"]["description"] == (
        "Jerold Powers, shown on a name card as FEDERAL RESERVE CHAIR."
    )


def test_a_persons_edit_in_the_template_shape_is_kept() -> None:
    service = _service()
    service.entities["p-powers"].update(
        metadata={"description": "Jerold Powers, shown on a name card in March."},
        provenance={"origin": "user"},
    )
    out = _run(service, [_item()])

    assert service.patches == []
    assert out.data["described"]["kept"] == ["p-powers"]


def test_an_unnamed_speakers_earlier_person_named_as_another_speaker_is_removed() -> None:
    # An earlier run gave SPEAKER_04 a guest's card. This run leaves SPEAKER_04 unnamed
    # and names that guest as SPEAKER_11 in another interview: the earlier link is the
    # merge, not the speaker.
    service = _service()
    two = ("00:10:00.000", "00:12:00.000")
    service.rows.setdefault("iv-two", []).append(
        _row("ci-two", "contains-interview", _ASSET, "iv-two", startTime=two[0], endTime=two[1])
    )
    lookup = {
        **_LOOKUP,
        "persona": {**_LOOKUP["persona"], "karin dahlin": {"entity_id": "p-unnamed"}},
    }
    second = _item(
        start_time=two[0],
        end_time=two[1],
        participants=[{"name": "Karin Dahlin", "speaker_id": "SPEAKER_11"}],
        on_screen_speakers=[],
    )
    ctx = NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="materialize-entity-graph",
        instance_id="n_reconcile_graph",
        version="1.15.1",
        config={
            "mode": "reconcile",
            "items": [_item(), second],
            "assetId": _ASSET,
            "root": {"entityTypeId": "interview"},
            "onlyWhen": {"path": "kind", "equals": ["interview"]},
            "reconcile": _RECONCILE,
            "lookupPath": lookup,
        },
        http=service,
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )
    handler.__wrapped__(ctx, NodeInput(data={}))

    assert "hp-kept" in service.removed()


def test_a_kept_participant_with_an_earlier_speaker_id_is_replaced() -> None:
    # An earlier run linked Tim under the anchor's SPEAKER_00 over this same window. This
    # run names him as SPEAKER_01: his links must carry SPEAKER_01, or his Voice shows the
    # anchor's turns.
    service = _service()
    for rows in service.rows.values():
        for row in rows:
            if row["relationshipId"] == "hp-tim":
                row["metadata"] = {"speakerId": "SPEAKER_00", "nameSource": "lower_third"}
            if row["relationshipId"] == "a-tim-moved":
                row["metadata"] = {
                    "startTime": _START,
                    "endTime": _END,
                    "speakerId": "SPEAKER_00",
                    "nameSource": "lower_third",
                }
            if row["relationshipId"] == "s-powers":
                row["metadata"] = {
                    "evidenceModality": "image",
                    "startTime": 77.25,
                    "speakerId": "SPEAKER_00",
                }
    item = _item(
        participants=[
            {"name": "Ronali Varek", "speaker_id": "SPEAKER_00"},
            {"name": "Tim Stanwick", "speaker_id": "SPEAKER_01", "name_source": "own_turn"},
            {"name": None, "speaker_id": "SPEAKER_04"},
        ],
        on_screen_speakers=[
            {"name": "Jerold Powers", "role": "", "time": 77.25, "speaker_id": "SPEAKER_03"}
        ],
    )
    out = _run(service, [item])

    assert {"hp-tim", "a-tim-moved", "s-powers"} <= service.removed()
    relinked = {
        op["payload"]["targetEntityId"]: op["payload"]["metadata"]
        for op in service.ops("addRelationship")
    }
    assert relinked["p-tim"]["speakerId"] == "SPEAKER_01"
    assert relinked["p-tim"]["nameSource"] == "own_turn"
    asset_links = [
        (op["payload"]["targetEntityId"], op["payload"]["metadata"])
        for op in service.ops("addAssetRelationship")
    ]
    tim = [m for t, m in asset_links if t == "p-tim"]
    assert tim == [
        {"speakerId": "SPEAKER_01", "nameSource": "own_turn", "startTime": _START, "endTime": _END}
    ]
    powers = [m for t, m in asset_links if t == "p-powers"]
    assert powers == [{"evidenceModality": "image", "startTime": 77.25, "speakerId": "SPEAKER_03"}]
    assert out.data["participants_rewritten"] == 1
    assert out.data["appearances_rewritten"] == 1
    assert out.data["on_screen_rewritten"] == 1
    # Ronali's links already carry this run's speaker: untouched.
    assert not {"hp-ronali", "a-ronali"} & service.removed()


def test_a_link_without_a_speaker_id_is_not_rewritten() -> None:
    service = _service()
    out = _run(service, [_item()])

    # a-ronali has no speakerId; hp-ronali's matches. Neither is an earlier run's speaker.
    assert not {"hp-ronali", "a-ronali", "s-powers"} & service.removed()
    assert out.data["participants_rewritten"] == 0
    assert out.data["appearances_rewritten"] == 0
    assert out.data["on_screen_rewritten"] == 0


def _anchor_programme(labels: list[str]) -> tuple[FakeService, list[dict[str, Any]]]:
    """Interviews whose anchor SPEAKER_01 this run leaves unnamed in every one. An earlier
    run linked ``labels[i]`` to SPEAKER_01 on interview i."""
    rows: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    for i, person in enumerate(labels):
        start, end = f"00:{10 + 2 * i:02d}:00.000", f"00:{11 + 2 * i:02d}:00.000"
        root = f"iv-{i}"
        rows.append(
            _row(f"ci-{i}", "contains-interview", _ASSET, root, startTime=start, endTime=end)
        )
        rows.append(_row(f"hp-{i}", "has-participant", root, person, speakerId="SPEAKER_01"))
        items.append(
            _item(
                start_time=start,
                end_time=end,
                participants=[{"name": None, "speaker_id": "SPEAKER_01"}],
                on_screen_speakers=[],
            )
        )
    graph: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        for end in (row["sourceId"], row["targetId"]):
            if end != _ASSET:
                graph.setdefault(end, []).append(row)
    return FakeService(rows=graph), items


def test_an_earlier_label_beside_the_anchor_on_one_unnamed_slot_is_removed() -> None:
    """1.17.3: an earlier run labelled the anchor's voice "Debate clip" on one interview
    and named her on the others. This run names neither; one voice is one person."""
    service, items = _anchor_programme(["p-anchor"] * 3 + ["p-label"] + ["p-anchor"] * 2)
    out = _run(service, items)

    assert service.removed() == {"hp-3"}
    assert out.data["participants_removed"] == 1
    assert not service.archived
    # The anchor takes the label's place on that interview, under the same speaker.
    assert [
        (op["payload"]["entityId"], op["payload"]["targetEntityId"], op["payload"]["metadata"])
        for op in service.ops("addRelationship")
    ] == [("iv-3", "p-anchor", {"speakerId": "SPEAKER_01"})]
    assert out.data["participants_rewritten"] == 1
    assert "p-label" not in {
        op["payload"]["targetEntityId"] for op in service.ops("addAssetRelationship")
    }


def test_a_tie_on_an_unnamed_slot_keeps_neither_person() -> None:
    service, items = _anchor_programme(["p-one", "p-two"])
    out = _run(service, items)

    assert service.removed() == {"hp-0", "hp-1"}
    assert service.ops("addRelationship") == []
    assert out.data["participants_rewritten"] == 0


def test_one_person_on_an_unnamed_slot_everywhere_is_kept() -> None:
    service, items = _anchor_programme(["p-anchor"] * 4)
    out = _run(service, items)

    assert service.removed() == set()
    assert out.data["participants_removed"] == 0
