"""Entity links are denormalised onto BOTH media documents by one resolver.

The link is entity-service truth and unreachable from an OpenSearch clause, so the asset and
segment documents carry the ids and types themselves — which is what turns "assets with Jamie
Ellery" into a `terms` filter every retrieval lane already applies. The resolver knows the
graph's SHAPE (outgoing edges, one hop, entity endpoints) and nothing about types, so a
relationship or entity type a tenant defines tomorrow is covered the moment an edge exists.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

_FIELDS = (
    "entity_ids",
    "entity_ids_direct",
    "entity_types",
    "entity_types_direct",
    "entity_names",
    "entity_names_related",
)


@pytest.fixture
def entities_table(monkeypatch):
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="t-entities",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "t-entities")
        monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "t-entities")
        from infra import entity_links

        monkeypatch.setattr(entity_links, "_table", None)
        yield table


def _edge(table, src, src_type, tgt, tgt_type, rid, rel="related"):
    """Both copies of one edge, as the entity service writes them: one in each
    endpoint's partition, with ``direction`` saying which side it is."""
    common = {
        "source_id": src,
        "source_type": src_type,
        "relationship_type": rel,
        "target_id": tgt,
        "target_type": tgt_type,
    }
    src_kind = "ASSET" if src_type == "asset" else "ENTITY"
    tgt_kind = "ASSET" if tgt_type == "asset" else "ENTITY"
    table.put_item(
        Item={
            "PK": f"TENANT#t1#{src_kind}#{src}",
            "SK": f"REL#{rid}",
            "direction": "outgoing",
            **common,
        }
    )
    table.put_item(
        Item={
            "PK": f"TENANT#t1#{tgt_kind}#{tgt}",
            "SK": f"REL#{rid}",
            "direction": "incoming",
            **common,
        }
    )


def _entity(table, eid, type_id):
    table.put_item(Item={"PK": f"TENANT#t1#ENTITY#{eid}", "SK": "CORE", "entity_type_id": type_id})


