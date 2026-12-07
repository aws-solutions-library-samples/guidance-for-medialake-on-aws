"""The conformed cost layer reads every domain and writes none of them.

Two properties carry this construct, and both are security properties rather than
functional ones:

1. It has no write permission to any domain's data. A cross-domain reader that
   can mutate a publisher's namespace is not a reader.
2. It materialises nothing. A materialised copy would be a second source of truth
   for money, which is the drift this whole design exists to prevent.

"""

from __future__ import annotations

import json
import re

import pytest
from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk.assertions import Template

from constructs.data.cost_analytics import (
    CONFORMED_COLUMNS,
    CostAnalytics,
    CostAnalyticsProps,
    build_conformed_sql,
)

PUBLISHERS = ["ml2_dev_agents_cost", "ml2_dev_pipelines_cost"]


def _synth(removal_policy: RemovalPolicy = RemovalPolicy.DESTROY) -> Template:
    app = App()
    stack = Stack(
        app,
        "TestCostAnalytics",
        env=Environment(account="123456789012", region="us-east-1"),
    )
    CostAnalytics(
        stack,
        "CostAnalytics",
        props=CostAnalyticsProps(
            environment="dev",
            resource_prefix="ml2",
            publisher_databases=PUBLISHERS,
            removal_policy=removal_policy,
        ),
    )
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def template() -> Template:
    return _synth()


def _reader_statements(template: Template) -> list[dict]:
    statements: list[dict] = []
    for resource in template.find_resources("AWS::IAM::Policy").values():
        statements.extend(resource["Properties"]["PolicyDocument"]["Statement"])
    return statements


class TestReadOnly:
    def test_no_glue_write_action_is_granted(self, template: Template) -> None:
        """A conformed reader that can mutate a publisher's tables is not a
        reader. Views are created by an operator, not by this role."""
        forbidden = ("glue:CreateTable", "glue:UpdateTable", "glue:DeleteTable", "glue:*")
        for statement in _reader_statements(template):
            actions = statement.get("Action", [])
            actions = [actions] if isinstance(actions, str) else actions
            for action in actions:
                assert action not in forbidden, action

    def test_no_write_to_a_publisher_namespace(self, template: Template) -> None:
        for statement in _reader_statements(template):
            resources = json.dumps(statement.get("Resource", ""))
            if not any(publisher in resources for publisher in PUBLISHERS):
                continue
            actions = statement.get("Action", [])
            actions = [actions] if isinstance(actions, str) else actions
            for action in actions:
                assert action.startswith("glue:Get"), (
                    f"publisher namespace granted a non-read action: {action}"
                )

    def test_every_publisher_is_readable(self, template: Template) -> None:
        """Missing one silently drops a domain's spend from every total."""
        granted = json.dumps(_reader_statements(template))
        for publisher in PUBLISHERS:
            assert publisher in granted

    def test_dynamodb_is_never_touched(self, template: Template) -> None:
        """Cross-domain totals come from published exports, never from another
        domain's operational store."""
        for statement in _reader_statements(template):
            actions = statement.get("Action", [])
            actions = [actions] if isinstance(actions, str) else actions
            for action in actions:
                assert not action.startswith("dynamodb:"), action


class TestMaterialisesNothing:
    def test_the_conformed_database_has_no_tables(self, template: Template) -> None:
        """The query IS the merge. A stored copy would be a second source of
        truth for money."""
        assert template.find_resources("AWS::Glue::Table") == {}

    def test_exactly_one_database_is_created(self, template: Template) -> None:
        databases = template.find_resources("AWS::Glue::Database")
        assert len(databases) == 1

    def test_the_database_is_the_conformed_one(self, template: Template) -> None:
        database = next(iter(template.find_resources("AWS::Glue::Database").values()))
        assert database["Properties"]["DatabaseInput"]["Name"] == "ml2_dev_cost_conformed"

    def test_the_only_bucket_is_for_query_results(self, template: Template) -> None:
        """Not a store of cost data, which is why expiring it loses nothing."""
        buckets = template.find_resources("AWS::S3::Bucket")
        assert len(buckets) == 1
        bucket = next(iter(buckets.values()))
        rules = bucket["Properties"]["LifecycleConfiguration"]["Rules"]
        assert any(rule.get("ExpirationInDays") for rule in rules)


