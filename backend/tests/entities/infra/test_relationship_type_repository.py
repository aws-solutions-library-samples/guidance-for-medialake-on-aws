"""Unit tests for EntityRepository relationship-type projection methods.

Verifies the DynamoDB key layout for the relationship-type catalog rows (PK
rooted at the tenant, SK prefixed ``RELTYPE#{schema_id}``), the contract fields
stored, delete keying, single-item get, and the paginated list Query.
``_table()`` is mocked so these run without AWS.

"""

from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


@pytest.fixture
def mock_table():
    table = MagicMock()
    with patch("infra.repositories._control", return_value=table):
        yield table


_TENANT = "tenant-abc"


class TestUpsertRelationshipType:
    def test_writes_tenant_rooted_row_with_reltype_sk_and_contract(self, mock_table):
        from infra.repositories import EntityRepository

        EntityRepository().upsert_relationship_type(
            _TENANT,
            "sch-memberof",
            name="memberOf",
            display_name="Member Of",
            reverse_label="hasMember",
            source_types=["person"],
            target_types=["organization"],
            cardinality="many_to_one",
            allow_circular=False,
        )

        item = mock_table.put_item.call_args.kwargs["Item"]
        assert item["PK"] == f"TENANT#{_TENANT}"
        assert item["SK"] == "RELTYPE#sch-memberof"
        assert item["relationship_type_id"] == "memberOf"
        assert item["display_name"] == "Member Of"
        assert item["reverse_label"] == "hasMember"
        assert item["source_types"] == ["person"]
        assert item["target_types"] == ["organization"]
        assert item["cardinality"] == "many_to_one"
        assert item["allow_circular"] is False
        assert item["hierarchy"] is False
        assert item["origin"] == "tenant"
        assert item["source_schema_id"] == "sch-memberof"
        assert item["status"] == "active"

    def test_persists_endpoint_constraints(self, mock_table):
        from infra.repositories import EntityRepository

        constraints = {
            "source": {"entity_type_id": "person", "fields": {"identityKind": ["human_person"]}},
            "target": {
                "entity_type_id": "person",
                "fields": {"identityKind": ["fictional_character"]},
            },
        }
        EntityRepository().upsert_relationship_type(
            _TENANT,
            "sch-system-relationship-portrays",
            name="portrays",
            display_name="Portrays",
            reverse_label="portrayedBy",
            source_types=["person"],
            target_types=["person"],
            endpoint_constraints=constraints,
        )

        assert mock_table.put_item.call_args.kwargs["Item"]["endpoint_constraints"] == constraints

    def test_endpoint_constraints_default_to_an_empty_block_not_a_missing_key(self, mock_table):
        from infra.repositories import EntityRepository

        EntityRepository().upsert_relationship_type(
            _TENANT, "sch-y", name="linksTo", display_name="Links To"
        )

        assert mock_table.put_item.call_args.kwargs["Item"]["endpoint_constraints"] == {}

    def test_hierarchy_classification_persisted(self, mock_table):
        """The RELTYPE# row carries the hierarchy contract flag."""
        from infra.repositories import EntityRepository

        EntityRepository().upsert_relationship_type(
            "SYSTEM",
            "sch-system-rel-partof",
            name="partOf",
            display_name="Part Of",
            reverse_label="hasPart",
            source_types=["location"],
            target_types=["location"],
            cardinality="many_to_one",
            hierarchy=True,
            origin="system",
        )

        item = mock_table.put_item.call_args.kwargs["Item"]
        assert item["hierarchy"] is True

    def test_defaults_unconstrained_contract(self, mock_table):
        from infra.repositories import EntityRepository

        EntityRepository().upsert_relationship_type(
            _TENANT, "sch-x", name="linksTo", display_name="Links To"
        )

        item = mock_table.put_item.call_args.kwargs["Item"]
        assert item["source_types"] == []
        assert item["target_types"] == []
        assert item["cardinality"] == "many_to_many"
        assert item["reverse_label"] == ""
        assert item["hierarchy"] is False

    def test_origin_overridable_for_system(self, mock_table):
        from infra.repositories import EntityRepository

        EntityRepository().upsert_relationship_type(
            "SYSTEM",
            "sch-relatedto",
            name="relatedTo",
            display_name="Related To",
            origin="system",
        )

        item = mock_table.put_item.call_args.kwargs["Item"]
        assert item["PK"] == "TENANT#SYSTEM"
        assert item["origin"] == "system"

    def test_reltype_sk_does_not_collide_with_entity_or_entitytype(self, mock_table):
        """RELTYPE# must not match the ENTITY# browse or ENTITYTYPE# begins_with filters."""
        from infra.repositories import EntityRepository

        EntityRepository().upsert_relationship_type(
            _TENANT, "sch-x", name="linksTo", display_name="Links To"
        )

        sk = mock_table.put_item.call_args.kwargs["Item"]["SK"]
        assert sk.startswith("RELTYPE#")
        assert not sk.startswith("ENTITY#")
        assert not sk.startswith("ENTITYTYPE#")


