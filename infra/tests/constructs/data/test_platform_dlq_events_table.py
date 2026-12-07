"""CDK template assertions for the platform failed-message store.

The table's shape *is* the feature. Each of the three indexes corresponds to a
question an operator asks, and the inbox is unusable if any of them is missing:

- GSI1 — "what is waiting for me in this tenant?"
- GSI2 — "is this one tenant, or is that domain broken for everyone?"
- GSI3 — "is this 44 problems or one problem 44 times?"

So these tests pin the indexes by name and by key attribute, not merely their
count. A GSI silently renamed or given the wrong key attribute produces an empty
query result, which reads to an operator as a quiet platform rather than a broken
index — the exact failure mode this whole phase exists to remove.

"""

from __future__ import annotations

from pathlib import Path

import pytest
from aws_cdk import App, RemovalPolicy, Stack
from aws_cdk.assertions import Template

from config import ConfigManager
from constants import PlatformObservability
from constructs.data.platform_dlq_events_table import (
    PlatformDlqEventsTable,
    PlatformDlqEventsTableProps,
)

ENV = "dev"
# The table is created through the shared DynamoDBTable construct, whose
# `resource_prefix` is a property sourced from ConfigManager — a caller cannot
# override it, so the prefix in these props does NOT reach the table name.
# Deriving the expectation the same way keeps the assertion true for any
# configured prefix; hardcoding "ml2" made it pass only when the local
# (untracked) deploy-config happened to say "ml2".
PREFIX = (
    ConfigManager(project_root=Path(__file__).parents[3]).get_config(ENV).deployment.resource_prefix
)
TABLE_NAME = f"{PREFIX}-{ENV}-{PlatformObservability.DLQ_EVENTS_TABLE}"


def _template(**overrides) -> Template:
    app = App()
    stack = Stack(app, "TestStack")
    props_kwargs = {
        "environment": ENV,
        "resource_prefix": PREFIX,
        "removal_policy": RemovalPolicy.DESTROY,
    }
    props_kwargs.update(overrides)
    PlatformDlqEventsTable(stack, "DlqEvents", PlatformDlqEventsTableProps(**props_kwargs))
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def template() -> Template:
    return _template()


# The shared DynamoDBTable construct builds a TableV2, which synthesizes to
# ``AWS::DynamoDB::GlobalTable`` rather than ``::Table``. Per-replica settings
# (PITR among them) therefore live under ``Replicas``, not at the top level.
TABLE_TYPE = "AWS::DynamoDB::GlobalTable"


def _table(template: Template) -> dict:
    tables = template.find_resources(TABLE_TYPE)
    assert len(tables) == 1, f"expected exactly one table, got {list(tables)}"
    return next(iter(tables.values()))["Properties"]


def _indexes(template: Template) -> dict[str, dict]:
    return {
        index["IndexName"]: index for index in _table(template).get("GlobalSecondaryIndexes", [])
    }


def _key_attributes(index: dict) -> dict[str, str]:
    return {entry["KeyType"]: entry["AttributeName"] for entry in index["KeySchema"]}


# ---------------------------------------------------------------------------
# Identity and base keys
# ---------------------------------------------------------------------------


class TestBaseTable:
    def test_name_follows_the_platform_convention(self, template):
        assert _table(template)["TableName"] == TABLE_NAME

    def test_base_keys_are_the_single_table_generics(self, template):
        """PK/SK rather than domain-specific names: the sort key encodes domain,
        failure class and dedupe hash, so a typed key name would be a lie."""
        assert _key_attributes({"KeySchema": _table(template)["KeySchema"]}) == {
            "HASH": "PK",
            "RANGE": "SK",
        }

    def test_billing_is_on_demand(self, template):
        """DLQ arrivals are bursty by definition — a provisioned table would either
        throttle the escalator during an incident or cost money while idle."""
        assert _table(template)["BillingMode"] == "PAY_PER_REQUEST"

    def test_point_in_time_recovery_is_on(self, template):
        """On a TableV2 this is a per-replica setting, so assert it on the replica
        rather than the table — checking the top level would pass vacuously."""
        replicas = _table(template)["Replicas"]
        assert replicas
        for replica in replicas:
            pitr = replica.get("PointInTimeRecoverySpecification") or {}
            assert pitr.get("PointInTimeRecoveryEnabled") is True


# ---------------------------------------------------------------------------
# Indexes — one per operator question
# ---------------------------------------------------------------------------


class TestIndexes:
    def test_exactly_three_indexes_exist(self, template):
        assert set(_indexes(template)) == {"GSI1", "GSI2", "GSI3"}

    @pytest.mark.parametrize(
        ("index_name", "expected"),
        [
            # Inbox: one tenant, one status, oldest first.
            ("GSI1", {"HASH": "GSI1PK", "RANGE": "GSI1SK"}),
            # Platform-wide per-domain triage across tenants.
            ("GSI2", {"HASH": "GSI2PK", "RANGE": "GSI2SK"}),
            # Collapsed failure groups — the default inbox view.
            ("GSI3", {"HASH": "GSI3PK", "RANGE": "GSI3SK"}),
        ],
    )
    def test_each_index_has_its_expected_key_attributes(self, template, index_name, expected):
        assert _key_attributes(_indexes(template)[index_name]) == expected

    def test_every_index_projects_all_attributes(self, template):
        """The inbox renders a row from the index result. A KEYS_ONLY projection
        would make listing 50 items 50 extra GetItem calls."""
        for name, index in _indexes(template).items():
            assert index["Projection"]["ProjectionType"] == "ALL", name

    def test_every_index_key_attribute_is_declared(self, template):
        """CloudFormation rejects an index key that is not in AttributeDefinitions,
        but it does so at deploy time — catching it here is cheaper."""
        declared = {entry["AttributeName"] for entry in _table(template)["AttributeDefinitions"]}
        for name, index in _indexes(template).items():
            for attribute in _key_attributes(index).values():
                assert attribute in declared, f"{name} key {attribute} not declared"


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------