class TestWorkgroup:
    def test_the_named_query_waits_for_its_workgroup(self, template: Template) -> None:
        """`work_group` is passed the workgroup NAME — a literal string, not a
        CloudFormation token — so CloudFormation infers no reference between the
        two and is free to create the named query first. That fails the deploy with
        "WorkGroup is not found", and only sometimes, so it has to be declared."""
        queries = template.find_resources("AWS::Athena::NamedQuery")
        assert queries, "the conformed query should exist"
        workgroup_id = next(iter(template.find_resources("AWS::Athena::WorkGroup")))
        for logical_id, query in queries.items():
            assert workgroup_id in query.get("DependsOn", []), (
                f"{logical_id} must depend on {workgroup_id}"
            )

    def test_configuration_is_enforced(self, template: Template) -> None:
        """So a caller cannot redirect results out of the managed bucket."""
        workgroup = next(iter(template.find_resources("AWS::Athena::WorkGroup").values()))
        config = workgroup["Properties"]["WorkGroupConfiguration"]
        assert config["EnforceWorkGroupConfiguration"] is True

    def test_results_are_encrypted(self, template: Template) -> None:
        workgroup = next(iter(template.find_resources("AWS::Athena::WorkGroup").values()))
        encryption = workgroup["Properties"]["WorkGroupConfiguration"]["ResultConfiguration"][
            "EncryptionConfiguration"
        ]
        assert encryption["EncryptionOption"] == "SSE_S3"

    def test_the_reader_is_scoped_to_this_workgroup(self, template: Template) -> None:
        """An unscoped grant would let this role spend against another team's
        workgroup limits and write into their results bucket."""
        athena_statements = [
            statement
            for statement in _reader_statements(template)
            if any(
                str(action).startswith("athena:")
                for action in (
                    statement["Action"]
                    if isinstance(statement["Action"], list)
                    else [statement["Action"]]
                )
            )
        ]
        assert athena_statements
        for statement in athena_statements:
            resources = json.dumps(statement["Resource"])
            assert "ml2-dev-cost-analytics" in resources
            assert '"*"' not in resources


class TestTeardownIsCheap:
    def test_destroying_it_removes_only_its_own_results(self) -> None:
        """Views-only means removal is cheap: drop the database and the views and
        every domain's data is untouched."""
        template = _synth(RemovalPolicy.DESTROY)
        bucket = next(iter(template.find_resources("AWS::S3::Bucket").values()))
        assert bucket["DeletionPolicy"] == "Delete"

    def test_retain_is_honoured_when_asked(self) -> None:
        template = _synth(RemovalPolicy.RETAIN)
        bucket = next(iter(template.find_resources("AWS::S3::Bucket").values()))
        assert bucket["DeletionPolicy"] == "Retain"
        assert template.find_resources("Custom::S3AutoDeleteObjects") == {}


