"""Unit tests for the materialize-entity-graph node handler.

What is worth pinning is idempotence and refusal to invent:

* a re-run creates nothing — proved by reading the existing links, because the
  Entity Service mints a fresh relationship id every time and has no 409,
* an item the gate rejects writes nothing and is not an error,
* an edge whose endpoint is missing from the lookup is reported, never invented,
* an edge whose source is not the root still works, paired inside one source
  object so a role cannot be crossed between two people,
* nothing in the node names an interview.

The fourth endpoint form, and the hole beside it, are closed:

* an edge can target an id the source ALREADY holds (`entityIdPath`), which is
  the only correct way to link something an upstream resolver identified — and
  the only endpoint form that is unconditionally Map-safe on a shared target,
* an endpoint that declares keys, none of which is an endpoint form, is REFUSED.
  It used to validate against an open schema, fall through to the no-name branch,
  and produce no edge, no finding and no error,
* an endpoint that declares NOTHING is still not a finding — that line is the
  same one the node already drew between an absent name and an unresolvable one,
* the config schema and the handler are asserted to agree on the closed set, and
  every shipped edge config is asserted to still validate against it.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

import handler as handler_module
import pytest
from handler import handler
from medialake_node_core.entity_batch import (
    EntityBatchFailed,
    EntityBatchIncomplete,
    EntityBatchRetryable,
)
from medialake_node_core.errors import NodeTransientError
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput


class FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeHttp:
    """A tiny Entity Service: entities by external id, links by source."""

    #: Everything the news-interview preset links with, published.
    PUBLISHED = (
        "contains-interview",
        "has-participant",
        "about-topic",
        "mentions",
        "mentions",
        "affiliated-with",
    )

    def __init__(
        self,
        *,
        entities: list[dict[str, Any]] | None = None,
        links: dict[str, list[dict[str, Any]]] | None = None,
        published: tuple[str, ...] | None = None,
        cardinality: dict[str, str] | None = None,
    ) -> None:
        self.entities = entities or []
        self.links = links or {}
        self.published = self.PUBLISHED if published is None else published
        self.cardinality = cardinality or {}
        self.deletes: list[str] = []
        self.gets: list[str] = []
        self.creates: list[dict[str, Any]] = []
        self.edges: list[dict[str, Any]] = []
        self.batches: list[dict[str, Any]] = []
        self.renames: list[dict[str, Any]] = []

    def get(self, url: str, params: dict[str, Any] | None = None) -> FakeResponse:
        self.gets.append(url)
        if url.endswith("/relationship-types"):
            return FakeResponse(
                {
                    "data": {
                        "items": [
                            {"id": r, "cardinality": self.cardinality.get(r, "many_to_many")}
                            for r in self.published
                        ]
                    }
                }
            )
        if "/entities/assets/" in url and url.endswith("/relationships"):
            # The asset relationships route: the asset's outgoing links grouped by type,
            # derived from the entity-side rows so a removal is visible here too.
            asset_id = url.rsplit("/", 2)[-2]
            names = {str(e.get("entityId")): e.get("name") for e in self.entities}
            groups: dict[str, list[dict[str, Any]]] = {}
            seen: set[str] = set()
            for rows in self.links.values():
                for row in rows:
                    rid = str(row.get("relationshipId") or "")
                    if row.get("sourceId") != asset_id or rid in seen:
                        continue
                    seen.add(rid)
                    groups.setdefault(str(row["relationshipType"]), []).append(
                        {
                            "relationshipId": rid,
                            "entityId": row["targetId"],
                            "entityType": row.get("targetType", "interview"),
                            "name": names.get(str(row["targetId"]), row.get("name")),
                            "attributes": row.get("metadata") or {},
                        }
                    )
            return FakeResponse(
                {
                    "data": {
                        "groups": [
                            {"relationshipType": t, "count": len(v), "links": v}
                            for t, v in groups.items()
                        ]
                    }
                }
            )
        if url.endswith("/relationships"):
            entity_id = url.rsplit("/", 2)[-2]
            return FakeResponse({"data": {"items": self.links.get(entity_id, [])}})
        if "/v1/entities/" in url and not params:
            entity_id = url.rsplit("/", 1)[-1]
            for e in self.entities:
                if str(e.get("entityId")) == entity_id:
                    return FakeResponse({"data": e})
        query = (params or {}).get("q", "")
        hits = [
            e
            for e in self.entities
            if query in {str(v) for v in (e.get("externalIds") or {}).values()}
        ]
        return FakeResponse({"data": {"items": hits}})

    def post(self, url: str, json: dict[str, Any] | None = None) -> FakeResponse:  # noqa: A002
        """``POST /v1/entities/batch``: every operation is recorded the way the old
        per-call routes were (``creates``, ``edges``, ``deletes``), so the assertions
        read the same, and the whole request is kept in ``batches``."""
        body = json or {}
        assert url.endswith("/v1/entities/batch"), url
        self.batches.append(body)
        results = [self._apply(op) for op in body["operations"]]
        return FakeResponse({"data": {"batchId": body["batchId"], "results": results}})

    def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
        """Hook for a subclass: a result item to return instead of applying *op*."""
        return None

    def _apply(self, op: dict[str, Any]) -> dict[str, Any]:
        override = self.reject(op)
        if override is not None:
            return {"ref": op["ref"], "type": op["type"], **override}
        payload = op["payload"]
        result: dict[str, Any] = {}
        if op["type"] == "create":
            self.creates.append(payload)
            result = {"entityId": f"ent-{len(self.creates)}", "coreVersion": 1}
        elif op["type"] in {"addRelationship", "addAssetRelationship"}:
            if op["type"] == "addAssetRelationship":
                url = f"https://api.test/v1/entities/assets/{payload['assetId']}/relationships"
                edge = {k: v for k, v in payload.items() if k != "assetId"}
            else:
                url = f"https://api.test/v1/entities/{payload['entityId']}/relationships"
                edge = {k: v for k, v in payload.items() if k != "entityId"}
            self.edges.append({"url": url, "body": edge})
            result = {"relationshipId": f"rel-{len(self.edges)}"}
        elif op["type"] == "updateCore":
            self.renames.append(payload)
            result = {
                "entityId": payload["entityId"],
                "coreVersion": payload["expectedVersion"] + 1,
            }
        elif op["type"] == "removeRelationship":
            relationship_id = payload["relationshipId"]
            # Like the service: entityId must be an ENTITY endpoint holding the link.
            # An asset id has no entity partition, so it answers NOT_FOUND.
            holder = self.links.get(payload["entityId"], [])
            if payload["entityId"].startswith("asset-") or not any(
                r.get("relationshipId") == relationship_id for r in holder
            ):
                return {
                    "ref": op["ref"],
                    "type": op["type"],
                    "status": "rejected",
                    "error": {"code": "NOT_FOUND", "message": "relationship not found"},
                }
            self.deletes.append(
                f"https://api.test/v1/entities/{payload['entityId']}/relationships/{relationship_id}"
            )
            for rows in self.links.values():
                rows[:] = [r for r in rows if r.get("relationshipId") != relationship_id]
            result = {"relationshipId": relationship_id}
        return {"ref": op["ref"], "type": op["type"], "status": "applied", "result": result}


_PRESET = json.loads(
    (Path(__file__).resolve().parents[1] / "presets" / "news-interview.json").read_text()
)["configuration"]


def _journal_logger() -> logging.Logger:
    """A logger that really constructs records, so the journal call is covered."""
    log = logging.getLogger("test-materialize")
    log.setLevel(logging.INFO)
    if not log.handlers:
        log.addHandler(logging.NullHandler())
    return log


def _ctx(http: FakeHttp, config: dict[str, Any]) -> NodeContext:
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="materialize-entity-graph",
        instance_id="inst-1",
        version="1.0.0",
        config=config,
        http=http,
        # INFO, so every test actually BUILDS the journal record. At WARNING the
        # logging call returns before Logger.makeRecord runs, and an illegal
        # ``extra`` key is invisible — which is how a reserved LogRecord field
        # shipped in a sibling node with 31 green tests.
        logger=_journal_logger(),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


@pytest.fixture(autouse=True)
def _service_url():
    os.environ["ENTITY_SERVICE_URL"] = "https://api.test"
    yield
    os.environ.pop("ENTITY_SERVICE_URL", None)


def _config(**overrides: Any) -> dict[str, Any]:
    config = dict(_PRESET)
    config["assetId"] = "asset-1"
    config.update(overrides)
    return config


_LOOKUP = {
    "persona": {
        "marianne delcua": {"entity_id": "p-1", "name": "Marianne Delcua"},
        "grant ellis": {"entity_id": "p-2", "name": "Grant Ellis"},
    },
    "mentionedPersona": {
        "nadine castellan": {"entity_id": "p-9", "name": "Nadine Castellan"},
    },
    "topic": {"politics": {"entity_id": "t-1", "name": "Politics"}},
    "organization": {"northwind": {"entity_id": "o-1", "name": "Northwind"}},
    "location": {"pennsylvania": {"entity_id": "l-1", "name": "Pennsylvania"}},
}


def _segment(**overrides: Any) -> dict[str, Any]:
    segment = {
        "start_time": "00:05:33.682",
        "end_time": "00:07:07.543",
        "subject": "Calloway candidacy crisis and polling",
        "kind": "interview",
        "boundary_reason": "discussion with Grant Ellis",
        "participants": [
            {
                "name": "Marianne Delcua",
                "speaker_id": "SPEAKER_07",
                "affiliation": None,
            },
            {
                "name": "Grant Ellis",
                "speaker_id": "SPEAKER_00",
                "role": "Europe executive editor",
                "affiliation": "Northwind",
            },
        ],
        "mentioned_people": [{"name": "Nadine Castellan"}],
        "topics": [{"category": "Politics", "description": "party pressure"}],
        "locations": [{"name": "Pennsylvania", "quote": "swing states"}],
    }
    segment.update(overrides)
    return segment


#: An edge whose SOURCE is not the root. Declared here and not read from the
#: preset on purpose: the shipped preset no longer wires it, because a person's
#: affiliation is shared across items and a Map would race on it. The node keeps
#: the capability — it is correct whenever the source is unique to the item — so
#: it still needs covering.
_AFFILIATION_EDGE = {
    "relationshipType": "affiliated-with",
    "each": "participants",
    "from": {"lookupKey": "persona", "namePath": "name"},
    "to": {"lookupKey": "organization", "namePath": "affiliation"},
    "metadata": {"evidenceModality": "text"},
    "metadataPaths": {"roleTitle": "role"},
}


def _chunk(segment: dict[str, Any]) -> dict[str, Any]:
    """The shape the middleware hands a Map processor for a one-item chunk."""
    return {"items": [segment], "chunk_index": 0, "lookup": _LOOKUP}


def test_one_segment_becomes_an_interview_with_every_declared_edge() -> None:
    """The whole point, on the shape the pipeline actually delivers."""
    http = FakeHttp()
    out = handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup")),
        NodeInput(data=_chunk(_segment())),
    )

    assert out.data["created"] is True
    assert out.data["entity_id"] == "ent-1"
    assert len(http.creates) == 1
    root = http.creates[0]
    assert root["entityTypeId"] == "interview"
    assert root["name"] == "Calloway candidacy crisis and polling"
    assert root["externalIds"] == {"medialake:interview": "asset-1:00:05:33.682"}
    # The interview type carries no timing field, so the span rides as loose
    # metadata; without it the entity cannot be located inside the asset.
    assert root["metadata"]["startTime"] == "00:05:33.682"
    assert root["metadata"]["endTime"] == "00:07:07.543"

    made = [(e["body"]["relationshipType"], e["body"]["targetEntityId"]) for e in http.edges]
    # Every edge the preset declares, and every one of them sourced from the
    # interview or the asset. Nothing here writes from a shared entity.
    assert made == [
        ("contains-interview", "ent-1"),
        ("has-participant", "p-1"),
        ("has-participant", "p-2"),
        ("about-topic", "t-1"),
        ("mentions", "p-9"),
        ("mentions", "l-1"),
    ]
    assert out.data["edges_created"] == 6
    assert out.data["edges_existing"] == 0


def test_a_participants_role_lands_on_the_has_participant_edge() -> None:
    """The shipped preset maps the extracted participant's free-text ``role`` onto the
    ``has-participant`` edge, next to ``speakerId`` and ``nameSource``. A participant the
    extraction gave no role (the first) writes no ``role`` key, not an empty one."""
    http = FakeHttp()
    handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup")),
        NodeInput(data=_chunk(_segment())),
    )
    metadata = {
        e["body"]["targetEntityId"]: e["body"]["metadata"]
        for e in http.edges
        if e["body"]["relationshipType"] == "has-participant"
    }
    assert metadata["p-2"]["role"] == "Europe executive editor"
    assert metadata["p-2"]["speakerId"] == "SPEAKER_00"
    assert "role" not in metadata["p-1"]
    assert metadata["p-1"]["speakerId"] == "SPEAKER_07"


def test_the_asset_edge_is_posted_to_the_asset_endpoint() -> None:
    """An asset is not an entity, so its links go through their own route."""
    http = FakeHttp()
    handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup")),
        NodeInput(data=_chunk(_segment())),
    )
    contains = next(e for e in http.edges if e["body"]["relationshipType"] == "contains-interview")
    assert contains["url"].endswith("/v1/entities/assets/asset-1/relationships")
    others = [e for e in http.edges if e is not contains]
    assert all("/entities/assets/" not in e["url"] for e in others)


def test_a_rerun_creates_nothing_because_the_links_are_read_first() -> None:
    """The reason this node reads before writing.

    The Entity Service mints a fresh rel-{uuid} for every link and enforces no
    uniqueness, so there is no 409 to catch: posting the same edge twice creates
    a SECOND row and bumps both endpoints' counters again. Idempotence is only
    achievable by reading the existing links.
    """
    existing_root = {
        "entityId": "iv-1",
        "entityTypeId": "interview",
        "name": "Calloway candidacy crisis and polling",
        "externalIds": {"medialake:interview": "asset-1:00:05:33.682"},
    }
    already = [
        {
            "relationshipType": "contains-interview",
            "sourceId": "asset-1",
            "targetId": "iv-1",
        },
        {"relationshipType": "has-participant", "sourceId": "iv-1", "targetId": "p-1"},
        {"relationshipType": "has-participant", "sourceId": "iv-1", "targetId": "p-2"},
        {"relationshipType": "about-topic", "sourceId": "iv-1", "targetId": "t-1"},
        {"relationshipType": "mentions", "sourceId": "iv-1", "targetId": "p-9"},
        {"relationshipType": "mentions", "sourceId": "iv-1", "targetId": "l-1"},
    ]
    http = FakeHttp(entities=[existing_root], links={"iv-1": already})
    out = handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup")),
        NodeInput(data=_chunk(_segment())),
    )

    assert out.data["created"] is False
    assert out.data["entity_id"] == "iv-1"
    assert http.creates == []
    assert http.edges == []
    assert out.data["edges_created"] == 0
    assert out.data["edges_existing"] == 6


def test_the_inbound_asset_edge_is_seen_on_the_root_not_the_asset() -> None:
    """One read covers it: the root's relationship list returns BOTH directions,
    so the asset-sourced edge is visible without reading the asset — which on a
    long programme would return every other interview's link too."""
    existing_root = {
        "entityId": "iv-1",
        "entityTypeId": "interview",
        "name": "x",
        "externalIds": {"medialake:interview": "asset-1:00:05:33.682"},
    }
    http = FakeHttp(
        entities=[existing_root],
        links={
            "iv-1": [
                {
                    "relationshipType": "contains-interview",
                    "sourceId": "asset-1",
                    "targetId": "iv-1",
                }
            ]
        },
    )
    out = handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup", edges=[_PRESET["edges"][0]])),
        NodeInput(data=_chunk(_segment())),
    )
    assert out.data["edges_existing"] == 1
    assert http.edges == []
    assert not any("/entities/assets/" in url for url in http.gets)


