"""The derive-depictions worker, over an in-memory entities table.

The graph is the motivating one: a production scene `uses-location` a real street,
`represents` a narrative scene that is `set-in` a story house, and is `scheduled-on` a
shoot day. The worker must keep exactly one derived `depicts` edge for (street, house),
move it when the shoot day moves, retire it when the link that justified it goes, and
never touch a hand-made depiction.

"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest

_TENANT = "tenant-a"


class FakeRepository:
    """The slice of ``EntityRepository`` the worker uses, with the same semantics."""

    def __init__(self) -> None:
        self.entities: dict[str, dict[str, Any]] = {}
        self.forward: dict[tuple[str, str], dict[str, Any]] = {}
        self.pairs: dict[tuple[str, str], dict[str, Any]] = {}
        self.published: list[Any] = []
        self.reltypes: dict[str, list[dict[str, Any]]] = {
            "SYSTEM": [
                {
                    "relationship_type_id": "depicts",
                    "source_schema_id": "sch-system-relationship-depicts",
                    "display_name": "Depicts",
                    "source_types": ["production-location", "person", "asset", "production-set"],
                    "target_types": ["narrative-location", "character"],
                    "cardinality": "many_to_many",
                    "endpoint_pairs": [
                        {
                            "source": "production-location",
                            "target": "narrative-location",
                            "edge_values": {"depictionType": "depiction"},
                        },
                        {
                            "source": "production-set",
                            "target": "narrative-location",
                            "edge_values": {"depictionType": "depiction"},
                        },
                    ],
                    "status": "active",
                    "origin": "system",
                }
            ]
        }

    # entities
    def get(self, tenant_id, entity_id):
        return self.entities.get(entity_id)

    # relationships
    def list_outgoing_relationships(self, tenant_id, entity_id):
        return [row for (src, _), row in self.forward.items() if src == entity_id]

    def list_incoming_relationships(self, tenant_id, entity_id):
        return [row for row in self.forward.values() if row["target_id"] == entity_id]

    def get_relationship(self, tenant_id, source_id, relationship_id):
        return self.forward.get((source_id, relationship_id))

    def create_relationship(
        self, tenant_id, *, relationship_id, source_id, if_absent, ctx, event_for=None, **kw
    ):
        key = (source_id, relationship_id)
        if if_absent and key in self.forward:
            return None
        # As the real repository: the row's author is the write context's actor, and the
        # event commits with the row.
        row = {
            "relationship_id": relationship_id,
            "source_id": source_id,
            "created_by": ctx.actor_id,
            **kw,
        }
        self.forward[key] = row
        if event_for is not None:
            self.published.append(event_for(row))
        return row

    def delete_relationship(self, tenant_id, source_id, relationship_id, *, ctx, event_for=None):
        row = self.forward.pop((source_id, relationship_id), None)
        if row is not None and event_for is not None:
            self.published.append(event_for(row))
        return row

    def list_relationship_types(self, tenant_id):
        return self.reltypes.get(tenant_id, [])

    # the pair records
    def get_depiction_pair(self, tenant_id, location_id, narrative_location_id):
        return self.pairs.get((location_id, narrative_location_id))

    def put_depiction_pair(self, tenant_id, location_id, narrative_location_id, **kw):
        self.pairs[(location_id, narrative_location_id)] = {
            k: v for k, v in kw.items() if v is not None
        }

    def delete_depiction_pair(self, tenant_id, location_id, narrative_location_id):
        self.pairs.pop((location_id, narrative_location_id), None)

    # test helpers
    def entity(self, entity_id, entity_type_id, **fields):
        self.entities[entity_id] = {
            "entity_id": entity_id,
            "entity_type_id": entity_type_id,
            "status": "active",
            "metadata": fields,
        }

    def link(self, rel_type, source_id, target_id, *, created_by="user-1", **metadata):
        relationship_id = f"rel-{rel_type}-{source_id}-{target_id}"
        self.forward[(source_id, relationship_id)] = {
            "relationship_id": relationship_id,
            "relationship_type": rel_type,
            "source_id": source_id,
            # Every real link row carries both endpoints' types (create_relationship).
            "source_type": self.entities.get(source_id, {}).get("entity_type_id", ""),
            "target_id": target_id,
            "target_type": self.entities.get(target_id, {}).get("entity_type_id", ""),
            "metadata": metadata,
            "created_by": created_by,
        }
        return relationship_id

    def depicts_edges(self):
        return [row for row in self.forward.values() if row["relationship_type"] == "depicts"]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_TABLE_NAME", "test-entities-table")


@pytest.fixture
def repo():
    fake = FakeRepository()
    with patch("workers.derive_depictions.logic._repository", fake):
        yield fake


@pytest.fixture
def events(repo):
    return repo.published


@pytest.fixture
def graph(repo):
    """The motivating graph, with the uses-location link not yet made."""
    repo.entity("loc-street", "production-location")
    repo.entity("nl-house", "narrative-location")
    repo.entity("nscn-12", "narrative-scene", intExt="EXT")
    repo.entity("pscn-12a", "production-scene", sceneHeader="EXT. EXAMPLE HOUSE - DAY")
    repo.entity("day-1", "shoot-day", shootDate="2001-03-01")
    repo.entity("day-2", "shoot-day", shootDate="2001-03-04")
    repo.link("set-in", "nscn-12", "nl-house")
    repo.link("represents", "pscn-12a", "nscn-12")
    repo.link("scheduled-on", "pscn-12a", "day-1")
    repo.link("scheduled-on", "pscn-12a", "day-2")
    return repo


def _created(source, target, rel_type="uses-location"):
    return (
        "RelationshipCreated",
        {
            "tenant_id": _TENANT,
            "relationship_type": rel_type,
            "source_id": source,
            "target_id": target,
        },
    )


def _process(event):
    from workers.derive_depictions.logic import process

    detail_type, detail = event
    return process(_TENANT, detail_type, detail)


class TestTheDerivedEdge:
    def test_using_a_location_derives_one_scoped_dated_depiction(self, graph, events):
        graph.link("uses-location", "pscn-12a", "loc-street")

        outcomes = _process(_created("pscn-12a", "loc-street"))

        assert outcomes == {"written": 1}
        [edge] = graph.depicts_edges()
        assert (edge["source_id"], edge["target_id"]) == ("loc-street", "nl-house")
        assert edge["created_by"] == "system:derive-depictions"
        assert edge["metadata"] == {
            # Stamped from the endpoint pair, exactly as on a hand-made link.
            "depictionType": "depiction",
            "depictionScope": "exterior",
            "startDate": "2001-03-01",
            "endDate": "2001-03-04",
            "description": "EXT. EXAMPLE HOUSE - DAY",
        }
        assert [type(e).__name__ for e in events] == ["RelationshipCreated"]
        assert events[0].relationship_type == "depicts"
        assert (events[0].start_date, events[0].end_date) == ("2001-03-01", "2001-03-04")
        assert graph.pairs[("loc-street", "nl-house")]["relationship_id"] == edge["relationship_id"]

    def test_a_redelivered_event_changes_nothing(self, graph, events):
        graph.link("uses-location", "pscn-12a", "loc-street")
        _process(_created("pscn-12a", "loc-street"))
        events.clear()

        assert _process(_created("pscn-12a", "loc-street")) == {"unchanged": 1}
        assert len(graph.depicts_edges()) == 1
        assert events == []

    def test_moving_a_shoot_day_moves_the_depiction(self, graph, events):
        graph.link("uses-location", "pscn-12a", "loc-street")
        _process(_created("pscn-12a", "loc-street"))
        [before] = graph.depicts_edges()
        events.clear()

        graph.entities["day-2"]["metadata"]["shootDate"] = "2001-04-10"
        outcomes = _process(("EntityMetadataUpdated", {"tenant_id": _TENANT, "entity_id": "day-2"}))

        assert outcomes == {"written": 1}
        [after] = graph.depicts_edges()
        # The period is identity, so the edge is a NEW one and the old one is retired.
        assert after["relationship_id"] != before["relationship_id"]
        assert after["metadata"]["endDate"] == "2001-04-10"
        assert [type(e).__name__ for e in events] == ["RelationshipDeleted", "RelationshipCreated"]

    def test_a_governed_write_names_the_entity_as_resource_id(self, graph, events):
        """`EntityMetadataUpdated` follows its contract (`resource_id`), and a governed
        namespace write keeps the payload under the namespace key — both are read."""
        graph.link("uses-location", "pscn-12a", "loc-street")
        _process(_created("pscn-12a", "loc-street"))

        graph.entities["day-2"]["metadata"] = {"entity.shoot-day": {"shootDate": "2001-05-01"}}
        _process(("EntityMetadataUpdated", {"tenant_id": _TENANT, "resource_id": "day-2"}))

        [after] = graph.depicts_edges()
        assert after["metadata"]["endDate"] == "2001-05-01"

    def test_re_scoping_the_scene_rewrites_the_same_edge(self, graph, events):
        graph.link("uses-location", "pscn-12a", "loc-street")
        _process(_created("pscn-12a", "loc-street"))
        [before] = graph.depicts_edges()

        graph.entities["nscn-12"]["metadata"]["intExt"] = "INT"
        _process(("EntityUpdated", {"tenant_id": _TENANT, "entity_id": "nscn-12"}))

        [after] = graph.depicts_edges()
        # Scope is not identity: same id, re-written with the new scope.
        assert after["relationship_id"] == before["relationship_id"]
        assert after["metadata"]["depictionScope"] == "interior"

    def test_removing_the_link_that_justified_it_retires_it(self, graph, events):
        rel = graph.link("uses-location", "pscn-12a", "loc-street")
        _process(_created("pscn-12a", "loc-street"))
        events.clear()

        graph.forward.pop(("pscn-12a", rel))
        deleted = ("RelationshipDeleted", {**_created("pscn-12a", "loc-street")[1]})
        assert _process(deleted) == {"retired": 1}
        assert graph.depicts_edges() == []
        assert ("loc-street", "nl-house") not in graph.pairs
        assert [type(e).__name__ for e in events] == ["RelationshipDeleted"]

    def test_a_scene_moved_to_another_story_place_retires_the_old_pair(self, graph, events):
        graph.link("uses-location", "pscn-12a", "loc-street")
        _process(_created("pscn-12a", "loc-street"))
        graph.entity("nl-garage", "narrative-location")
        set_in = next(k for k, r in graph.forward.items() if r["relationship_type"] == "set-in")
        graph.forward.pop(set_in)
        graph.link("set-in", "nscn-12", "nl-garage")

        _process(
            (
                "RelationshipDeleted",
                {
                    "tenant_id": _TENANT,
                    "relationship_type": "set-in",
                    "source_id": "nscn-12",
                    "target_id": "nl-house",
                },
            )
        )
        _process(_created("nscn-12", "nl-garage", rel_type="set-in"))

        assert {(e["source_id"], e["target_id"]) for e in graph.depicts_edges()} == {
            ("loc-street", "nl-garage")
        }


@pytest.fixture
def stage(graph):
    """The motivating graph plus a stage set built for the house, and a prop."""
    graph.entity("set-kitchen", "production-set")
    graph.entity("prop-mug", "production-object")
    return graph


def _deleted_use(target_id, target_type):
    """A ``uses-object`` delete as the API emits it: endpoint types copied from the row."""
    return (
        "RelationshipDeleted",
        {
            "tenant_id": _TENANT,
            "relationship_type": "uses-object",
            "source_id": "pscn-12a",
            "target_id": target_id,
            "source_type": "production-scene",
            "target_type": target_type,
        },
    )


class TestProductionSets:
    """A set built to stand in for a story place depicts it like a location."""

    def test_using_a_set_derives_its_depiction(self, stage, events):
        stage.link("uses-object", "pscn-12a", "set-kitchen")

        outcomes = _process(_created("pscn-12a", "set-kitchen", rel_type="uses-object"))

        assert outcomes == {"written": 1}
        [edge] = stage.depicts_edges()
        assert (edge["source_id"], edge["target_id"]) == ("set-kitchen", "nl-house")
        # The set's own type is the depicting end, so the pair stamp is the set's pair.
        assert edge["source_type"] == "production-set"
        assert edge["metadata"] == {
            "depictionType": "depiction",
            "depictionScope": "exterior",
            "startDate": "2001-03-01",
            "endDate": "2001-03-04",
            "description": "EXT. EXAMPLE HOUSE - DAY",
        }
        assert (
            stage.pairs[("set-kitchen", "nl-house")]["relationship_id"] == edge["relationship_id"]
        )

    def test_a_prop_is_not_a_place(self, stage, events):
        stage.link("uses-object", "pscn-12a", "prop-mug")

        assert _process(_created("pscn-12a", "prop-mug", rel_type="uses-object")) == {}
        assert stage.depicts_edges() == []
        assert events == []

    def test_a_scene_shot_on_location_and_on_a_set_derives_both(self, stage, events):
        stage.link("uses-location", "pscn-12a", "loc-street")
        stage.link("uses-object", "pscn-12a", "set-kitchen")
        stage.link("uses-object", "pscn-12a", "prop-mug")

        assert _process(_created("pscn-12a", "set-kitchen", rel_type="uses-object")) == {
            "written": 2
        }
        assert {(e["source_id"], e["source_type"]) for e in stage.depicts_edges()} == {
            ("loc-street", "production-location"),
            ("set-kitchen", "production-set"),
        }

    def test_removing_the_set_retires_only_its_depiction(self, stage, events):
        stage.link("uses-location", "pscn-12a", "loc-street")
        rel = stage.link("uses-object", "pscn-12a", "set-kitchen")
        _process(_created("pscn-12a", "set-kitchen", rel_type="uses-object"))
        events.clear()

        stage.forward.pop(("pscn-12a", rel))
        outcomes = _process(_deleted_use("set-kitchen", "production-set"))

        assert outcomes == {"retired": 1, "unchanged": 1}
        assert [e["source_id"] for e in stage.depicts_edges()] == ["loc-street"]
        assert ("set-kitchen", "nl-house") not in stage.pairs
        assert [type(e).__name__ for e in events] == ["RelationshipDeleted"]

    def test_a_removed_prop_is_dropped_by_the_event_s_own_target_type(self, stage, events):
        # The delete names the target's type, so a prop that is itself gone is not read.
        assert _process(_deleted_use("prop-gone", "production-object")) == {}
        assert events == []

    def test_moving_a_shoot_day_moves_the_set_s_depiction_too(self, stage, events):
        stage.link("uses-object", "pscn-12a", "set-kitchen")
        _process(_created("pscn-12a", "set-kitchen", rel_type="uses-object"))

        stage.entities["day-2"]["metadata"]["shootDate"] = "2001-04-10"
        assert _process(
            ("EntityMetadataUpdated", {"tenant_id": _TENANT, "entity_id": "day-2"})
        ) == {"written": 1}
        [after] = stage.depicts_edges()
        assert (after["source_id"], after["metadata"]["endDate"]) == ("set-kitchen", "2001-04-10")


class TestHandMadeDepictionsAreNeverTouched:
    def test_a_hand_made_edge_with_the_same_identity_shadows_the_derivation(self, graph, events):
        from domain.relationship_identity import relationship_id_for

        # A person linked the same fact by hand, same period.
        same_id = relationship_id_for(
            tenant_id=_TENANT,
            relationship_type="depicts",
            source_id="loc-street",
            target_id="nl-house",
            metadata={"startDate": "2001-03-01", "endDate": "2001-03-04"},
        )
        graph.forward[("loc-street", same_id)] = {
            "relationship_id": same_id,
            "relationship_type": "depicts",
            "source_id": "loc-street",
            "target_id": "nl-house",
            "metadata": {"depictionType": "depiction", "note": "by hand"},
            "created_by": "user-7",
        }
        graph.link("uses-location", "pscn-12a", "loc-street")

        assert _process(_created("pscn-12a", "loc-street")) == {"shadowed": 1}
        [edge] = graph.depicts_edges()
        assert edge["created_by"] == "user-7"
        assert graph.pairs[("loc-street", "nl-house")]["shadowed_by"] == same_id

        # And when the derivation no longer applies, the hand-made edge stays.
        rel = next(k for k, r in graph.forward.items() if r["relationship_type"] == "uses-location")
        graph.forward.pop(rel)
        _process(("RelationshipDeleted", _created("pscn-12a", "loc-street")[1]))
        assert [e["created_by"] for e in graph.depicts_edges()] == ["user-7"]


class TestWhatIsIgnored:
    @pytest.mark.parametrize("rel_type", ["depicts", "basedIn", "captured-for", "partOf"])
    def test_links_of_other_contracts(self, graph, events, rel_type):
        assert _process(_created("a", "b", rel_type=rel_type)) == {}
        assert events == []

    def test_edits_to_other_entity_types(self, graph, events):
        assert _process(("EntityUpdated", {"tenant_id": _TENANT, "entity_id": "loc-street"})) == {}

    def test_a_deleted_production_scene_no_longer_contributes(self, graph, events):
        graph.link("uses-location", "pscn-12a", "loc-street")
        _process(_created("pscn-12a", "loc-street"))
        graph.entities["pscn-12a"]["status"] = "deleted"

        assert _process(("EntityDeleted", {"tenant_id": _TENANT, "entity_id": "pscn-12a"})) == {
            "retired": 1
        }
        assert graph.depicts_edges() == []

    def test_a_general_location_is_not_a_place_a_depiction_is_derived_from(self, graph, events):
        """A production's use of a place is a ``production-location``. A
        general ``location`` a scene reaches (a link made before ``uses-location`` 2.0.0
        narrowed its target) depicts nothing, so nothing is derived from it and a derived
        edge it still held would be retired."""
        graph.entity("loc-city", "location")
        graph.link("uses-location", "pscn-12a", "loc-city")

        assert _process(_created("pscn-12a", "loc-city")) == {"absent": 1}
        assert graph.depicts_edges() == []
        assert events == []


class TestTheHandler:
    def test_a_batch_is_processed_and_a_tenantless_record_fails_alone(
        self, graph, events, lambda_context
    ):
        from workers.derive_depictions.handler import handler

        graph.link("uses-location", "pscn-12a", "loc-street")
        good = {
            "id": "evt-1",
            "source": "media-lake.entities",
            "detail-type": "RelationshipCreated",
            "detail": _created("pscn-12a", "loc-street")[1],
        }
        bad = {**good, "id": "evt-2", "detail": {"relationship_type": "uses-location"}}
        result = handler(
            {
                "Records": [
                    {
                        "messageId": f"m-{i}",
                        "body": json.dumps(env),
                        "receiptHandle": f"h-{i}",
                        "eventSource": "aws:sqs",
                    }
                    for i, env in enumerate([good, bad])
                ]
            },
            lambda_context,
        )

        assert result["batchItemFailures"] == [{"itemIdentifier": "m-1"}]
        assert len(graph.depicts_edges()) == 1