class TestConformedSql:
    """The union+dedup query, tested as pure text.

    Verified against a real deployment before being codified: the generated SQL
    runs and returns all 19 projected columns. What could NOT be done is wrapping
    it in a view — Athena rejects ``CREATE VIEW`` over the federated S3 Tables
    catalog with "not yet supported for Cross-Account Glue DataCatalogs", while a
    trivial view in the same database succeeds. Hence a saved query.
    """

    CATALOG = "s3tablescatalog/ml2-dev-cold"

    def sql(self, publishers=None) -> str:
        return build_conformed_sql(
            catalog_id=self.CATALOG,
            publisher_databases=publishers if publishers is not None else PUBLISHERS,
            table="cost_facts",
        )

    def test_every_publisher_contributes_a_branch(self) -> None:
        sql = self.sql()
        for database in PUBLISHERS:
            assert f'"{self.CATALOG}"."{database}"."cost_facts"' in sql

    def test_branches_are_union_all(self) -> None:
        # Plain UNION deduplicates on the whole row, which silently merges two
        # genuinely distinct facts that happen to hold identical values — not the
        # deduplication this contract specifies.
        sql = self.sql()
        assert sql.count("UNION ALL") == len(PUBLISHERS) - 1
        assert not re.search(r"UNION(?!\s+ALL)", sql)

    def test_each_branch_is_labelled_with_its_domain(self) -> None:
        # So a reader can attribute a row without joining anything.
        sql = self.sql()
        for database in PUBLISHERS:
            assert f"SELECT '{database}' AS domain" in sql

    def test_deduplication_is_on_the_documented_key(self) -> None:
        assert "PARTITION BY fact_id, dimension" in self.sql()

    def test_the_surviving_row_is_deterministic(self) -> None:
        # Without ORDER BY, the survivor is whichever branch the engine read first,
        # so the same data could total differently between runs.
        assert "ORDER BY domain" in self.sql()

    def test_the_dedup_does_not_invent_a_number(self) -> None:
        # If two domains report different amounts for one fact_id that is a
        # contradiction for the reconciler to surface, not something to average away.
        sql = self.sql().upper()
        for forbidden in ("AVG(", "SUM(", "COALESCE("):
            assert forbidden not in sql

    def test_columns_are_projected_explicitly(self) -> None:
        sql = self.sql()
        assert "SELECT *" not in sql
        for column in CONFORMED_COLUMNS:
            assert column in sql

    def test_a_single_publisher_needs_no_union(self) -> None:
        sql = self.sql(["ml2_dev_agents_cost"])
        assert "UNION" not in sql
        # The dedup still stands: it is unexercised with one publisher and
        # load-bearing the moment a second one publishes about the same work.
        assert "PARTITION BY fact_id, dimension" in sql

    def test_no_publisher_is_rejected(self) -> None:
        # Zero rows would read as "nothing was spent".
        with pytest.raises(ValueError, match="no publisher"):
            self.sql([])

    def test_it_materialises_nothing(self) -> None:
        sql = self.sql().upper()
        for forbidden in ("CREATE TABLE", "INSERT INTO", "CREATE OR REPLACE TABLE"):
            assert forbidden not in sql


class TestReaderEnvironment:
    def test_publishers_travel_as_one_comma_separated_list(self) -> None:
        # One list, two consumers: the saved query unions it and the reconciler sums
        # it. Handing the reader a single name would let them diverge.
        app = App()
        stack = Stack(app, "EnvStack", env=Environment(account="123456789012", region="us-east-1"))
        analytics = CostAnalytics(
            stack,
            "CostAnalytics",
            props=CostAnalyticsProps(
                environment="dev",
                resource_prefix="ml2",
                publisher_databases=PUBLISHERS,
                catalog_id="s3tablescatalog/ml2-dev-cold",
                table_bucket_arn="arn:aws:s3tables:us-east-1:123456789012:bucket/ml2-dev-cold",
            ),
        )
        env = analytics.reader_environment(
            databases=analytics.publisher_databases, table="cost_facts"
        )
        assert env["COST_DATABASES"] == ",".join(PUBLISHERS)
        assert env["COST_CATALOG"] == "s3tablescatalog/ml2-dev-cold"

    def test_the_publisher_list_is_a_copy(self) -> None:
        # A caller mutating it must not silently repoint the conformed query.
        app = App()
        stack = Stack(app, "CopyStack", env=Environment(account="123456789012", region="us-east-1"))
        analytics = CostAnalytics(
            stack,
            "CostAnalytics",
            props=CostAnalyticsProps(
                environment="dev",
                resource_prefix="ml2",
                publisher_databases=PUBLISHERS,
                catalog_id="s3tablescatalog/ml2-dev-cold",
            ),
        )
        analytics.publisher_databases.append("intruder")
        assert "intruder" not in analytics.conformed_sql