def test_a_non_interview_segment_writes_nothing_and_is_not_an_error() -> None:
    """A partition covers everything, so a Map runs this node on studio links,
    monologues, clips and silence. Refusing them is normal control flow: only 8
    of 23 segments on one real programme are interviews."""
    http = FakeHttp()
    out = handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup")),
        NodeInput(data=_chunk(_segment(kind="programme_frame"))),
    )
    assert out.data["skipped"] is True
    assert out.data["skipped_reason"] == "onlyWhen"
    assert http.creates == []
    assert http.edges == []
    assert http.gets == []


def test_an_endpoint_missing_from_the_lookup_is_reported_never_invented() -> None:
    """The graph projection merges an edge with MATCH (a) MATCH (b) MERGE, so a
    missing endpoint is a silent no-op there. Here it is the one thing refused."""
    thin = {k: v for k, v in _LOOKUP.items() if k != "topic"}
    http = FakeHttp()
    data = _chunk(_segment())
    data["lookup"] = thin
    out = handler.__wrapped__(_ctx(http, _config(lookupPath="lookup")), NodeInput(data=data))
    assert out.data["edges_created"] == 5
    assert out.data["edges_unresolved"] == [
        {
            "relationship_type": "about-topic",
            "from": "root",
            "to": "Politics",
            "missing": "to",
        }
    ]


def test_a_participant_without_an_affiliation_is_not_a_finding() -> None:
    """A null affiliation is the normal case for a presenter: nothing was
    declared, so nothing is missing. Reporting it filled edges_unresolved with
    one or two non-events per interview on real material, which is how a report
    nobody trusts gets ignored."""
    http = FakeHttp()
    out = handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup", edges=[_AFFILIATION_EDGE])),
        NodeInput(data=_chunk(_segment())),
    )
    made = [e["body"] for e in http.edges]
    assert len(made) == 1
    assert made[0]["targetEntityId"] == "o-1"
    assert out.data["edges_unresolved"] == []


def test_a_declared_name_the_lookup_cannot_resolve_is_a_finding() -> None:
    """The other half of the same distinction: a stated affiliation with no
    entity behind it means the pre-pass and this step disagree, which is worth
    knowing."""
    http = FakeHttp()
    data = _chunk(_segment())
    data["lookup"] = {
        "persona": _LOOKUP["persona"],
        "organization": {},
    }
    out = handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup", edges=[_AFFILIATION_EDGE])),
        NodeInput(data=data),
    )
    assert http.edges == []
    assert out.data["edges_unresolved"] == [
        {
            "relationship_type": "affiliated-with",
            "from": "Grant Ellis",
            "to": "Northwind",
            "missing": "to",
        }
    ]


def test_edge_metadata_pairs_within_one_source_object() -> None:
    """The reason 'each' resolves BOTH endpoints from the same element: a role
    and an affiliation belong to one person, and a cross product would attribute
    one participant's job title to another."""
    http = FakeHttp()
    segment = _segment(
        participants=[
            {
                "name": "Grant Ellis",
                "role": "Europe executive editor",
                "affiliation": "Northwind",
            },
            {"name": "Marianne Delcua", "role": "anchor", "affiliation": "Northwind"},
        ]
    )
    handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup", edges=[_AFFILIATION_EDGE])),
        NodeInput(data=_chunk(segment)),
    )
    by_source = {
        e["url"].rsplit("/", 2)[-2]: e["body"]["metadata"]["roleTitle"] for e in http.edges
    }
    assert by_source == {"p-2": "Europe executive editor", "p-1": "anchor"}


def test_item_metadata_paths_read_the_item_not_the_each_source() -> None:
    """An edge that iterates a list can still carry a fact belonging to the ITEM.

    The regression this pins: declaring the interview's window as `metadataPaths` on an
    edge with `each` resolves it against a PARTICIPANT, which has no `start_time`, so the
    key was silently dropped — a missing path and an absent value are indistinguishable,
    and nothing failed. `itemMetadataPaths` reads the item instead, which is where the
    window actually lives: the edge means "this person speaks in THIS interview".
    """
    http = FakeHttp()
    edge = {
        "relationshipType": "has-participant",
        "each": "participants",
        "from": {"asset": True},
        "to": {"lookupKey": "persona", "namePath": "name"},
        # speaker_id IS on the participant; the window is NOT.
        "metadataPaths": {"speakerId": "speaker_id"},
        "itemMetadataPaths": {"startTime": "start_time", "endTime": "end_time"},
    }
    handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup", edges=[edge])),
        NodeInput(data=_chunk(_segment())),
    )
    posted = [e["body"]["metadata"] for e in http.edges]
    assert posted, "the edge was not posted at all"
    for metadata in posted:
        # From the item — the whole point.
        assert metadata["startTime"] == "00:05:33.682"
        assert metadata["endTime"] == "00:07:07.543"
        # Still from the per-participant source, unchanged.
        assert metadata["speakerId"] in {"SPEAKER_07", "SPEAKER_00"}
    # Every participant got the SAME window, because it is the interview's.
    assert {m["speakerId"] for m in posted} == {"SPEAKER_07", "SPEAKER_00"}


def test_a_per_source_path_wins_over_an_item_path_on_the_same_key() -> None:
    """Collision rule: the more specific value is the one a reader wants.

    Both blocks may name one key — an item-level default with a per-source override is
    the only sane reading, so `metadataPaths` is applied second.
    """
    http = FakeHttp()
    edge = {
        "relationshipType": "affiliated-with",
        "each": "participants",
        "from": {"lookupKey": "persona", "namePath": "name"},
        "to": {"lookupKey": "organization", "namePath": "affiliation"},
        "itemMetadataPaths": {"note": "subject"},
        "metadataPaths": {"note": "role"},
    }
    handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup", edges=[edge])),
        NodeInput(data=_chunk(_segment())),
    )
    notes = [e["body"]["metadata"]["note"] for e in http.edges]
    # Only Grant Ellis has an affiliation, and he has a role, so the per-source wins.
    assert notes == ["Europe executive editor"]