class TestRemoveRelationshipType:
    def test_deletes_by_schema_id_key(self, mock_table):
        from infra.repositories import EntityRepository

        EntityRepository().remove_relationship_type(_TENANT, "sch-memberof")

        key = mock_table.delete_item.call_args.kwargs["Key"]
        assert key == {"PK": f"TENANT#{_TENANT}", "SK": "RELTYPE#sch-memberof"}


class TestGetRelationshipType:
    def test_returns_item_by_schema_id(self, mock_table):
        from infra.repositories import EntityRepository

        mock_table.get_item.return_value = {"Item": {"relationship_type_id": "memberOf"}}

        result = EntityRepository().get_relationship_type(_TENANT, "sch-memberof")

        assert result == {"relationship_type_id": "memberOf"}
        key = mock_table.get_item.call_args.kwargs["Key"]
        assert key == {"PK": f"TENANT#{_TENANT}", "SK": "RELTYPE#sch-memberof"}

    def test_returns_none_when_absent(self, mock_table):
        from infra.repositories import EntityRepository

        mock_table.get_item.return_value = {}

        assert EntityRepository().get_relationship_type(_TENANT, "sch-missing") is None


class TestListRelationshipTypes:
    def test_returns_items_from_single_page(self, mock_table):
        from infra.repositories import EntityRepository

        rows = [{"relationship_type_id": "memberOf"}, {"relationship_type_id": "appearsIn"}]
        mock_table.query.return_value = {"Items": rows}

        result = EntityRepository().list_relationship_types(_TENANT)

        assert result == rows
        mock_table.query.assert_called_once()

    def test_follows_pagination_cursor(self, mock_table):
        from infra.repositories import EntityRepository

        mock_table.query.side_effect = [
            {"Items": [{"relationship_type_id": "a"}], "LastEvaluatedKey": {"PK": "x", "SK": "y"}},
            {"Items": [{"relationship_type_id": "b"}]},
        ]

        result = EntityRepository().list_relationship_types(_TENANT)

        assert [r["relationship_type_id"] for r in result] == ["a", "b"]
        assert mock_table.query.call_count == 2
        assert mock_table.query.call_args_list[1].kwargs["ExclusiveStartKey"] == {
            "PK": "x",
            "SK": "y",
        }


class TestTheHierarchyFlagReachesThePureLayer:
    """The wizard's archetype ladder opens on "is this a parent/child type?".

    ``RELTYPE#`` has carried ``hierarchy`` since it was added, and ``semantic_resolution``
    dropped it when building ``RelationshipContract`` — so the pure layer could not see a
    fact the store held. Both construction paths are pinned here because only one of them
    is exercised by a happy-path read: the second builds the contract for a row the
    system-wins merge DROPPED (a tenant type deprecated while a live system type shares
    its slug), and a missing flag there would silently un-hierarchy a deprecated contract.
    """

    def test_the_merged_path_carries_it(self, monkeypatch):
        from infra import semantic_resolution

        # ROWS, not domain objects: `_relationship_contracts` maps them through
        # `relationship_type_from_row`, which is where `hierarchy` enters the domain.
        live = {
            "relationship_type_id": "partOf",
            "display_name": "Part of",
            "source_types": ["location"],
            "target_types": ["location"],
            "status": "published",
            "origin": "system",
            "hierarchy": True,
        }
        monkeypatch.setattr(
            semantic_resolution.EntityRepository,
            "list_relationship_types",
            lambda self, tenant_id: [live] if tenant_id == "SYSTEM" else [],
        )
        contracts, _schema_ids, _majors = semantic_resolution._relationship_contracts("tenant-a")
        assert contracts["partOf"].hierarchy is True

    def test_the_deprecated_tenant_path_carries_it_too(self, monkeypatch):
        from infra import semantic_resolution

        deprecated = {
            "relationship_type_id": "ownsPartOf",
            "display_name": "Owns part of",
            "source_types": ["widget"],
            "target_types": ["widget"],
            "status": "deprecated",
            "origin": "tenant",
            "hierarchy": True,
        }
        monkeypatch.setattr(
            semantic_resolution.EntityRepository,
            "list_relationship_types",
            lambda self, tenant_id: [] if tenant_id == "SYSTEM" else [deprecated],
        )
        contracts, _schema_ids, _majors = semantic_resolution._relationship_contracts("tenant-a")
        assert contracts["ownsPartOf"].deprecated is True
        assert contracts["ownsPartOf"].hierarchy is True
