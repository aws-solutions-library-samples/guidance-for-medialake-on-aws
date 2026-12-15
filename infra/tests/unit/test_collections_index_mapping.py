"""The two Collections OpenSearch index definitions (design: Data model, OpenSearch).

Pure definitions, no synthesis. The invariants:

* Both mappings are **strict**, so a field they do not declare fails its bulk item
  instead of being silently dropped from queries.
* The index names and template patterns **do not overlap**. One template applying
  its mapping to the other domain's index is the failure the design's "name must not
  match the existing ``collections-*`` template" rule exists to prevent.
* The fields are the ones the design names.
"""

from __future__ import annotations

from fnmatch import fnmatchcase

import pytest

from constants import OpenSearch as OsConst

COLLECTION_FIELDS = {
    "tenantId",
    "collectionId",
    "name",
    "description",
    "owner",
    "parentId",
    "path",
    "pathVersion",
    "typeId",
    "status",
    "tags",
    "createdAt",
    "createdBy",
    "updatedAt",
    "updatedBy",
    "deletedAt",
    "version",
}
ITEM_FIELDS = {
    "tenantId",
    "collectionId",
    "path",
    "refKey",
    "kind",
    "refId",
    "orderKey",
    "inclusions",
    "excluded",
    "itemVersion",
}

#: Every index name or pattern another domain owns that sits next to ours.
NEIGHBOURS = (
    "collections-0001",  # the retired projection
    "collections-template",
    "connectors-0001",
    "search-0001",
    "chat-0001",
    "reviews-0001",
    "models-0001",
    "entities-0001",
    "assets_tenant_read",
)


class TestNamesDoNotOverlap:
    def test_the_two_patterns_are_disjoint(self):
        assert not fnmatchcase(OsConst.INDEX_COLLECTIONS, OsConst.COLLECTION_ITEMS_INDEX_PATTERN)
        assert not fnmatchcase(OsConst.INDEX_COLLECTION_ITEMS, OsConst.COLLECTIONS_INDEX_PATTERN)

    def test_each_index_matches_its_own_pattern_only(self):
        assert fnmatchcase(OsConst.INDEX_COLLECTIONS, OsConst.COLLECTIONS_INDEX_PATTERN)
        assert fnmatchcase(OsConst.INDEX_COLLECTION_ITEMS, OsConst.COLLECTION_ITEMS_INDEX_PATTERN)

    def test_the_collections_index_does_not_match_the_old_collections_pattern(self):
        """A ``collections-*`` template would also apply to the new name."""
        assert not fnmatchcase(OsConst.INDEX_COLLECTIONS, "collections-0*")
        assert OsConst.COLLECTIONS_INDEX_PATTERN != "collections-*"

    def test_no_template_pattern_is_the_retired_wildcard(self):
        for body in (OsConst.COLLECTIONS_TEMPLATE_BODY, OsConst.COLLECTION_ITEMS_TEMPLATE_BODY):
            assert "collections-*" not in body["index_patterns"]

    @pytest.mark.parametrize("neighbour", NEIGHBOURS)
    def test_neighbouring_indexes_match_neither_pattern(self, neighbour):
        assert not fnmatchcase(neighbour, OsConst.COLLECTIONS_INDEX_PATTERN)
        assert not fnmatchcase(neighbour, OsConst.COLLECTION_ITEMS_INDEX_PATTERN)

    def test_template_names_are_distinct(self):
        assert OsConst.COLLECTIONS_INDEX_TEMPLATE != OsConst.COLLECTION_ITEMS_INDEX_TEMPLATE

    def test_the_names_are_the_designed_ones(self):
        assert OsConst.INDEX_COLLECTIONS == "collections-v2-0001"
        assert OsConst.INDEX_COLLECTION_ITEMS == "collection-items-0001"

    def test_the_collections_template_outranks_the_former_one(self):
        """An environment deployed before the redesign still holds ``collections-template``.

        Its pattern, ``collections-*``, matches ``collections-v2-*``, and it has the
        default priority 0. OpenSearch refuses a second matching template of the same
        priority, which failed the provisioner, so this one must sit above it.
        """
        assert fnmatchcase(OsConst.INDEX_COLLECTIONS, "collections-*")
        assert OsConst.COLLECTIONS_TEMPLATE_BODY["priority"] > 0


class TestMappings:
    def test_both_are_strict(self):
        assert OsConst.COLLECTIONS_MAPPING["dynamic"] == "strict"
        assert OsConst.COLLECTION_ITEMS_MAPPING["dynamic"] == "strict"

    def test_collections_fields(self):
        assert set(OsConst.COLLECTIONS_MAPPING["properties"]) == COLLECTION_FIELDS

    def test_item_fields(self):
        assert set(OsConst.COLLECTION_ITEMS_MAPPING["properties"]) == ITEM_FIELDS

    def test_path_is_a_keyword_array_in_both(self):
        """An array of keywords: a subtree is one ``term`` filter."""
        assert OsConst.COLLECTIONS_MAPPING["properties"]["path"] == {"type": "keyword"}
        assert OsConst.COLLECTION_ITEMS_MAPPING["properties"]["path"] == {"type": "keyword"}

    def test_the_items_index_holds_no_access_data(self):
        properties = set(OsConst.COLLECTION_ITEMS_MAPPING["properties"])
        assert not {"readable_by", "grants", "owner", "sharedWith"} & properties

    def test_the_acl_is_never_indexed_on_collections(self):
        properties = set(OsConst.COLLECTIONS_MAPPING["properties"])
        assert (
            not {"readable_by", "grants", "sharedWith", "shared_with_users", "shared_with_teams"}
            & properties
        )

    def test_ids_and_filters_are_keywords(self):
        properties = OsConst.COLLECTIONS_MAPPING["properties"]
        for field in ("tenantId", "collectionId", "parentId", "typeId", "status", "tags"):
            assert properties[field] == {"type": "keyword"}, field
        items = OsConst.COLLECTION_ITEMS_MAPPING["properties"]
        for field in ("tenantId", "collectionId", "refKey", "kind", "refId", "orderKey"):
            assert items[field] == {"type": "keyword"}, field
        assert items["excluded"] == {"type": "boolean"}

    def test_versions_are_numeric_for_external_versioning(self):
        assert OsConst.COLLECTIONS_MAPPING["properties"]["version"]["type"] == "long"
        assert OsConst.COLLECTION_ITEMS_MAPPING["properties"]["itemVersion"]["type"] == "long"

    def test_inclusions_are_stored_not_indexed(self):
        """The keys (``manual``, ``rule:{id}``) are data, so the object is not mapped."""
        assert OsConst.COLLECTION_ITEMS_MAPPING["properties"]["inclusions"] == {
            "type": "object",
            "enabled": False,
        }

    def test_name_is_searchable_and_sortable(self):
        name = OsConst.COLLECTIONS_MAPPING["properties"]["name"]
        assert name["type"] == "text"
        assert name["fields"]["keyword"]["type"] == "keyword"


class TestTemplates:
    def test_template_bodies_carry_their_mapping_and_pattern(self):
        coll = OsConst.COLLECTIONS_TEMPLATE_BODY
        items = OsConst.COLLECTION_ITEMS_TEMPLATE_BODY
        assert coll["index_patterns"] == [OsConst.COLLECTIONS_INDEX_PATTERN]
        assert items["index_patterns"] == [OsConst.COLLECTION_ITEMS_INDEX_PATTERN]
        assert coll["template"]["mappings"] is OsConst.COLLECTIONS_MAPPING
        assert items["template"]["mappings"] is OsConst.COLLECTION_ITEMS_MAPPING