def test_an_item_path_that_does_not_resolve_is_simply_absent() -> None:
    """A path naming nothing adds no key — it does not write null or an empty string.

    Same rule the per-source block already follows; stated for the new block because a
    reader checking `if "startTime" in attributes` must be able to trust it.
    """
    http = FakeHttp()
    edge = {
        "relationshipType": "has-participant",
        "each": "participants",
        "from": {"asset": True},
        "to": {"lookupKey": "persona", "namePath": "name"},
        "itemMetadataPaths": {"startTime": "no_such_field"},
    }
    handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup", edges=[edge])),
        NodeInput(data=_chunk(_segment())),
    )
    for e in http.edges:
        assert "startTime" not in e["body"]["metadata"]


def test_a_self_link_is_dropped_rather_than_posted() -> None:
    """Two lists on one item can name the same thing, and every shipped type
    forbids a circular link, so posting it would only produce a 4xx."""
    http = FakeHttp()
    config = _config(
        lookupPath="lookup",
        edges=[
            {
                "relationshipType": "about-topic",
                "each": "topics",
                "from": {"lookupKey": "topic", "namePath": "category"},
                "to": {"lookupKey": "topic", "namePath": "category"},
            }
        ],
    )
    out = handler.__wrapped__(_ctx(http, config), NodeInput(data=_chunk(_segment())))
    assert http.edges == []
    assert out.data["edges_created"] == 0


def test_an_unresolvable_external_id_fails_instead_of_creating_a_twin() -> None:
    """Without the key there is nothing to recognise on a redrive, so the node
    would silently create a duplicate interview every run."""
    http = FakeHttp()
    with pytest.raises(ValueError, match="externalIdTemplate resolved to nothing"):
        handler.__wrapped__(
            _ctx(http, _config(lookupPath="lookup")),
            NodeInput(data=_chunk(_segment(start_time=""))),
        )


def test_the_name_falls_back_when_the_template_does_not_resolve() -> None:
    http = FakeHttp()
    handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup")),
        NodeInput(data=_chunk(_segment(subject=""))),
    )
    assert http.creates[0]["name"] == "discussion with Grant Ellis"


def test_a_namepath_resolving_to_zero_is_a_name_not_an_absence() -> None:
    """`0 or ""` is the empty string, so treating 0 as absent refuses the FIRST item of
    any lane whose fallback path is an index.

    Measured on a scene lane whose `nameTemplate` depends on an optional field: 83 scenes
    assembled, 82 entities written, and the one that vanished was index 0.
    """
    http = FakeHttp()
    handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup")),
        NodeInput(data=_chunk(_segment(subject="", boundary_reason=0))),
    )
    assert http.creates[0]["name"] == "0"


def test_a_root_without_any_name_is_refused() -> None:
    """Still refused, and the distinction is the point: `None` and `""` are absences,
    `0` is a value."""
    http = FakeHttp()
    with pytest.raises(ValueError, match="no resolvable name"):
        handler.__wrapped__(
            _ctx(http, _config(lookupPath="lookup")),
            NodeInput(data=_chunk(_segment(subject="", boundary_reason=""))),
        )


def test_a_namepath_resolving_to_none_is_still_an_absence() -> None:
    http = FakeHttp()
    with pytest.raises(ValueError, match="no resolvable name"):
        handler.__wrapped__(
            _ctx(http, _config(lookupPath="lookup")),
            NodeInput(data=_chunk(_segment(subject="", boundary_reason=None))),
        )


def test_a_json_string_lookup_is_parsed() -> None:
    """A {{nodes.*}} reference can deliver the lookup as text."""
    http = FakeHttp()
    data = _chunk(_segment())
    data["lookup"] = json.dumps(_LOOKUP)
    out = handler.__wrapped__(_ctx(http, _config(lookupPath="lookup")), NodeInput(data=data))
    assert out.data["edges_created"] == 6


def test_a_missing_lookup_reports_every_edge_rather_than_failing() -> None:
    """A mis-wired lookup reference must be loud but not destructive: the
    interview is still created, and every edge that needed an endpoint says so."""
    http = FakeHttp()
    out = handler.__wrapped__(
        _ctx(http, _config(lookupPath="nope")),
        NodeInput(data=_chunk(_segment())),
    )
    assert out.data["created"] is True
    assert out.data["edges_created"] == 1  # only the asset edge needs no lookup
    # Every declared name with nothing behind it, one entry per source object.
    assert [(u["relationship_type"], u["missing"]) for u in out.data["edges_unresolved"]] == [
        ("has-participant", "to"),
        ("has-participant", "to"),
        ("about-topic", "to"),
        ("mentions", "to"),
        ("mentions", "to"),
    ]


def test_the_node_names_no_domain_and_serves_another_shape_by_config_alone() -> None:
    """A bulletin of stories, same code, different mapping."""
    http = FakeHttp()
    config = {
        "itemPath": "items.0",
        "assetId": "asset-9",
        "lookupPath": "lookup",
        "root": {
            "entityTypeId": "story",
            "namePath": "headline",
            "externalIdKey": "acme:story",
            "externalIdTemplate": "{assetId}:{slug}",
        },
        "edges": [
            {
                "relationshipType": "has-participant",
                "each": "reporters",
                "to": {"lookupKey": "persona", "namePath": "who"},
            }
        ],
    }
    data = {
        "items": [
            {
                "headline": "Markets close lower",
                "slug": "markets-close-lower",
                "reporters": [{"who": "Grant Ellis"}],
            }
        ],
        "lookup": {"persona": {"grant ellis": {"entity_id": "p-2"}}},
    }
    out = handler.__wrapped__(_ctx(http, config), NodeInput(data=data))
    assert http.creates[0]["entityTypeId"] == "story"
    assert http.creates[0]["externalIds"] == {"acme:story": "asset-9:markets-close-lower"}
    assert out.data["edges_created"] == 1


def test_a_malformed_root_spec_is_rejected() -> None:
    http = FakeHttp()
    with pytest.raises(ValueError, match="'root.entityTypeId' is required"):
        handler.__wrapped__(
            _ctx(http, {"itemPath": "items.0"}),
            NodeInput(data=_chunk(_segment())),
        )


def test_an_unpublished_relationship_type_fails_before_anything_is_written() -> None:
    """Measured: one unimported type broke 7 of 8 interviews, and broke each of
    them AFTER creating the interview and four of its edges — so the retry
    repeated the same partial write. It is a configuration fact, knowable for the
    price of one call, so the check belongs before the first write."""
    http = FakeHttp(published=tuple(r for r in FakeHttp.PUBLISHED if r != "mentions"))
    with pytest.raises(ValueError, match=r"\['mentions'\] are not published"):
        handler.__wrapped__(
            _ctx(http, _config(lookupPath="lookup")),
            NodeInput(data=_chunk(_segment())),
        )
    assert http.creates == [], "nothing may be written before the check passes"
    assert http.edges == []


def test_a_link_the_service_failed_to_apply_is_retried_not_failed() -> None:
    """A DynamoDB internal error or a transaction still in progress is reported per
    operation as INTERNAL_ERROR: the link was not applied and nothing about the input is
    wrong. It must fail the step as transient so it is retried (the same idempotency keys
    replay what did apply); live, it failed 2 of 34 news runs permanently."""

    class Flaky(FakeHttp):
        def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
            if op["type"] in {"addRelationship", "addAssetRelationship"}:
                return {
                    "status": "rejected",
                    "error": {"code": "INTERNAL_ERROR", "message": "the operation failed"},
                }
            return None

    with pytest.raises(EntityBatchRetryable) as caught:
        handler.__wrapped__(
            _ctx(Flaky(), _config(lookupPath="lookup")),
            NodeInput(data=_chunk(_segment())),
        )
    assert isinstance(caught.value, NodeTransientError)


def test_a_link_error_is_raised_not_swallowed() -> None:
    """Everything the up-front check cannot foresee — a cardinality violation, an
    endpoint contract the preset gets wrong — must still fail loudly. Continuing
    past it would report success for a graph that was never wired."""

    class Failing(FakeHttp):
        def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
            if op["type"] in {"addRelationship", "addAssetRelationship"}:
                return {
                    "status": "rejected",
                    "error": {"code": "CONFLICT", "message": "cardinality exceeded"},
                }
            return None

    http = Failing()
    with pytest.raises(EntityBatchFailed, match="rejected"):
        handler.__wrapped__(
            _ctx(http, _config(lookupPath="lookup")),
            NodeInput(data=_chunk(_segment())),
        )


def test_the_item_must_resolve_to_an_object() -> None:
    http = FakeHttp()
    with pytest.raises(ValueError, match="no object at itemPath"):
        handler.__wrapped__(
            _ctx(http, _config(lookupPath="lookup")),
            NodeInput(data={"items": []}),
        )


def test_the_root_exists_before_any_link_is_read_or_written() -> None:
    """Entities first, then relationships.

    An edge is only meaningful once both endpoints exist, so the root create must
    precede every link call — and the link reads are one per DISTINCT source
    entity rather than one per edge, which is what planning the edges before
    writing any of them buys.
    """
    http = FakeHttp()

    order: list[str] = []
    real_get, real_post = http.get, http.post

    narrowed: list[dict[str, Any]] = []

    def traced_get(url: str, params: dict[str, Any] | None = None) -> FakeResponse:
        if url.endswith("/relationship-types"):
            order.append("relationship-types")
        elif url.endswith("/relationships"):
            order.append("read-links")
            narrowed.append(dict(params or {}))
        else:
            order.append("search")
        return real_get(url, params)

    def traced_post(url: str, json: dict[str, Any] | None = None) -> FakeResponse:  # noqa: A002
        types = {op["type"] for op in (json or {}).get("operations", [])}
        order.append("create-entity" if types == {"create"} else "link")
        return real_post(url, json)

    http.get, http.post = traced_get, traced_post  # type: ignore[method-assign]

    handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup")),
        NodeInput(data=_chunk(_segment())),
    )

    assert order[0] == "relationship-types", "linkability is checked before writing"
    assert order[1] == "search", "the root is looked up by external id next"
    assert order[2] == "create-entity"
    assert "create-entity" not in order[3:], "only the root is created here"
    # One narrowed read per edge (its type and its counterpart), never the entity's
    # whole list: a hub entity's whole list is thousands of links and times out.
    assert order.count("read-links") >= 1
    assert all(p.get("relationshipType") and p.get("counterpartId") for p in narrowed)
    assert order.index("link") > order.index("read-links"), "links are written after they are read"
    assert order.count("link") == 1, "every link goes in ONE batch, not one call each"