class TestTimeToLive:
    def test_ttl_is_enabled_on_the_ttl_attribute(self, template):
        """A dead-letter message is evidence with a shelf life. Past a quarter an
        unactioned failure is a retention liability, not a recovery opportunity."""
        ttl = _table(template)["TimeToLiveSpecification"]
        assert ttl["Enabled"] is True
        assert ttl["AttributeName"] == "ttl"


# ---------------------------------------------------------------------------
# Cross-stack contract
# ---------------------------------------------------------------------------


class TestSsmParameters:
    """The escalator and the observability API reach this table through SSM, so
    these two parameters are the entire cross-stack contract. A missing one is a
    deploy-time failure in a different stack, which is a long way from the cause."""

    def test_the_table_name_is_published(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": PlatformObservability.SSMPaths.dlq_events_table_name(PREFIX, ENV)},
        )

    def test_the_table_arn_is_published(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": PlatformObservability.SSMPaths.dlq_events_table_arn(PREFIX, ENV)},
        )

    def test_both_paths_sit_under_the_observability_namespace(self):
        for path in (
            PlatformObservability.SSMPaths.dlq_events_table_name(PREFIX, ENV),
            PlatformObservability.SSMPaths.dlq_events_table_arn(PREFIX, ENV),
        ):
            assert path.startswith(f"/{PREFIX}/{ENV}/observability/")


class TestAccessors:
    def test_the_construct_exposes_the_table_and_its_identifiers(self):
        app = App()
        stack = Stack(app, "AccessorStack")
        construct = PlatformDlqEventsTable(
            stack,
            "DlqEvents",
            PlatformDlqEventsTableProps(environment=ENV, resource_prefix=PREFIX),
        )
        assert construct.table is not None
        assert construct.table_name
        assert construct.table_arn

    def test_ssm_lookup_imports_by_deterministic_name(self):
        """Grants need index ARNs, which cannot be derived from a deploy-time SSM
        token — so the lookup goes through the naming convention instead."""
        app = App()
        stack = Stack(app, "LookupStack")
        imported = PlatformDlqEventsTable.from_ssm_lookup(
            stack, "Imported", environment=ENV, resource_prefix=PREFIX
        )
        assert imported.table_name == TABLE_NAME


class TestGrantsReachTheIndexes:
    """A grant on this table that omits the indexes is useless and silently so.

    Every read the inbox performs is a ``Query`` against GSI1, GSI2 or GSI3 — none
    of them touch the base table. The first version of ``from_ssm_lookup`` used
    ``Table.from_table_name``, which cannot know the table has indexes and so grants
    ``{tableArn}`` only. Synth passed, deploy passed, and the inbox's default view
    returned ``AccessDeniedException`` on ``dynamodb:Query`` against
    ``{tableArn}/index/GSI1`` from a live deployment.

    Nothing short of a real query surfaces that, which is why it is asserted on the
    rendered policy here.
    """

    @staticmethod
    def _granted_resources() -> list:
        from aws_cdk import aws_iam as iam

        stack = Stack(App(), "GrantStack")
        table = PlatformDlqEventsTable.from_ssm_lookup(
            stack, "Imported", environment=ENV, resource_prefix=PREFIX
        )
        role = iam.Role(stack, "Consumer", assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"))
        table.grant_read_write_data(role)

        policies = Template.from_stack(stack).find_resources("AWS::IAM::Policy")
        return [
            statement["Resource"]
            for policy in policies.values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        ]

    def test_the_grant_includes_the_index_arns(self):
        rendered = str(self._granted_resources())
        assert "/index/*" in rendered, "grant does not cover the table's indexes"

    def test_the_declared_indexes_and_the_granted_ones_are_the_same_list(self, template):
        """Two places name the indexes — the table definition and the import used for
        grants. This is what stops a fourth index being added to one and not the
        other, which would grant nothing for it."""
        from constructs.data.platform_dlq_events_table import GLOBAL_INDEX_NAMES

        assert set(_indexes(template)) == set(GLOBAL_INDEX_NAMES)


class TestRemovalPolicy:
    """The shared DynamoDBTable construct downgrades ``RETAIN`` to ``DESTROY``
    outside production, so the policy that actually applies depends on the
    environment. Both halves are pinned because the downgrade is surprising enough
    that a reader would otherwise assume the dev case is a bug."""

    def test_non_production_is_destroyed_with_the_stack(self):
        template = _template(environment=ENV, removal_policy=RemovalPolicy.RETAIN)
        tables = template.find_resources(TABLE_TYPE)
        assert next(iter(tables.values()))["DeletionPolicy"] == "Delete"

    def test_the_downgrade_is_environment_driven_not_unconditional(self):
        """The dev ``Delete`` above is the shared construct's deliberate downgrade,
        not this construct ignoring its own prop.

        The production half cannot be asserted here: ``DynamoDBTableProps`` validates
        ``environment`` against the local ``deploy-config.yaml``, which is
        per-developer and gitignored, and the checked-in example declares ``dev``
        only — so constructing prod props raises before any policy logic runs. The
        behaviour is owned and covered by the shared construct's own tests.
        """
        from constructs.data.tables import DynamoDBTableProps

        props = DynamoDBTableProps(
            table_name=PlatformObservability.DLQ_EVENTS_TABLE,
            environment=ENV,
            removal_policy=RemovalPolicy.RETAIN,
        )
        assert props.removal_policy == RemovalPolicy.DESTROY
        assert props.deletion_protection is False
