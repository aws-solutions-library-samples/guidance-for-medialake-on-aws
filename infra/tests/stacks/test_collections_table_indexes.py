"""Collections table shape and OpenSearch identities (DataPlaneStack).

The table carries four indexes, each with one reader (design: Data model):

* ``by-parent`` — the children list, sorted by name. Projection ALL so permission
  checks see the grants.
* ``by-owner`` — rehoming on ``MemberRemoved``, ``UserDeleted`` and team deletion.
* ``by-grantee`` — removing a deleted user's grants.
* ``by-ref`` — item cleanup when an asset or entity is deleted, and the reverse lookup.

A fifth index appearing here should be a deliberate decision, not a drive-by: every
index costs write throughput on a table whose listing is served by OpenSearch.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from constants import CollectionsService
from stacks.core_stack import CoreStack, CoreStackProps
from stacks.data_plane_stack import DataPlaneStack, DataPlaneStackProps

INDEXES = {
    "by-parent": ("parentKey", "nameKey", "ALL"),
    "by-owner": ("ownerKey", "collectionKey", "KEYS_ONLY"),
    "by-grantee": ("granteeKey", "collectionKey", "KEYS_ONLY"),
    "by-ref": ("refLookupKey", "collectionKey", "KEYS_ONLY"),
}


@pytest.fixture(scope="module")
def template() -> Template:
    """Synthesize DataPlaneStack, or skip only for the known missing-asset case.

    The skip is deliberately narrow: only that one condition is tolerated, and every
    other exception propagates so a genuine synthesis regression fails the test instead
    of quietly disappearing into a skip.
    """
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    try:
        core = CoreStack(
            app,
            "Core-dev",
            props=CoreStackProps(environment="dev", resource_prefix="mlake"),
            env=env,
        )
        stack = DataPlaneStack(
            app,
            "DataPlane-dev",
            props=DataPlaneStackProps(environment="dev", resource_prefix="mlake", core=core),
            env=env,
        )
        return Template.from_stack(stack)
    except RuntimeError as exc:
        if "Cannot find asset" not in str(exc):
            raise
        pytest.skip(f"CDK asset unavailable in this working directory: {exc}")


def _collections_table(template: Template) -> dict:
    """The collections table as CloudFormation, whichever DynamoDB L1 carries it.

    ``constructs/data/tables.py`` builds on ``dynamodb.TableV2``, which synthesizes
    ``AWS::DynamoDB::GlobalTable`` — NOT ``AWS::DynamoDB::Table``. Both types are
    accepted so the check survives either construct.
    """
    for resource_type in ("AWS::DynamoDB::GlobalTable", "AWS::DynamoDB::Table"):
        for table in template.find_resources(resource_type).values():
            if "collections" in str(table["Properties"].get("TableName", "")):
                return table
    raise AssertionError("collections table not found in DataPlaneStack")


def _indexes(template: Template) -> dict[str, dict]:
    return {
        g["IndexName"]: g
        for g in _collections_table(template)["Properties"]["GlobalSecondaryIndexes"]
    }


class TestCollectionsTableIndexes:
    def test_exactly_the_four_designed_indexes(self, template):
        assert set(_indexes(template)) == set(INDEXES)

    @pytest.mark.parametrize("name", sorted(INDEXES))
    def test_index_keys_and_projection(self, template, name):
        partition, sort, projection = INDEXES[name]
        gsi = _indexes(template)[name]
        assert gsi["KeySchema"] == [
            {"AttributeName": partition, "KeyType": "HASH"},
            {"AttributeName": sort, "KeyType": "RANGE"},
        ]
        assert gsi["Projection"]["ProjectionType"] == projection

    def test_constants_agree_with_the_table(self):
        assert {n: (k[0], k[1]) for n, k in CollectionsService.GSI_KEYS.items()} == {
            n: (v[0], v[1]) for n, v in INDEXES.items()
        }

    def test_the_table_does_not_reuse_the_former_tables_name(self, template):
        """The former table, ``…-collections``, had one index, ``GSI4``.

        DynamoDB allows one index creation or deletion per update, so that table cannot
        become this one in place. Under a new name CloudFormation replaces it instead.
        """
        name = _collections_table(template)["Properties"]["TableName"]
        assert name == "mlake-dev-collections-v2"
        assert CollectionsService.COLLECTIONS_TABLE != "collections"

    def test_base_table_keys_are_unchanged(self, template):
        keys = _collections_table(template)["Properties"]["KeySchema"]
        assert keys == [
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ]

    def test_streams_carry_new_and_old_images(self, template):
        table = _collections_table(template)
        assert table["Properties"]["StreamSpecification"]["StreamViewType"] == "NEW_AND_OLD_IMAGES"

    def test_the_table_is_encrypted_with_the_platform_key(self, template):
        sse = _collections_table(template)["Properties"]["SSESpecification"]
        assert sse["SSEEnabled"] is True
        assert sse["SSEType"] == "KMS"


class TestOpenSearchIdentities:
    """One FGAC category, and so one role, per Collections function that uses OpenSearch."""

    @pytest.fixture(scope="class")
    def categories(self) -> dict:
        from stacks.data_plane_stack import collections_fgac_categories

        return {c.name: c for c in collections_fgac_categories()}

    def test_one_category_per_search_function(self, categories):
        assert set(categories) == set(CollectionsService.FGAC_CATEGORIES)

    def test_the_shared_collections_category_is_gone(self, categories):
        assert "collections" not in categories

    def test_every_category_is_mapped_to_the_service_stack(self):
        from constants import ServiceIdentity

        for name in CollectionsService.FGAC_CATEGORIES:
            assert ServiceIdentity.BY_OPENSEARCH_CATEGORY[name] == "CollectionsServiceStack"
        assert "collections" not in ServiceIdentity.BY_OPENSEARCH_CATEGORY

    def test_no_category_reaches_another_domains_index(self, categories):
        allowed = {
            "collections-v2-*",
            "collection-items-*",
        }
        for name, category in categories.items():
            patterns = set(category.index_patterns) | set(category.read_only_index_patterns)
            assert patterns <= allowed, (name, patterns)
            assert not category.content_index_patterns, name

    def test_only_the_indexer_owns_the_schema(self, categories):
        for name, category in categories.items():
            if name == CollectionsService.FGAC_CATEGORY_INDEXER:
                assert len(category.index_templates) == 2
                assert len(category.indices) == 2
            else:
                assert category.index_templates == [], name
                assert category.indices == [], name

    @pytest.mark.parametrize(
        ("name", "actions", "read_only"),
        [
            (CollectionsService.FGAC_CATEGORY_API, ["read"], []),
            (CollectionsService.FGAC_CATEGORY_INDEXER, ["write", "read"], []),
            (CollectionsService.FGAC_CATEGORY_SAVED_MATCH, ["read"], []),
            (CollectionsService.FGAC_CATEGORY_PURGE, ["write", "read"], []),
            (CollectionsService.FGAC_CATEGORY_ERASURE, ["write", "read"], []),
            (
                CollectionsService.FGAC_CATEGORY_PATH_REWRITE,
                ["write", "read"],
                ["collections-v2-*"],
            ),
        ],
    )
    def test_actions_are_what_the_function_does(self, categories, name, actions, read_only):
        category = categories[name]
        assert category.allowed_actions == actions
        assert category.read_only_index_patterns == read_only

    def test_nobody_but_the_schema_owner_can_create_indexes_or_manage(self, categories):
        for name, category in categories.items():
            assert "create_index" not in category.allowed_actions, name
            assert "manage" not in category.allowed_actions, name

    def test_the_path_rewrite_worker_cannot_write_the_collections_index(self, categories):
        category = categories[CollectionsService.FGAC_CATEGORY_PATH_REWRITE]
        assert category.index_patterns == ["collection-items-*"]

    def test_the_saved_match_consumer_cannot_see_collections(self, categories):
        category = categories[CollectionsService.FGAC_CATEGORY_SAVED_MATCH]
        assert category.index_patterns == ["collection-items-*"]
        assert category.read_only_index_patterns == []