def test_the_lookup_arrives_as_a_value_not_a_path_in_a_pipeline() -> None:
    """The form a real pipeline actually sends.

    ``lookupPath`` carries ``{{nodes.collect_entities.output.lookup}}``, and the
    middleware substitutes it in the CONFIG before the handler runs — so the field
    holds the lookup MAP. Every earlier test wired a dot-path instead, the one
    form a pipeline never sends, so all 21 were green while every real interview
    failed with ``'dict' object has no attribute 'split'``. Segments the gate
    rejected still passed, because they return before reading the lookup, which is
    why only SOME Map chunks failed.
    """
    http = FakeHttp()
    out = handler.__wrapped__(
        _ctx(http, _config(lookupPath=_LOOKUP)),  # the resolved map, not a path
        NodeInput(data=_chunk(_segment())),
    )
    made = [(e["body"]["relationshipType"], e["body"]["targetEntityId"]) for e in http.edges]
    assert made == [
        ("contains-interview", "ent-1"),
        ("has-participant", "p-1"),
        ("has-participant", "p-2"),
        ("about-topic", "t-1"),
        ("mentions", "p-9"),
        ("mentions", "l-1"),
    ]
    assert out.data["edges_unresolved"] == []


def test_a_lookup_delivered_as_serialised_json_is_parsed() -> None:
    """A ``{{nodes.*}}`` reference can resolve to text rather than a mapping."""
    http = FakeHttp()
    out = handler.__wrapped__(
        _ctx(http, _config(lookupPath=json.dumps(_LOOKUP))),
        NodeInput(data=_chunk(_segment())),
    )
    assert out.data["edges_created"] == 6


def test_a_dot_path_lookup_still_works() -> None:
    """The other form stays supported: a path into this node's own input."""
    http = FakeHttp()
    out = handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup")),
        NodeInput(data=_chunk(_segment())),
    )
    assert out.data["edges_created"] == 6


_ASSET_PERSON_EDGE = {
    "relationshipType": "has-participant",
    "from": {"asset": True},
    "to": {"lookupKey": "persona", "namePath": "name"},
    "each": "participants",
}


def test_a_redrive_does_not_repost_asset_to_person_edges() -> None:
    """A redrive must not repost asset-sourced edges.

    Asset-sourced edges were checked against the ROOT's relationships. That holds
    the asset -> interview edge, but never asset -> person, so every redrive posted
    every asset -> person link again. The person's own list carries the inbound
    asset edge, so that is where to look.
    """
    existing_root = {
        "entityId": "iv-1",
        "entityTypeId": "interview",
        "name": "Calloway candidacy crisis and polling",
        "externalIds": {"medialake:interview": "asset-1:00:05:33.682"},
    }
    links = {
        "iv-1": [
            {"relationshipType": "contains-interview", "sourceId": "asset-1", "targetId": "iv-1"}
        ],
        "p-1": [{"relationshipType": "has-participant", "sourceId": "asset-1", "targetId": "p-1"}],
        "p-2": [{"relationshipType": "has-participant", "sourceId": "asset-1", "targetId": "p-2"}],
    }
    http = FakeHttp(entities=[existing_root], links=links)
    config = _config(
        lookupPath="lookup",
        edges=[
            {
                "relationshipType": "contains-interview",
                "from": {"asset": True},
                "to": {"root": True},
            },
            _ASSET_PERSON_EDGE,
        ],
    )
    out = handler.__wrapped__(_ctx(http, config), NodeInput(data=_chunk(_segment())))

    assert http.edges == []
    assert out.data["edges_existing"] == 3
    assert out.data["edges_created"] == 0


def test_a_first_run_posts_each_asset_to_person_edge_once() -> None:
    http = FakeHttp()
    config = _config(lookupPath="lookup", edges=[_ASSET_PERSON_EDGE, _ASSET_PERSON_EDGE])
    out = handler.__wrapped__(_ctx(http, config), NodeInput(data=_chunk(_segment())))

    targets = sorted(e["body"]["targetEntityId"] for e in http.edges)
    assert targets == ["p-1", "p-2"]
    for edge in http.edges:
        assert edge["url"].endswith("/v1/entities/assets/asset-1/relationships")
    assert out.data["edges_created"] == 2


_WINDOWED_ASSET_PERSON_EDGE = {
    **_ASSET_PERSON_EDGE,
    "itemMetadataPaths": {"startTime": "start_time", "endTime": "end_time"},
}


def test_another_interviews_window_does_not_hide_this_one() -> None:
    """The person already carries an asset edge from a DIFFERENT interview. That is a
    different window, so this interview's edge must still be written; matching on
    endpoints alone kept only whichever window landed first."""
    links = {
        "p-1": [
            {
                "relationshipType": "has-participant",
                "sourceId": "asset-1",
                "targetId": "p-1",
                "metadata": {"startTime": "00:01:14.492", "endTime": "00:02:00.552"},
            }
        ]
    }
    http = FakeHttp(links=links)
    config = _config(lookupPath="lookup", edges=[_WINDOWED_ASSET_PERSON_EDGE])
    handler.__wrapped__(_ctx(http, config), NodeInput(data=_chunk(_segment())))

    posted = {(e["body"]["targetEntityId"], e["body"]["metadata"]["startTime"]) for e in http.edges}
    assert posted == {("p-1", "00:05:33.682"), ("p-2", "00:05:33.682")}


def test_a_redrive_of_the_same_window_is_skipped() -> None:
    same_window = {"startTime": "00:05:33.682", "endTime": "00:07:07.543", "speakerId": "S0"}
    links = {
        pid: [
            {
                "relationshipType": "has-participant",
                "sourceId": "asset-1",
                "targetId": pid,
                "metadata": same_window,
            }
        ]
        for pid in ("p-1", "p-2")
    }
    http = FakeHttp(links=links)
    config = _config(lookupPath="lookup", edges=[_WINDOWED_ASSET_PERSON_EDGE])
    out = handler.__wrapped__(_ctx(http, config), NodeInput(data=_chunk(_segment())))

    assert http.edges == []
    assert out.data["edges_existing"] == 2


# --- a re-run may replace a single-link edge whose anchors moved -----------

_ANCHORED_CONTAINS = {
    "relationshipType": "contains-interview",
    "from": {"asset": True},
    "to": {"root": True},
    "itemMetadataPaths": {"startTime": "start_time", "endTime": "end_time"},
}

_EXISTING_ROOT = {
    "entityId": "iv-1",
    "entityTypeId": "interview",
    "name": "Calloway candidacy crisis and polling",
    "externalIds": {"medialake:interview": "asset-1:00:05:33.682"},
}


def _contains_row(source: str, *, end: str, rel_id: str = "rel-old") -> dict[str, Any]:
    return {
        "relationshipId": rel_id,
        "relationshipType": "contains-interview",
        "sourceId": source,
        "targetId": "iv-1",
        "metadata": {"startTime": "00:05:33.682", "endTime": end},
    }


def test_a_rerun_with_a_moved_window_replaces_the_single_link_instead_of_failing() -> None:
    """The bulk-ingest regression: re-diarization moved the interview's end.

    contains-interview is one_to_many, so the interview may hold ONE inbound link. The
    new end makes the anchored key new, and posting it beside the old one was refused
    with SCHEMA-024 on every re-run. Same two endpoints means same fact, new position.
    """
    http = FakeHttp(
        entities=[_EXISTING_ROOT],
        links={"iv-1": [_contains_row("asset-1", end="00:07:00.000")]},
        cardinality={"contains-interview": "one_to_many"},
    )
    out = handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup", edges=[_ANCHORED_CONTAINS])),
        NodeInput(data=_chunk(_segment())),
    )
    # From the interview (the target), not the asset: an asset id is not an entity
    # partition, so a removal addressed to it is NOT_FOUND and the stale link stays.
    assert http.deletes == ["https://api.test/v1/entities/iv-1/relationships/rel-old"]
    assert len(http.edges) == 1
    assert http.edges[0]["body"]["metadata"]["endTime"] == "00:07:07.543"
    assert out.data["edges_replaced"] == 1
    assert out.data["edges_created"] == 1


def test_an_unchanged_window_is_still_a_no_op() -> None:
    http = FakeHttp(
        entities=[_EXISTING_ROOT],
        links={"iv-1": [_contains_row("asset-1", end="00:07:07.543")]},
        cardinality={"contains-interview": "one_to_many"},
    )
    out = handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup", edges=[_ANCHORED_CONTAINS])),
        NodeInput(data=_chunk(_segment())),
    )
    assert http.deletes == []
    assert http.edges == []
    assert out.data["edges_existing"] == 1
    assert out.data["edges_replaced"] == 0


def test_a_single_link_held_by_another_source_is_a_conflict_not_a_move() -> None:
    """Replacing it would silently re-parent the interview onto a different asset."""
    http = FakeHttp(
        entities=[_EXISTING_ROOT],
        links={"iv-1": [_contains_row("asset-OTHER", end="00:07:00.000")]},
        cardinality={"contains-interview": "one_to_many"},
    )
    with pytest.raises(RuntimeError, match="Refusing to move"):
        handler.__wrapped__(
            _ctx(http, _config(lookupPath="lookup", edges=[_ANCHORED_CONTAINS])),
            NodeInput(data=_chunk(_segment())),
        )
    assert http.deletes == []
    assert http.edges == []


def test_a_many_to_many_edge_with_a_new_window_is_added_not_replaced() -> None:
    """One person in two interviews is two links; anchors keep them apart."""
    edge = {**_ANCHORED_CONTAINS, "relationshipType": "has-participant"}
    row = {**_contains_row("asset-1", end="00:07:00.000"), "relationshipType": "has-participant"}
    http = FakeHttp(entities=[_EXISTING_ROOT], links={"iv-1": [row]})
    out = handler.__wrapped__(
        _ctx(http, _config(lookupPath="lookup", edges=[edge])),
        NodeInput(data=_chunk(_segment())),
    )
    assert http.deletes == []
    assert len(http.edges) == 1
    assert out.data["edges_replaced"] == 0


# ---------------------------------------------------------------------------
# the fourth endpoint form, and closing the hole beside it
# ---------------------------------------------------------------------------

#: A scene whose people an upstream resolver ALREADY identified. No names at all: that is
#: the point of the form — identity came from face recognition, not from a model's
#: spelling of it.
_SCENE = {
    "scene_index": 3,
    "label": "detective_office",
    "start_time": 120.5,
    "end_time": 148.0,
    "person_ids": ["p-1", "p-2"],
    "people": [{"person_id": "p-1", "seconds": 22.0}, {"person_id": "p-2", "seconds": 4.5}],
}


def _scene_config(**overrides: Any) -> dict[str, Any]:
    """A scene-shaped config: a root plus person edges addressed by known id."""
    config: dict[str, Any] = {
        "assetId": "asset-1",
        # Explicit, exactly as the shipped preset is: the manifest default is applied by
        # the platform when a pipeline is saved, not by the handler.
        "itemPath": "items.0",
        "root": {
            "entityTypeId": "scene",
            "namePath": "label",
            "externalIdKey": "medialake:scene",
            "externalIdTemplate": "{assetId}:{scene_index}",
            "metadataPaths": {"startTime": "start_time", "endTime": "end_time"},
        },
        "edges": [
            {"relationshipType": "contains-interview", "from": {"asset": True}},
            {
                "relationshipType": "has-participant",
                "each": "people",
                "to": {"entityIdPath": "person_id"},
                "metadataPaths": {"note": "seconds"},
            },
        ],
    }
    config.update(overrides)
    return config