class TestDirectLinks:
    def test_resolves_each_link_to_its_entity_type(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _entity(entities_table, "e-ellery", "person")
        _entity(entities_table, "e-nyc", "location")
        _edge(entities_table, "a1", "asset", "e-ellery", "person", "r1")
        _edge(entities_table, "a1", "asset", "e-nyc", "location", "r2")

        links = entity_links_for_asset("t1", "a1")
        assert links.direct == (("e-ellery", "person"), ("e-nyc", "location"))
        assert links.related == ()
        assert links.document_fields() == {
            "entity_ids": ["e-ellery", "e-nyc"],
            "entity_ids_direct": ["e-ellery", "e-nyc"],
            "entity_types": ["location", "person"],
            "entity_types_direct": ["location", "person"],
            # No names recorded on these rows.
            "entity_names": [],
            "entity_names_related": [],
        }

    def test_a_link_to_a_deleted_entity_is_kept_by_id(self, entities_table):
        """The edge is still truth; dropping it would make the asset unfindable by it."""
        from infra.entity_links import entity_links_for_asset

        _edge(entities_table, "a1", "asset", "e-gone", "person", "r1")
        assert entity_links_for_asset("t1", "a1").direct == (("e-gone", ""),)

    def test_only_entity_targets_count(self, entities_table):
        from infra.entity_links import EMPTY_LINKS, entity_links_for_asset

        _edge(entities_table, "a1", "asset", "a2", "asset", "r1")
        assert entity_links_for_asset("t1", "a1") == EMPTY_LINKS

    def test_another_assets_links_are_not_read(self, entities_table):
        from infra.entity_links import EMPTY_LINKS, entity_links_for_asset

        _entity(entities_table, "e-1", "person")
        _edge(entities_table, "a-other", "asset", "e-1", "person", "r1")
        assert entity_links_for_asset("t1", "a1") == EMPTY_LINKS

    def test_unconfigured_table_means_no_links_not_a_failure(self, monkeypatch):
        """An indexer deployed without the variable must keep indexing."""
        monkeypatch.delenv("ENTITIES_DATA_TABLE_NAME", raising=False)
        from infra import entity_links

        monkeypatch.setattr(entity_links, "_table", None)
        assert entity_links.entity_links_for_asset("t1", "a1") == entity_links.EMPTY_LINKS


class TestOneHopIsTypeAgnostic:
    """Entities one outgoing edge beyond a direct link are RELATED to the asset — along ANY
    relationship type, and no further."""

    def test_a_topic_of_the_assets_interview_is_related_with_provenance(self, entities_table):
        """asset -> interview -> topic: the topic is findable, and says which entity it came by."""
        from infra.entity_links import entity_links_for_asset

        _entity(entities_table, "iv-1", "interview")
        _entity(entities_table, "topic-politics", "topic")
        _edge(entities_table, "a1", "asset", "iv-1", "interview", "r1", rel="contains-interview")
        _edge(
            entities_table, "iv-1", "interview", "topic-politics", "topic", "r2", rel="about-topic"
        )

        links = entity_links_for_asset("t1", "a1")
        assert links.direct == (("iv-1", "interview"),)
        assert links.related == (("topic-politics", "topic", "iv-1"),)
        fields = links.document_fields()
        assert fields["entity_ids"] == ["iv-1", "topic-politics"]
        assert fields["entity_ids_direct"] == ["iv-1"]
        assert fields["entity_types"] == ["interview", "topic"]
        assert fields["entity_types_direct"] == ["interview"]

    def test_a_relationship_type_defined_tomorrow_is_followed(self, entities_table):
        """No slug list: a tenant's new `sponsored-by` edge reaches the asset unchanged."""
        from infra.entity_links import entity_links_for_asset

        _entity(entities_table, "iv-1", "interview")
        _entity(entities_table, "acme", "sponsor")
        _edge(entities_table, "a1", "asset", "iv-1", "interview", "r1")
        _edge(entities_table, "iv-1", "interview", "acme", "sponsor", "r2", rel="sponsored-by")

        fields = entity_links_for_asset("t1", "a1").document_fields()
        assert "acme" in fields["entity_ids"]
        assert "sponsor" in fields["entity_types"]
        assert "acme" not in fields["entity_ids_direct"]

    def test_expansion_is_exactly_one_hop(self, entities_table):
        """topic -> parent topic is a SECOND hop and must not be reached."""
        from infra.entity_links import entity_links_for_asset

        for e, t in (("iv-1", "interview"), ("t-child", "topic"), ("t-parent", "topic")):
            _entity(entities_table, e, t)
        _edge(entities_table, "a1", "asset", "iv-1", "interview", "r1")
        _edge(entities_table, "iv-1", "interview", "t-child", "topic", "r2")
        _edge(entities_table, "t-child", "topic", "t-parent", "topic", "r3")

        ids = entity_links_for_asset("t1", "a1").document_fields()["entity_ids"]
        assert "t-child" in ids
        assert "t-parent" not in ids

    def test_incoming_edges_are_never_followed(self, entities_table):
        """Another programme's interview that mentions this asset's guest is not about this
        asset."""
        from infra.entity_links import entity_links_for_asset

        _entity(entities_table, "ellery", "person")
        _entity(entities_table, "iv-other", "interview")
        _edge(entities_table, "a1", "asset", "ellery", "person", "r1")
        _edge(entities_table, "iv-other", "interview", "ellery", "person", "r2", rel="mentions")

        assert "iv-other" not in entity_links_for_asset("t1", "a1").document_fields()["entity_ids"]

    def test_a_related_entity_that_is_also_direct_stays_direct(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _entity(entities_table, "ellery", "person")
        _entity(entities_table, "iv-1", "interview")
        _edge(entities_table, "a1", "asset", "ellery", "person", "r1")
        _edge(entities_table, "a1", "asset", "iv-1", "interview", "r2")
        _edge(entities_table, "iv-1", "interview", "ellery", "person", "r3")

        links = entity_links_for_asset("t1", "a1")
        assert links.related == ()
        assert links.document_fields()["entity_ids"] == ["ellery", "iv-1"]

    def test_hop_targets_that_are_assets_are_ignored(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _entity(entities_table, "iv-1", "interview")
        _edge(entities_table, "a1", "asset", "iv-1", "interview", "r1")
        _edge(entities_table, "iv-1", "interview", "a2", "asset", "r2", rel="primary-asset")

        assert entity_links_for_asset("t1", "a1").document_fields()["entity_ids"] == ["iv-1"]

    def test_two_reads_of_the_same_graph_are_byte_identical(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        for e, t in (("b", "person"), ("a", "person"), ("iv", "interview"), ("z", "topic")):
            _entity(entities_table, e, t)
        _edge(entities_table, "a1", "asset", "b", "person", "r1")
        _edge(entities_table, "a1", "asset", "a", "person", "r2")
        _edge(entities_table, "a1", "asset", "iv", "interview", "r3")
        _edge(entities_table, "iv", "interview", "z", "topic", "r4")
        _edge(entities_table, "a", "person", "z", "topic", "r5")

        first = entity_links_for_asset("t1", "a1")
        assert first == entity_links_for_asset("t1", "a1")
        assert first.document_fields()["entity_ids"] == ["a", "b", "iv", "z"]
        # Provenance picks the lowest direct entity when several reach the same target.
        assert first.related == (("z", "topic", "a"),)


class TestAssetsLinkedToEntity:
    """The freshness fan-out: which asset documents mention an entity."""

    def test_direct_and_one_hop_back_through_reverse_rows(self, entities_table):
        from infra.entity_links import assets_linked_to_entity

        _edge(entities_table, "a1", "asset", "topic", "topic", "r1")
        _edge(entities_table, "a2", "asset", "iv", "interview", "r2")
        _edge(entities_table, "iv", "interview", "topic", "topic", "r3")
        _edge(entities_table, "a3", "asset", "far", "topic", "r4")
        _edge(entities_table, "far", "topic", "iv2", "interview", "r5")
        _edge(entities_table, "iv2", "interview", "topic", "topic", "r6")

        # a1 links topic directly; a2 carries it as related (via iv); a3 is two hops out.
        assert assets_linked_to_entity("t1", "topic") == ["a1", "a2"]

    def test_depth_one_is_direct_only(self, entities_table):
        from infra.entity_links import assets_linked_to_entity

        _edge(entities_table, "a1", "asset", "topic", "topic", "r1")
        _edge(entities_table, "a2", "asset", "iv", "interview", "r2")
        _edge(entities_table, "iv", "interview", "topic", "topic", "r3")

        assert assets_linked_to_entity("t1", "topic", depth=1) == ["a1"]

    def test_unconfigured_table_means_nothing_to_refresh(self, monkeypatch):
        monkeypatch.delenv("ENTITIES_DATA_TABLE_NAME", raising=False)
        from infra import entity_links

        monkeypatch.setattr(entity_links, "_table", None)
        assert entity_links.assets_linked_to_entity("t1", "e") == []


class TestBothDocumentsCarryTheSameFields:
    def test_the_asset_document(self):
        from infra.entity_links import EntityLinks
        from workers.index_assets.logic import _build_index_document

        links = EntityLinks(
            direct=(("e-ellery", "person"),), related=(("jpm", "organization", "e-ellery"),)
        )
        doc = _build_index_document(
            {"asset_id": "a1", "tenant_id": "t1", "representations": []}, entity_links=links
        )
        assert {k: doc[k] for k in _FIELDS} == links.document_fields()
        assert "linked_entity_ids" not in doc

    def test_the_asset_document_with_no_links_has_empty_lists_not_absent_fields(self):
        """Absent would make `exists` and `terms` behave differently across documents."""
        from workers.index_assets.logic import _build_index_document

        doc = _build_index_document({"asset_id": "a1", "tenant_id": "t1", "representations": []})
        assert {k: doc[k] for k in _FIELDS} == {k: [] for k in _FIELDS}

    def test_the_segment_document(self):
        from infra.entity_links import EntityLinks
        from workers.index_segments.logic import _build_document

        links = EntityLinks(
            direct=(("e-ellery", "person"),), related=(("jpm", "organization", "e-ellery"),)
        )
        doc = _build_document(
            tenant_id="t1",
            asset_id="a1",
            namespace="audio.transcript",
            chunk_start=0,
            rev=1,
            row={"segment_id": "s1", "payload": {}},
            asset_facets={},
            access={},
            indexed_at="now",
            entity_links=links,
        )
        assert {k: doc[k] for k in _FIELDS} == links.document_fields()

    def test_the_segment_document_without_links_has_empty_lists(self):
        from workers.index_segments.logic import _build_document

        doc = _build_document(
            tenant_id="t1",
            asset_id="a1",
            namespace="audio.transcript",
            chunk_start=0,
            rev=1,
            row={"segment_id": "s1", "payload": {}},
            asset_facets={},
            access={},
            indexed_at="now",
        )
        assert {k: doc[k] for k in _FIELDS} == {k: [] for k in _FIELDS}


class TestEntityNames:
    """The linked entities' names ride the media documents."""

    def test_direct_and_related_names_and_aliases(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        entities_table.put_item(
            Item={
                "PK": "TENANT#t1#ENTITY#e-jdv",
                "SK": "CORE",
                "entity_type_id": "person",
                "name": "R.T. Kessler",
                "aliases": ["Robert Thomas Kessler", "R.T. Kessler"],
            }
        )
        entities_table.put_item(
            Item={
                "PK": "TENANT#t1#ENTITY#e-oh",
                "SK": "CORE",
                "entity_type_id": "location",
                "name": "Ohio",
            }
        )
        _edge(entities_table, "a1", "asset", "e-jdv", "person", "r1")
        _edge(entities_table, "e-jdv", "person", "e-oh", "location", "r2")

        fields = entity_links_for_asset("t1", "a1").document_fields()
        assert fields["entity_names"] == ["R.T. Kessler", "Robert Thomas Kessler"]
        assert fields["entity_names_related"] == ["Ohio"]

    def test_a_merged_entity_contributes_both_names(self, entities_table):
        """Linked to the merged duplicate: findable by its name and the survivor's."""
        from infra.entity_links import entity_links_for_asset

        entities_table.put_item(
            Item={
                "PK": "TENANT#t1#ENTITY#e-dup",
                "SK": "CORE",
                "entity_type_id": "person",
                "name": "RT Kessler",
                "merged_into": "e-jdv",
            }
        )
        entities_table.put_item(
            Item={
                "PK": "TENANT#t1#ENTITY#e-jdv",
                "SK": "CORE",
                "entity_type_id": "person",
                "name": "R.T. Kessler",
            }
        )
        _edge(entities_table, "a1", "asset", "e-dup", "person", "r1")
        fields = entity_links_for_asset("t1", "a1").document_fields()
        assert fields["entity_names"] == ["RT Kessler"]
        assert fields["entity_names_related"] == ["R.T. Kessler"]
