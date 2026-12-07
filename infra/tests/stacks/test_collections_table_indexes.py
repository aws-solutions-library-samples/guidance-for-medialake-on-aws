"""Collections table index shape (DataPlaneStack).

The collections design keeps only the indexes it can justify — listing and
filtering are served by the OpenSearch projection, so every GSI has to earn its
per-write cost. The table therefore carries **one** index, deliberately
overloaded for two disjoint lookups:

* ``TENANT#{t}#ASSET#{assetId}``  → collections containing an asset (written on
  ``ASSET#`` membership rows; used by purge cleanup).
* ``TENANT#{t}#PARENT#{parentId}`` → a collection's direct children (written on
  ``META#CORE`` rows; used by sibling name-uniqueness and cascade delete, the two
  correctness-critical paths that cannot use an eventually-consistent projection).

One index suffices because an item only enters a GSI if it carries both key
attributes, the two row types are disjoint, and the ``#ASSET#`` / ``#PARENT#``
segment namespaces the partitions so the queries cannot collide.

A second GSI appearing here should be a deliberate decision, not a drive-by.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.core_stack import CoreStack, CoreStackProps
from stacks.data_plane_stack import DataPlaneStack, DataPlaneStackProps


@pytest.fixture(scope="module")
def template() -> Template:
    """Synthesize DataPlaneStack, or skip only for the known missing-asset case.

    The OpenSearch provisioner asset used to resolve relative to the process working
    directory, so synthesizing from ``infra/`` raised CannotFindAsset and this fixture
    skipped. That path is now anchored with ``repo_paths.repo_path()``, so the skip
    below should never fire; it is kept only as a guard for a future cwd-relative asset.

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
    ``AWS::DynamoDB::GlobalTable`` — NOT ``AWS::DynamoDB::Table``. Matching only the
    latter found nothing, and because the fixture below was skipping on an unrelated
    asset-path error, all four assertions in this class had been quietly inert rather
    than failing. Both types are accepted so the check survives either construct.
    """
    for resource_type in ("AWS::DynamoDB::GlobalTable", "AWS::DynamoDB::Table"):
        for table in template.find_resources(resource_type).values():
            if "collections" in str(table["Properties"].get("TableName", "")):
                return table
    raise AssertionError("collections table not found in DataPlaneStack")


class TestCollectionsTableIndexes:
    def test_exactly_one_overloaded_index(self, template):
        table = _collections_table(template)
        indexes = {g["IndexName"] for g in table["Properties"]["GlobalSecondaryIndexes"]}
        assert indexes == {"GSI4"}, (
            "the table carries one overloaded index; listing is served by "
            f"OpenSearch. Found: {indexes}"
        )

    def test_index_projects_only_what_its_callers_read(self, template):
        """INCLUDE, not ALL — the entry rides every indexed write."""
        gsi = table_gsi = next(
            g
            for g in _collections_table(template)["Properties"]["GlobalSecondaryIndexes"]
            if g["IndexName"] == "GSI4"
        )
        assert gsi["Projection"]["ProjectionType"] == "INCLUDE"
        projected = set(table_gsi["Projection"]["NonKeyAttributes"])
        # name + status drive sibling name-uniqueness; the rest drive cascade
        # delete and its authorization check.
        assert {"collection_id", "name", "status"} <= projected

    def test_index_never_projects_the_acl(self, template):
        """The sharing maps are the access-control list."""
        gsi = next(
            g
            for g in _collections_table(template)["Properties"]["GlobalSecondaryIndexes"]
            if g["IndexName"] == "GSI4"
        )
        projected = set(gsi["Projection"]["NonKeyAttributes"])
        assert "shared_with_users" not in projected
        assert "shared_with_teams" not in projected

    def test_streams_are_enabled_for_the_index_worker(self, template):
        table = _collections_table(template)
        assert table["Properties"]["StreamSpecification"]["StreamViewType"] == "NEW_AND_OLD_IMAGES"


class TestIndexContractIsConsistent:
    """Environment-independent check on the index names.

    Runs everywhere (no stack synthesis). Deliberately limited to the constants
    this project owns: the repository side of the contract — that it writes both
    the ``#ASSET#`` and ``#PARENT#`` partitions onto the same index without
    colliding — is asserted against a real table in
    ``backend/tests/collections/test_repository.py``
    (``TestParentChildrenIndex`` / ``TestOverloadedIndexDoesNotCollide``).

    That split is intentional. Loading the backend module here would need
    ``backend/src/collections`` on ``sys.path``, and its ``infra/`` package would
    shadow this project's own ``infra`` package for the rest of the session.
    """

    def test_both_access_patterns_share_one_index(self):
        from constants import CollectionsService

        assert CollectionsService.GSI_LOOKUP == "GSI4"
        # Both aliases must resolve to the same physical index — that is the
        # consolidation.
        assert CollectionsService.GSI_ASSET_COLLECTIONS == CollectionsService.GSI_LOOKUP
        assert CollectionsService.GSI_PARENT_CHILDREN == CollectionsService.GSI_LOOKUP

    def test_root_sentinel_is_defined(self):
        from constants import CollectionsService

        assert CollectionsService.ROOT_PARENT_SENTINEL == "ROOT"