def test_an_edge_can_target_an_id_the_source_already_holds() -> None:
    """The form that makes a resolved identity usable.

    Without it the only non-root, non-asset target is {lookupKey, namePath}, resolved
    by NAME. For people a face pipeline already bound to a personId that is wrong twice:
    it cannot tell two people with one name apart, and it mints a second entity for every
    spelling variant of a name that is already resolved.
    """
    http = FakeHttp()
    out = handler.__wrapped__(
        _ctx(http, _scene_config()), NodeInput(data={"items": [_SCENE], "chunk_index": 0})
    )
    made = [(e["body"]["relationshipType"], e["body"]["targetEntityId"]) for e in http.edges]
    assert made == [
        ("contains-interview", "ent-1"),
        ("has-participant", "p-1"),
        ("has-participant", "p-2"),
    ]
    assert out.data["edges_created"] == 3
    assert out.data["edges_unresolved"] == []


def test_the_known_id_form_needs_no_lookup_at_all() -> None:
    """There is nothing to find and nothing to create, so a run with no lookup bucket
    wired is not degraded — it is the normal case."""
    http = FakeHttp()
    out = handler.__wrapped__(
        _ctx(http, _scene_config()), NodeInput(data={"items": [_SCENE], "chunk_index": 0})
    )
    # One create: the scene root. The targets existed already.
    assert len(http.creates) == 1
    assert http.creates[0]["entityTypeId"] == "scene"
    assert out.data["edges_unresolved"] == []


def test_edge_metadata_still_pairs_within_the_each_source() -> None:
    http = FakeHttp()
    handler.__wrapped__(
        _ctx(http, _scene_config()), NodeInput(data={"items": [_SCENE], "chunk_index": 0})
    )
    participants = [e for e in http.edges if e["body"]["relationshipType"] == "has-participant"]
    assert [e["body"]["metadata"]["note"] for e in participants] == [22.0, 4.5]


def test_an_id_path_that_resolves_to_nothing_is_not_a_finding() -> None:
    """ "The resolver named nobody here" is a fact about the material, not a defect —
    matching how an absent NAME is already treated. Reporting it would fill the honesty
    channel with non-events, which is how one stops being read."""
    http = FakeHttp()
    scene = {**_SCENE, "people": [{"person_id": None}, {"person_id": "p-2"}]}
    out = handler.__wrapped__(
        _ctx(http, _scene_config()), NodeInput(data={"items": [scene], "chunk_index": 0})
    )
    targets = [e["body"]["targetEntityId"] for e in http.edges]
    assert targets == ["ent-1", "p-2"]
    assert out.data["edges_unresolved"] == []


def test_an_empty_string_id_is_treated_as_absent_not_as_an_entity() -> None:
    http = FakeHttp()
    scene = {**_SCENE, "people": [{"person_id": "   "}]}
    out = handler.__wrapped__(
        _ctx(http, _scene_config()), NodeInput(data={"items": [scene], "chunk_index": 0})
    )
    assert [e["body"]["targetEntityId"] for e in http.edges] == ["ent-1"]
    assert out.data["edges_unresolved"] == []


def test_a_non_string_id_is_coerced_rather_than_dropped() -> None:
    """An id that arrived as a number is still an id. Dropping it would lose a real link
    over a JSON type."""
    http = FakeHttp()
    scene = {**_SCENE, "people": [{"person_id": 4242}]}
    handler.__wrapped__(
        _ctx(http, _scene_config()), NodeInput(data={"items": [scene], "chunk_index": 0})
    )
    assert [e["body"]["targetEntityId"] for e in http.edges] == ["ent-1", "4242"]


def test_an_unrecognised_endpoint_key_is_refused_not_ignored() -> None:
    """`entityId` is not an endpoint form. Against an open schema such a side validated,
    fell through to the no-name branch, and produced no edge, no finding and no error,
    so the graph was simply missing a link."""
    http = FakeHttp()
    config = _scene_config(
        edges=[
            {
                "relationshipType": "has-participant",
                "each": "people",
                "to": {"entityId": "p-1"},
            }
        ]
    )
    with pytest.raises(ValueError, match="none of which is an endpoint form"):
        handler.__wrapped__(
            _ctx(http, config), NodeInput(data={"items": [_SCENE], "chunk_index": 0})
        )


def test_a_misspelled_id_path_is_refused_too() -> None:
    """`entityIdsPath`, `entity_id_path`, `idPath` — every near-miss fails loudly rather
    than writing nothing."""
    for typo in ("entityIdsPath", "entity_id_path", "idPath"):
        config = _scene_config(
            edges=[
                {"relationshipType": "has-participant", "each": "people", "to": {typo: "person_id"}}
            ]
        )
        with pytest.raises(ValueError, match="none of which is an endpoint form"):
            handler.__wrapped__(
                _ctx(FakeHttp(), config),
                NodeInput(data={"items": [_SCENE], "chunk_index": 0}),
            )


def test_an_empty_endpoint_object_declares_nothing_and_is_not_a_finding() -> None:
    """`{}` is NOT the root — only an OMITTED side is. It declares nothing, so there is
    nothing to have misspelled, and it goes down the same path as a name nobody supplied.

    This is the line the new refusal draws, and it is the line the node already drew
    between "no name declared" (a fact about the material) and "a name that will not
    resolve" (a finding): a key that is PRESENT and unrecognised is a statement that
    failed to parse, while an absent one is no statement at all.
    """
    http = FakeHttp()
    config = _scene_config(
        edges=[{"relationshipType": "contains-interview", "from": {"asset": True}, "to": {}}]
    )
    out = handler.__wrapped__(
        _ctx(http, config), NodeInput(data={"items": [_SCENE], "chunk_index": 0})
    )
    assert http.edges == []
    assert out.data["edges_unresolved"] == []


def test_an_omitted_endpoint_still_means_the_root() -> None:
    """The documented default, and the one case where there is nothing else it could
    be — kept separate from `{}` above so the two cannot drift together."""
    http = FakeHttp()
    config = _scene_config(
        edges=[{"relationshipType": "contains-interview", "from": {"asset": True}}]
    )
    handler.__wrapped__(_ctx(http, config), NodeInput(data={"items": [_SCENE], "chunk_index": 0}))
    assert [e["body"]["targetEntityId"] for e in http.edges] == ["ent-1"]


def test_a_known_id_can_be_the_source_as_well_as_the_target() -> None:
    """Symmetry matters: the Map-safety argument for a known id is about there being no
    create step, which holds on either side."""
    http = FakeHttp()
    config = _scene_config(
        edges=[
            {
                "relationshipType": "affiliated-with",
                "each": "people",
                "from": {"entityIdPath": "person_id"},
                "to": {"root": True},
            }
        ]
    )
    handler.__wrapped__(_ctx(http, config), NodeInput(data={"items": [_SCENE], "chunk_index": 0}))
    assert [e["url"].split("/entities/")[1].split("/")[0] for e in http.edges] == ["p-1", "p-2"]


class TestTheClosedEndpointSchema:
    """The config schema is the other half of the same fix: it closes the hole at save
    time, while the handler closes it for a config built any other way."""

    @staticmethod
    def _edges_schema() -> dict[str, Any]:
        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        return next(p for p in manifest["parameters"] if p["name"] == "edges")["value_schema"]

    def _validator(self) -> Any:
        from jsonschema import Draft202012Validator

        return Draft202012Validator(self._edges_schema())

    def test_the_manifest_declares_this_version(self) -> None:
        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        assert manifest["version"] == "1.0.0"

    def test_both_endpoints_are_closed(self) -> None:
        props = self._edges_schema()["items"]["properties"]
        for side in ("from", "to"):
            assert props[side]["additionalProperties"] is False, side
            assert sorted(props[side]["properties"]) == [
                "asset",
                "entityIdPath",
                "lookupKey",
                "namePath",
                "root",
            ], side

    def test_the_edge_entry_itself_is_closed(self) -> None:
        items = self._edges_schema()["items"]
        assert items["additionalProperties"] is False
        # `itemMetadataPaths` was documented in the description and ABSENT from
        # properties; closing the shape without adding it would have rejected the 12
        # shipped edges that use it.
        assert "itemMetadataPaths" in items["properties"]

    def test_the_schema_and_the_handler_agree_on_the_endpoint_forms(self) -> None:
        """Two statements of one closed set drift, and the drift is silent in the
        direction that matters: a form the schema allows and the handler does not."""
        props = self._edges_schema()["items"]["properties"]["to"]["properties"]
        assert set(props) == set(handler_module._SIDE_KEYS)

    def test_a_misspelled_endpoint_key_fails_validation(self) -> None:
        errors = list(
            self._validator().iter_errors(
                [{"relationshipType": "has-participant", "to": {"entityId": "p-1"}}]
            )
        )
        assert errors, "an unrecognised endpoint key must not validate"

    def test_every_shipped_edge_config_still_validates(self) -> None:
        """Closing a schema is only safe if nothing shipped relies on it being open."""
        validator = self._validator()
        root = Path(__file__).resolve().parents[4]
        files = sorted(
            [*(root / "templates" / "resources" / "pipelines").glob("*/*/body.json")]
            + [*(root / "nodes" / "materialize-entity-graph").glob("*/presets/*.json")]
        )
        checked = 0
        for path in files:
            try:
                body = json.loads(path.read_text())
            except ValueError:
                continue
            nodes = body.get("nodes") or ([body] if "configuration" in body else [])
            for node in nodes:
                if node.get("nodeType") not in (None, "materialize-entity-graph"):
                    continue
                edges = (node.get("configuration") or {}).get("edges")
                if not isinstance(edges, list) or not edges:
                    continue
                checked += 1
                assert not list(validator.iter_errors(edges)), path
        # Guards the test: a bad glob would make it vacuous. Every shipped pipeline has
        # one body, so this counts the pipelines (and presets) that configure edges.
        assert checked >= 8, checked


# ---------------------------------------------------------------------------
# writes go through the entity batch client
# ---------------------------------------------------------------------------


def _run_ctx(http: FakeHttp, config: dict[str, Any], *, run: str = "nr-77") -> NodeContext:
    ctx = _ctx(http, config)
    ctx.node_run_id = run
    ctx.step_name = "Materialize"
    return ctx


def _people_config(count: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """An item with `count` people, each linked to the root through a known id."""
    config = _config(
        lookupPath="lookup",
        edges=[
            {
                "relationshipType": "mentions",
                "each": "people",
                "to": {"entityIdPath": "person_id"},
            }
        ],
    )
    data = _chunk(_segment(people=[{"person_id": f"p-{i}"} for i in range(count)]))
    return config, data


def test_the_run_rides_the_batch_and_never_the_operations() -> None:
    http = FakeHttp()
    handler.__wrapped__(
        _run_ctx(http, _config(lookupPath="lookup")), NodeInput(data=_chunk(_segment()))
    )
    assert len(http.batches) == 2, "one batch for the root, one for the edges"
    for batch in http.batches:
        assert batch["run"] == {"runId": "nr-77"}
        assert all("producedBy" not in op["payload"] for op in batch["operations"])
    root_batch, edge_batch = http.batches
    assert [op["type"] for op in root_batch["operations"]] == ["create"]
    assert {op["type"] for op in edge_batch["operations"]} == {
        "addRelationship",
        "addAssetRelationship",
    }


def test_batch_ids_are_deterministic_so_a_redrive_of_the_same_run_replays() -> None:
    ids = []
    for _ in range(2):
        http = FakeHttp()
        handler.__wrapped__(
            _run_ctx(http, _config(lookupPath="lookup")), NodeInput(data=_chunk(_segment()))
        )
        ids.append([b["batchId"] for b in http.batches])
        ids.append([op["idempotencyKey"] for b in http.batches for op in b["operations"]])
    assert ids[0] == ids[2] and ids[1] == ids[3]
    assert len(set(ids[0])) == 2, "root and edges are different batches"
    other = FakeHttp()
    handler.__wrapped__(
        _run_ctx(other, _config(lookupPath="lookup"), run="nr-78"),
        NodeInput(data=_chunk(_segment())),
    )
    assert [b["batchId"] for b in other.batches] != ids[0]


def test_more_than_a_hundred_links_are_chunked_and_all_land_in_order() -> None:
    config, data = _people_config(230)
    http = FakeHttp()
    out = handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    sizes = [len(b["operations"]) for b in http.batches]
    assert sizes == [1, 100, 100, 30]
    assert len({b["batchId"] for b in http.batches}) == 4
    assert [e["body"]["targetEntityId"] for e in http.edges] == [f"p-{i}" for i in range(230)]
    assert out.data["edges_created"] == 230
    assert out.data["service_calls"] >= 4


def test_a_rejected_link_fails_the_node_with_the_outcome_table() -> None:
    class Rejecting(FakeHttp):
        def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
            if op["payload"].get("targetEntityId") == "p-1":
                return {
                    "status": "rejected",
                    "error": {"code": "NOT_FOUND", "message": "no such entity p-1"},
                }
            return None

    config, data = _people_config(3)
    http = Rejecting()
    with pytest.raises(EntityBatchFailed) as caught:
        handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    rows = {row["ref"]: row for row in caught.value.table}
    bad = next(r for r in rows.values() if r["status"] == "rejected")
    assert (bad["operation"], bad["code"]) == ("addRelationship", "NOT_FOUND")
    assert "does not exist" in bad["cause"] and "no such entity p-1" in bad["cause"]
    assert sum(1 for r in rows.values() if r["status"] == "applied") == 2
    assert len(http.batches) == 2, "a rejection is final: it is not resubmitted"
    message = str(caught.value)
    for column in ("ref", "operation", "entity", "status", "code", "cause"):
        assert column in message.splitlines()[1]


def test_operations_the_service_did_not_attempt_are_resubmitted_alone() -> None:
    class Slow(FakeHttp):
        tried: set[str] = set()

        def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
            target = op["payload"].get("targetEntityId")
            if op["type"] == "create" or target == "p-0" or target in self.tried:
                return None
            self.tried.add(target)
            return {"status": "notAttempted"}

    config, data = _people_config(3)
    http = Slow()
    http.tried = set()
    out = handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    retried = http.batches[-1]["operations"]
    assert [op["payload"]["targetEntityId"] for op in retried] == ["p-1", "p-2"]
    assert out.data["edges_created"] == 3
    assert [e["body"]["targetEntityId"] for e in http.edges] == ["p-0", "p-1", "p-2"]


def test_only_unattempted_operations_left_after_the_resubmits_fails_with_the_table() -> None:
    class Stuck(FakeHttp):
        def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
            if op["type"] != "create":
                return {"status": "notAttempted"}
            return None

    config, data = _people_config(2)
    http = Stuck()
    with pytest.raises(EntityBatchIncomplete) as caught:
        handler.__wrapped__(_run_ctx(http, config), NodeInput(data=data))
    assert {row["status"] for row in caught.value.table} == {"notAttempted"}
    assert len(http.batches) == 1 + 3, "the root batch plus three bounded requests"


def test_a_replayed_link_is_reported_as_existing_not_created() -> None:
    class Replaying(FakeHttp):
        def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
            if op["type"] == "create":
                return {"status": "replayed", "result": {"entityId": "ent-9", "coreVersion": 1}}
            return {"status": "replayed", "result": {}}

    config, data = _people_config(2)
    out = handler.__wrapped__(_run_ctx(Replaying(), config), NodeInput(data=data))
    assert out.data["entity_id"] == "ent-9"
    assert out.data["edges_created"] == 0
    assert out.data["edges_existing"] == 2


def test_a_removal_is_ordered_before_its_replacement_and_a_vanished_link_is_fine() -> None:
    class AlreadyGone(FakeHttp):
        def reject(self, op: dict[str, Any]) -> dict[str, Any] | None:
            if op["type"] == "removeRelationship":
                return {"status": "rejected", "error": {"code": "NOT_FOUND", "message": "gone"}}
            return None

    http = AlreadyGone(
        entities=[_EXISTING_ROOT],
        links={"iv-1": [_contains_row("asset-1", end="00:07:00.000")]},
        cardinality={"contains-interview": "one_to_many"},
    )
    out = handler.__wrapped__(
        _run_ctx(http, _config(lookupPath="lookup", edges=[_ANCHORED_CONTAINS])),
        NodeInput(data=_chunk(_segment())),
    )
    edge_batch = http.batches[-1]
    assert [op["type"] for op in edge_batch["operations"]] == [
        "removeRelationship",
        "addAssetRelationship",
    ]
    assert out.data["edges_replaced"] == 1 and out.data["edges_created"] == 1


def test_a_nothing_to_write_item_sends_no_request() -> None:
    http = FakeHttp(
        entities=[_EXISTING_ROOT],
        links={"iv-1": [_contains_row("asset-1", end="00:07:07.543")]},
        cardinality={"contains-interview": "one_to_many"},
    )
    handler.__wrapped__(
        _run_ctx(http, _config(lookupPath="lookup", edges=[_ANCHORED_CONTAINS])),
        NodeInput(data=_chunk(_segment())),
    )
    assert http.batches == []


# ===========================================================================
# supersededBy: a mention of someone who speaks in the same item
# ===========================================================================

import copy  # noqa: E402

#: Castellan speaks in this interview and is also named in it.
_SPEAKING_MENTION_LOOKUP = {
    **_LOOKUP,
    "persona": {
        **_LOOKUP["persona"],
        "nadine castellan": {"entity_id": "p-9", "name": "Nadine Castellan"},
    },
}


def _speaking_mention_segment() -> dict[str, Any]:
    segment = _segment()
    segment["participants"] = [
        *segment["participants"],
        {"name": "Nadine Castellan", "speaker_id": "SPEAKER_04", "affiliation": None},
    ]
    return segment


def _superseding_config(value: Any = ("has-participant",)) -> dict[str, Any]:
    config = copy.deepcopy(_config(lookupPath="lookup"))
    for edge in config["edges"]:
        if edge.get("relationshipType") == "mentions" and edge.get("each") == "mentioned_people":
            edge["supersededBy"] = list(value) if isinstance(value, tuple) else value
    return config


def _speaking_chunk() -> dict[str, Any]:
    return {
        "items": [_speaking_mention_segment()],
        "chunk_index": 0,
        "lookup": _SPEAKING_MENTION_LOOKUP,
    }


def _made(http: FakeHttp) -> list[tuple[str, str]]:
    return [(e["body"]["relationshipType"], e["body"]["targetEntityId"]) for e in http.edges]


class TestSupersededBy:
    def test_a_mention_of_a_participant_of_the_same_item_is_not_written(self) -> None:
        http = FakeHttp()
        out = handler.__wrapped__(
            _ctx(http, _superseding_config()), NodeInput(data=_speaking_chunk())
        ).data
        assert ("has-participant", "p-9") in _made(http)
        assert ("mentions", "p-9") not in _made(http)
        assert out["edges_superseded"] == 1

    def test_a_mention_of_someone_who_does_not_speak_here_is_written(self) -> None:
        http = FakeHttp()
        out = handler.__wrapped__(
            _ctx(http, _superseding_config()), NodeInput(data=_chunk(_segment()))
        ).data
        assert ("mentions", "p-9") in _made(http)
        assert out["edges_superseded"] == 0

    def test_without_the_option_both_edges_are_written(self) -> None:
        http = FakeHttp()
        out = handler.__wrapped__(
            _ctx(http, _config(lookupPath="lookup")), NodeInput(data=_speaking_chunk())
        ).data
        assert ("has-participant", "p-9") in _made(http)
        assert ("mentions", "p-9") in _made(http)
        assert "edges_superseded" not in out

    @pytest.mark.parametrize("value", ["has-participant", [""], [1], {"x": 1}, None])
    def test_a_malformed_value_is_fatal_before_any_call(self, value: Any) -> None:
        http = FakeHttp()
        with pytest.raises(ValueError, match="supersededBy must be a list"):
            handler.__wrapped__(
                _ctx(http, _superseding_config(value)), NodeInput(data=_chunk(_segment()))
            )
        assert http.gets == [] and http.creates == [] and http.edges == []

    def test_the_option_validates_against_the_config_schema(self) -> None:
        from jsonschema import Draft202012Validator

        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        schema = next(p for p in manifest["parameters"] if p["name"] == "edges")["value_schema"]
        edges = _superseding_config()["edges"]
        assert not list(Draft202012Validator(schema).iter_errors(edges))


# ===========================================================================
# root.onlyWhen and per-edge onlyWhen: asset edges without a root
# ===========================================================================

_ENTITY_LOOKUP_URL = "https://api.test/v1/entities"

#: The interview gate, in the form the node-level onlyWhen already takes.
_INTERVIEW_GATE = {"path": "kind", "equals": ["interview"]}

#: An asset-sourced edge that does not touch the root.
_ASSET_MENTION_EDGE = {
    "relationshipType": "mentions",
    "from": {"asset": True},
    "each": "mentioned_people",
    "to": {"lookupKey": "mentionedPersona", "namePath": "name"},
    "itemMetadataPaths": {"startTime": "start_time", "endTime": "end_time"},
}


def _root_gated_config(**root_overrides: Any) -> dict[str, Any]:
    """The preset with the node gate moved onto the root, plus one asset edge."""
    config = copy.deepcopy(_config(lookupPath="lookup"))
    config["root"]["onlyWhen"] = config.pop("onlyWhen")
    config["root"].update(root_overrides)
    config["edges"].append(copy.deepcopy(_ASSET_MENTION_EDGE))
    return config


def _asset_posts(http: FakeHttp) -> list[tuple[str, str]]:
    return [
        (e["body"]["relationshipType"], e["body"]["targetEntityId"])
        for e in http.edges
        if "/entities/assets/" in e["url"]
    ]


def _run(http: FakeHttp, config: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    return handler.__wrapped__(_ctx(http, config), NodeInput(data=data)).data


class TestRootOnlyWhen:
    def test_a_failing_item_gets_no_root_and_still_writes_its_asset_edges(self) -> None:
        http = FakeHttp()
        out = _run(http, _root_gated_config(), _chunk(_segment(kind="monologue")))
        assert _ENTITY_LOOKUP_URL not in http.gets
        assert http.creates == []
        assert _made(http) == [("mentions", "p-9")]
        assert _asset_posts(http) == [("mentions", "p-9")]
        assert http.edges[0]["body"]["metadata"] == {
            "startTime": "00:05:33.682",
            "endTime": "00:07:07.543",
        }
        # contains-interview 1, has-participant 2, about-topic 1, mentions 1 + 1.
        assert out["edges_without_root"] == 6
        assert out["root_skipped"] is True
        assert out["edges_unresolved"] == []
        assert out["edges_created"] == 1
        assert {k: out[k] for k in ("skipped", "entity_id", "created", "name", "external_id")} == {
            "skipped": False,
            "entity_id": "",
            "created": False,
            "name": "",
            "external_id": "",
        }

    def test_a_root_less_item_needs_no_field_the_root_templates_read(self) -> None:
        """No name and no external id are rendered for a root that is not built."""
        segment = _segment(kind="monologue")
        for key in ("subject", "boundary_reason"):
            segment.pop(key)
        http = FakeHttp()
        out = _run(http, _root_gated_config(), _chunk(segment))
        assert out["root_skipped"] is True
        assert _asset_posts(http) == [("mentions", "p-9")]

    def test_a_passing_item_is_materialised_as_before_plus_its_asset_edges(self) -> None:
        http = FakeHttp()
        out = _run(http, _root_gated_config(), _chunk(_segment()))
        assert _ENTITY_LOOKUP_URL in http.gets
        assert len(http.creates) == 1
        assert out["entity_id"] == "ent-1"
        assert out["created"] is True
        assert out["root_skipped"] is False
        assert out["edges_without_root"] == 0
        assert _made(http) == [
            ("contains-interview", "ent-1"),
            ("has-participant", "p-1"),
            ("has-participant", "p-2"),
            ("about-topic", "t-1"),
            ("mentions", "p-9"),
            ("mentions", "l-1"),
            ("mentions", "p-9"),
        ]

    def test_without_the_option_the_output_carries_neither_key(self) -> None:
        out = _run(FakeHttp(), _config(lookupPath="lookup"), _chunk(_segment()))
        assert "edges_without_root" not in out
        assert "root_skipped" not in out

    def test_the_journal_always_carries_edges_without_root(self, caplog) -> None:
        with caplog.at_level(logging.INFO, logger="test-materialize"):
            _run(FakeHttp(), _config(lookupPath="lookup"), _chunk(_segment()))
            _run(FakeHttp(), _root_gated_config(), _chunk(_segment(kind="monologue")))
        counts = [
            r.edges_without_root
            for r in caplog.records
            if r.getMessage() == handler_module.JOURNAL_MATERIALIZED
        ]
        assert counts == [0, 6]

    def test_the_node_level_gate_still_skips_the_whole_item(self) -> None:
        config = _root_gated_config()
        config["onlyWhen"] = {"path": "kind", "equals": ["monologue", "interview"]}
        http = FakeHttp()
        out = _run(http, config, _chunk(_segment(kind="clip")))
        assert out["skipped"] is True
        assert http.gets == [] and http.edges == []

    @pytest.mark.parametrize("value", ["kind", [], {"equals": ["x"]}, {"path": ""}, {"path": 1}])
    def test_a_malformed_value_is_fatal_before_any_call(self, value: Any) -> None:
        http = FakeHttp()
        with pytest.raises(ValueError, match=r"root\.onlyWhen must be an object"):
            _run(http, _root_gated_config(onlyWhen=value), _chunk(_segment()))
        assert http.gets == [] and http.creates == [] and http.edges == []


def _edge_gated_config(rel: str, each: str, gate: Any) -> dict[str, Any]:
    config = copy.deepcopy(_config(lookupPath="lookup"))
    for edge in config["edges"]:
        if edge["relationshipType"] == rel and edge.get("each") == each:
            edge["onlyWhen"] = gate
    return config


class TestEdgeOnlyWhen:
    def test_a_failing_edge_is_not_planned(self) -> None:
        config = _edge_gated_config("mentions", "locations", {"path": "kind", "equals": ["clip"]})
        http = FakeHttp()
        out = _run(http, config, _chunk(_segment()))
        assert ("mentions", "l-1") not in _made(http)
        assert ("mentions", "p-9") in _made(http)
        assert out["edges_created"] == 5
        assert out["edges_unresolved"] == []

    def test_a_passing_edge_is_written(self) -> None:
        config = _edge_gated_config("mentions", "locations", copy.deepcopy(_INTERVIEW_GATE))
        http = FakeHttp()
        _run(http, config, _chunk(_segment()))
        assert ("mentions", "l-1") in _made(http)

    def test_a_gate_without_equals_asks_for_the_field_to_be_present(self) -> None:
        config = _edge_gated_config("mentions", "locations", {"path": "subject"})
        segment = _segment()
        http = FakeHttp()
        _run(http, config, _chunk(segment))
        assert ("mentions", "l-1") in _made(http)
        segment.pop("subject")
        http = FakeHttp()
        _run(http, config, _chunk(segment))
        assert ("mentions", "l-1") not in _made(http)

    def test_an_edge_gated_off_cannot_supersede(self) -> None:
        """The has-participant entry is not planned, so the mention stays."""
        config = _superseding_config()
        for edge in config["edges"]:
            if edge["relationshipType"] == "has-participant":
                edge["onlyWhen"] = {"path": "kind", "equals": ["clip"]}
        http = FakeHttp()
        out = _run(http, config, _speaking_chunk())
        assert ("has-participant", "p-9") not in _made(http)
        assert ("mentions", "p-9") in _made(http)
        assert out["edges_superseded"] == 0

    @pytest.mark.parametrize("value", ["kind", [], {"equals": ["x"]}, {"path": ""}, {"path": 1}])
    def test_a_malformed_value_is_fatal_before_any_call(self, value: Any) -> None:
        http = FakeHttp()
        with pytest.raises(ValueError, match=r"'mentions' edge's onlyWhen must be an object"):
            _run(http, _edge_gated_config("mentions", "locations", value), _chunk(_segment()))
        assert http.gets == [] and http.creates == [] and http.edges == []

    def test_both_options_validate_against_the_config_schema(self) -> None:
        from jsonschema import Draft202012Validator

        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        params = {p["name"]: p.get("value_schema") for p in manifest["parameters"]}
        config = _timed_config()
        assert not list(Draft202012Validator(params["root"]).iter_errors(config["root"]))
        assert not list(Draft202012Validator(params["edges"]).iter_errors(config["edges"]))
        bad = [{"relationshipType": "mentions", "onlyWhen": {"equals": ["x"]}}]
        assert list(Draft202012Validator(params["edges"]).iter_errors(bad))


# --- the web-verified lower-third's config, before and after the change -----------

_PUBLISHED_WITH_ORGS = (*FakeHttp.PUBLISHED, "features-organization")

_TIMED_LOOKUP = {
    "persona": {
        "marianne delcua": {"entity_id": "p-1", "name": "Marianne Delcua"},
        "nadine castellan": {"entity_id": "p-9", "name": "Nadine Castellan"},
    },
    "onScreenSpeaker": {"jane example": {"entity_id": "s-1", "name": "Jane Example"}},
    "topic": {"politics": {"entity_id": "t-1", "name": "Politics"}},
    "organization": {"northwind": {"entity_id": "o-1", "name": "Northwind"}},
    "mentionedPersona": {
        "nadine castellan": {"entity_id": "p-9", "name": "Nadine Castellan"},
        "john example": {"entity_id": "p-5", "name": "John Example"},
    },
    "mentionedOrganization": {"example corp": {"entity_id": "o-2", "name": "Example Corp"}},
    "location": {"pennsylvania": {"entity_id": "l-1", "name": "Pennsylvania"}},
}


def _agentcore_140_config() -> dict[str, Any]:
    """n_materialize_graph of the web-verified lower-third 1.4.0 (a fixture: that body was
    folded into routed 5.0.0 and never released)."""
    node = json.loads(
        (Path(__file__).resolve().parent / "fixtures" / "materialize_input.json").read_text()
    )
    config = copy.deepcopy(node["configuration"])
    config.update(assetId="asset-1", lookupPath="lookup")
    return config


def _asset_mentions(
    each: str, key: str, modality: str, first: str, *, superseded: bool = False
) -> dict[str, Any]:
    edge: dict[str, Any] = {
        "relationshipType": "mentions",
        "from": {"asset": True},
        "each": each,
        "to": {"lookupKey": key, "namePath": "name"},
        "metadata": {"evidenceModality": modality},
        "metadataPaths": {"firstMentionAt": first},
        "itemMetadataPaths": {
            "startTime": "start_time",
            "endTime": "end_time",
            "itemKind": "kind",
            "itemTitle": "subject",
        },
    }
    if superseded:
        edge["supersededBy"] = ["has-participant"]
    return edge


def _timed_config() -> dict[str, Any]:
    """The 1.4.0 config with the timing change applied, as the 1.5.0 body declares it."""
    config = _agentcore_140_config()
    config["root"]["onlyWhen"] = config.pop("onlyWhen")
    for edge in config["edges"]:
        if edge["relationshipType"] == "has-participant" and (edge.get("from") or {}).get("asset"):
            edge["onlyWhen"] = copy.deepcopy(_INTERVIEW_GATE)
    config["edges"] += [
        _asset_mentions(
            "mentioned_people",
            "mentionedPersona",
            "text",
            "name_evidence_start_time",
            superseded=True,
        ),
        _asset_mentions(
            "mentioned_organizations", "mentionedOrganization", "text", "name_evidence_start_time"
        ),
        _asset_mentions("locations", "location", "text", "evidence_start_time"),
        _asset_mentions("on_screen_speakers", "onScreenSpeaker", "image", "time", superseded=True),
    ]
    return config


def _monologue(**overrides: Any) -> dict[str, Any]:
    item = {
        "start_time": "00:25:20.000",
        "end_time": "00:26:10.000",
        "kind": "monologue",
        "subject": "Technology earnings",
        "boundary_reason": "the presenter reads the earnings",
        "participants": [],
        "mentioned_people": [{"name": "John Example", "name_evidence_start_time": "00:25:31.000"}],
        "mentioned_organizations": [
            {"name": "Example Corp", "name_evidence_start_time": "00:25:25.000"}
        ],
        "locations": [
            {"name": "Pennsylvania", "evidence_start_time": "00:25:40.000", "quote": "swing states"}
        ],
        "on_screen_speakers": [
            {"name": "Jane Example", "speaker_id": "SPEAKER_03", "time": "00:25:22.000"}
        ],
    }
    item.update(overrides)
    return item


def _timed_interview() -> dict[str, Any]:
    return {
        "start_time": "00:05:33.682",
        "end_time": "00:07:07.543",
        "kind": "interview",
        "subject": "Calloway candidacy crisis and polling",
        "boundary_reason": "discussion with Nadine Castellan",
        "participants": [
            {"name": "Marianne Delcua", "speaker_id": "SPEAKER_07", "affiliation": None},
            {"name": "Nadine Castellan", "speaker_id": "SPEAKER_04", "affiliation": None},
        ],
        "topics": [{"category": "Politics", "description": "party pressure"}],
        "mentioned_people": [
            {"name": "Nadine Castellan", "name_evidence_start_time": "00:06:01.000"},
            {"name": "John Example", "name_evidence_start_time": "00:06:20.000"},
        ],
        "on_screen_speakers": [
            {"name": "Jane Example", "speaker_id": "SPEAKER_03", "time": "00:05:40.000"}
        ],
    }


def _timed_chunk(item: dict[str, Any]) -> dict[str, Any]:
    return {"items": [item], "chunk_index": 0, "lookup": _TIMED_LOOKUP}


def _timed_http(**kwargs: Any) -> FakeHttp:
    return FakeHttp(published=_PUBLISHED_WITH_ORGS, **kwargs)


def _timed_window(start: str, end: str, kind: str, title: str) -> dict[str, Any]:
    return {"startTime": start, "endTime": end, "itemKind": kind, "itemTitle": title}


class TestTimedAssetMentions:
    def test_a_monologue_writes_one_timed_asset_mention_per_name(self) -> None:
        http = _timed_http()
        out = _run(http, _timed_config(), _timed_chunk(_monologue()))
        assert http.creates == []
        assert all("/entities/assets/asset-1/" in e["url"] for e in http.edges)
        window = _timed_window("00:25:20.000", "00:26:10.000", "monologue", "Technology earnings")
        assert [(e["body"]["targetEntityId"], e["body"]["metadata"]) for e in http.edges] == [
            ("p-5", {"evidenceModality": "text", **window, "firstMentionAt": "00:25:31.000"}),
            ("o-2", {"evidenceModality": "text", **window, "firstMentionAt": "00:25:25.000"}),
            ("l-1", {"evidenceModality": "text", **window, "firstMentionAt": "00:25:40.000"}),
            ("s-1", {"evidenceModality": "image", **window, "firstMentionAt": "00:25:22.000"}),
        ]
        assert {e["body"]["relationshipType"] for e in http.edges} == {"mentions"}
        # contains-interview 1, mentions (people) 1, features-organization 1,
        # mentions (locations) 1; the gated asset has-participant edges count nothing.
        assert out["edges_without_root"] == 4
        assert out["edges_created"] == 4
        assert out["edges_superseded"] == 0

    def test_a_redrive_posts_nothing_and_counts_the_links_as_existing(self) -> None:
        def row(target: str) -> dict[str, Any]:
            return {
                "relationshipId": f"rel-{target}",
                "relationshipType": "mentions",
                "sourceId": "asset-1",
                "targetId": target,
                "metadata": {"startTime": "00:25:20.000", "endTime": "00:26:10.000"},
            }

        links = {t: [row(t)] for t in ("p-5", "o-2", "l-1", "s-1")}
        http = _timed_http(links=links)
        out = _run(http, _timed_config(), _timed_chunk(_monologue()))
        assert http.edges == [] and http.creates == []
        assert out["edges_existing"] == 4
        assert out["edges_created"] == 0

        # Another item's window is another link: the anchors are part of its identity.
        http = _timed_http(links={t: [row(t)] for t in ("p-5", "o-2", "l-1", "s-1")})
        later = _monologue(start_time="00:42:40.000", end_time="00:43:30.000")
        out = _run(http, _timed_config(), _timed_chunk(later))
        assert out["edges_created"] == 4
        assert out["edges_existing"] == 0


class TestAssetSupersededBy:
    def test_a_participant_of_the_same_item_gets_no_asset_mention(self) -> None:
        http = _timed_http()
        out = _run(http, _timed_config(), _timed_chunk(_timed_interview()))
        assert out["entity_id"] == "ent-1"
        assert out["root_skipped"] is False
        assert _asset_posts(http) == [
            ("contains-interview", "ent-1"),
            ("has-participant", "p-1"),
            ("has-participant", "p-9"),
            ("has-participant", "s-1"),
            ("mentions", "p-5"),
        ]
        mention = next(
            e
            for e in http.edges
            if "/entities/assets/" in e["url"] and e["body"]["targetEntityId"] == "p-5"
        )
        assert mention["body"]["metadata"]["itemKind"] == "interview"
        assert mention["body"]["metadata"]["firstMentionAt"] == "00:06:20.000"
        # root -> p-9 mentions, asset -> p-9 mentions, asset -> s-1 mentions.
        assert out["edges_superseded"] == 3

    def test_without_the_option_the_asset_mention_is_written_beside_the_participant(
        self,
    ) -> None:
        config = _timed_config()
        for edge in config["edges"]:
            if (edge.get("from") or {}).get("asset") and edge["relationshipType"] == "mentions":
                edge.pop("supersededBy", None)
        http = _timed_http()
        _run(http, config, _timed_chunk(_timed_interview()))
        assert ("mentions", "p-9") in _asset_posts(http)
        assert ("mentions", "s-1") in _asset_posts(http)


# ---------------------------------------------------------------------------
# A hub entity is read narrowed, to the last page
# ---------------------------------------------------------------------------


class _HighDegreeHttp(FakeHttp):
    """An Entity Service whose ``p-2`` is a hub: 1,718 links, read whole only by timing out.

    The organisation entity that failed both routed runs on a dev account held 1,718
    links; ``GET /entities/{id}/relationships`` without a filter answered 504 every
    time. Here an unfiltered read of the hub is a 504, a filtered one pages its
    matches 1 row per page, so a node that stops at the first page misses the link.
    """

    HUB = "p-2"
    DEGREE = 1718

    def __init__(self, existing: dict[str, Any]) -> None:
        super().__init__()
        self.hub_rows = [
            {
                "relationshipId": f"rel-{i}",
                "relationshipType": "mentions",
                "sourceId": f"asset-{i}",
                "targetId": self.HUB,
                "metadata": {},
            }
            for i in range(self.DEGREE)
        ]
        # Another interview's window first, so this one's link is on the second page.
        other = {
            **existing,
            "relationshipId": "rel-other-window",
            "metadata": {**existing["metadata"], "startTime": "00:59:00.000"},
        }
        self.hub_rows += [other, existing]
        self.hub_reads: list[dict[str, Any]] = []

    def get(self, url: str, params: dict[str, Any] | None = None) -> FakeResponse:
        if not url.endswith(f"/entities/{self.HUB}/relationships"):
            return super().get(url, params)
        self.gets.append(url)
        params = dict(params or {})
        self.hub_reads.append(params)
        if not (params.get("relationshipType") and params.get("counterpartId")):
            return FakeResponse({"message": "Endpoint request timed out"}, 504)
        matches = [
            r
            for r in self.hub_rows
            if r["relationshipType"] == params["relationshipType"]
            and params["counterpartId"] in (r["sourceId"], r["targetId"])
        ]
        at = int(params.get("cursor") or 0)
        more = at + 1 < len(matches)
        return FakeResponse(
            {
                "data": {
                    "items": matches[at : at + 1],
                    "pagination": {"nextCursor": str(at + 1) if more else None, "hasMore": more},
                }
            }
        )


def test_a_high_degree_endpoint_is_read_narrowed_and_to_the_last_page() -> None:
    """A 1,718-link entity never fails the run, and a re-run still converges."""
    existing = {
        "relationshipId": "rel-mine",
        "relationshipType": "has-participant",
        "sourceId": "asset-1",
        "targetId": "p-2",
        "metadata": {"startTime": "00:05:33.682", "endTime": "00:07:07.543"},
    }
    http = _HighDegreeHttp({**existing})
    config = _config(lookupPath="lookup", edges=[_WINDOWED_ASSET_PERSON_EDGE])

    out = handler.__wrapped__(_ctx(http, config), NodeInput(data=_chunk(_segment())))

    assert http.hub_reads, "the hub's links were read"
    assert all(
        r.get("relationshipType") == "has-participant" and r.get("counterpartId") == "asset-1"
        for r in http.hub_reads
    )
    assert len(http.hub_reads) == 2, "both pages of the narrowed read were followed"
    # p-2's link for this window is on the second page: it is found, not posted again.
    assert [e["body"]["targetEntityId"] for e in http.edges] == ["p-1"]
    assert out.data["edges_existing"] == 1


# The manifest's output_schema is the contract gate G15 checks every
# ``{{nodes.<alias>.output.<path>}}`` reference against, so it is held to what the
# handler really returns in each item-mode shape.
_ACTIONS_ONLY = ("mode", "applied", "failed", "results")
#: Reported only when their option is declared.
_OPTION_ONLY = (
    "edges_superseded",
    "edges_without_root",
    "root_skipped",
    "root_match",
    "root_window_overlap",
    "root_renamed",
    "edges_moved",
)
#: Reported by ``mode: reconcile`` only; item and actions outputs do not carry them.
_RECONCILE_ONLY = (
    "roots_current",
    "roots_retired",
    "participants_removed",
    "appearances_removed",
    "appearances_added",
    "on_screen_removed",
    "described",
)


def _manifest() -> dict[str, Any]:
    return load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


def test_an_item_output_matches_the_declared_schema() -> None:
    out = handler.__wrapped__(
        _ctx(FakeHttp(), _config(lookupPath="lookup")),
        NodeInput(data=_chunk(_segment())),
    )
    assert_output_matches_manifest(
        out.data,
        _manifest(),
        absent_ok=("skipped_reason", *_ACTIONS_ONLY, *_RECONCILE_ONLY, *_OPTION_ONLY),
        label="item",
    )


def test_a_skipped_output_matches_the_declared_schema() -> None:
    out = handler.__wrapped__(
        _ctx(FakeHttp(), _config(lookupPath="lookup")),
        NodeInput(data=_chunk(_segment(kind="programme_frame"))),
    )
    # A skipped item reports only what it did not do; the root's identity and the
    # call count belong to a materialised item.
    assert_output_matches_manifest(
        out.data,
        _manifest(),
        absent_ok=(
            "entity_type_id",
            "name",
            "external_id",
            "updated",
            "edges_replaced",
            # Reported by a materialised item that described its targets.
            "targets_described",
            "service_calls",
            *_ACTIONS_ONLY,
            *_RECONCILE_ONLY,
            *_OPTION_ONLY,
        ),
        label="skipped",
    )
