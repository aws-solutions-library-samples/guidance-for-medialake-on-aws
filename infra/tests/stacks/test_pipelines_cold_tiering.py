"""The pipelines cold tier, finally with infrastructure.

The archiver worker has existed for a while and had NO infra reference at
all: no Lambda, no stream event source, no Iceberg target. TTL expiry on the
executions table was therefore a plain delete — the row went, nothing archived
it, and the history was gone. Nothing in the suite noticed, because every test
exercised the handler in isolation with a fake cold store.

These tests assert the wiring, not the handler: that the Lambda exists, that it
is the only REMOVE consumer, that the namespace and Iceberg table it writes into
are actually created, and that its grants are confined to this domain.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.core_stack import CoreStack, CoreStackProps
from stacks.pipelines_service_stack import PipelinesServiceStack, PipelinesServiceStackProps

PREFIX = "mlake"
ENVIRONMENT = "dev"


@pytest.fixture(scope="module")
def template() -> Template:
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    CoreStack(
        app,
        f"Core-{ENVIRONMENT}",
        props=CoreStackProps(environment=ENVIRONMENT, resource_prefix=PREFIX),
        env=env,
    )
    stack = PipelinesServiceStack(
        app,
        f"Pipelines-{ENVIRONMENT}",
        props=PipelinesServiceStackProps(
            environment=ENVIRONMENT,
            resource_prefix=PREFIX,
            event_bus_name=f"{PREFIX}-{ENVIRONMENT}-events",
        ),
        env=env,
    )
    return Template.from_stack(stack)


def _function(template: Template, needle: str) -> dict:
    matches = [
        resource["Properties"]
        for resource in template.find_resources("AWS::Lambda::Function").values()
        if needle in str(resource["Properties"].get("FunctionName", ""))
    ]
    assert len(matches) == 1, f"expected one {needle} function, got {len(matches)}"
    return matches[0]


def _policy_statements(template: Template) -> list[dict]:
    statements: list[dict] = []
    for resource in template.find_resources("AWS::IAM::Policy").values():
        statements.extend(resource["Properties"]["PolicyDocument"]["Statement"])
    for resource in template.find_resources("AWS::IAM::Role").values():
        for policy in resource["Properties"].get("Policies", []):
            statements.extend(policy["PolicyDocument"]["Statement"])
    return statements


class TestTheArchiverIsDeployed:
    def test_the_archiver_lambda_exists(self, template: Template) -> None:
        assert _function(template, "pipeline-execution-archiver")

    def test_it_knows_its_cold_target(self, template: Template) -> None:
        env = _function(template, "pipeline-execution-archiver")["Environment"]["Variables"]
        assert env["COLD_NAMESPACE"] == f"{PREFIX}_{ENVIRONMENT}_pipelines_exec"
        assert env["COLD_TABLE"] == "executions"
        assert env["COLD_WORKGROUP"] == f"{PREFIX}-{ENVIRONMENT}-pipelines-exec-cold"
        # Addressed as s3tablescatalog/{table_bucket}: the bare catalog name
        # resolves to no bucket and every MERGE fails "database not found".
        assert env["COLD_CATALOG"] == f"s3tablescatalog/{PREFIX}-{ENVIRONMENT}-cold"

    def test_a_remove_filtered_stream_feeds_it(self, template: Template) -> None:
        """Filtered to REMOVE so the dispatcher (INSERT/MODIFY) and the archiver
        cannot both act on the same record — a single consumer owning the whole
        expiry sequence is what removes the archive/delete race."""
        filtered = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::EventSourceMapping").values()
            if "FilterCriteria" in resource["Properties"]
            and "ExecutionsTable" in json.dumps(resource["Properties"]["EventSourceArn"])
        ]
        assert len(filtered) == 1
        filters = json.dumps(filtered[0]["FilterCriteria"])
        assert "REMOVE" in filters
        assert "INSERT" not in filters
        assert "MODIFY" not in filters

    def test_it_reports_partial_batch_failures(self, template: Template) -> None:
        """TTL has already removed the hot row by the time this runs, so an
        acknowledged failure is history that exists nowhere."""
        filtered = next(
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::EventSourceMapping").values()
            if "FilterCriteria" in resource["Properties"]
            and "ExecutionsTable" in json.dumps(resource["Properties"]["EventSourceArn"])
        )
        assert filtered["FunctionResponseTypes"] == ["ReportBatchItemFailures"]


class TestTheColdTargetExists:
    def test_the_table_is_a_custom_resource_not_the_l1(self, template: Template) -> None:
        """A schema change on AWS::S3Tables::Table forces replacement, and
        CloudFormation replaces create-before-delete, so the new table collides
        with the old one ("A table with an identical name already exists in the
        namespace") and the stack rolls back. Every cold-schema change then needed
        an operator to drop the table by hand."""
        assert template.find_resources("AWS::S3Tables::Table") == {}
        assert len(template.find_resources("Custom::ColdTierIcebergTable")) == 1

    def test_the_workgroup_deletes_recursively(self, template: Template) -> None:
        """Without this, deleting a workgroup that accumulated query executions
        fails and the whole stack destroy stalls."""
        template.has_resource_properties("AWS::Athena::WorkGroup", {"RecursiveDeleteOption": True})

    def test_the_namespace_is_this_domains_own(self, template: Template) -> None:
        namespaces = template.find_resources("AWS::S3Tables::Namespace")
        assert len(namespaces) == 1
        assert next(iter(namespaces.values()))["Properties"]["Namespace"] == (
            f"{PREFIX}_{ENVIRONMENT}_pipelines_exec"
        )

    def test_executions_are_not_in_a_cost_namespace(self, template: Template) -> None:
        """An execution is not a cost fact. Sharing a namespace would make the
        conformed cost views read execution rows they must then remember to
        filter out — a filter that, forgotten anywhere, counts executions as
        money."""
        name = next(iter(template.find_resources("AWS::S3Tables::Namespace").values()))[
            "Properties"
        ]["Namespace"]
        assert not name.endswith("_cost")

    def test_the_iceberg_table_carries_the_declared_schema(self, template: Template) -> None:
        tables = template.find_resources("Custom::ColdTierIcebergTable")
        assert len(tables) == 1
        props = next(iter(tables.values()))["Properties"]
        assert props["TableName"] == "executions"
        by_name = {c["Name"]: c for c in props["Columns"]}
        assert by_name["duration_ms"]["Type"] == "long"
        assert by_name["status"]["Type"] == "string"

    def test_all_four_key_columns_are_required(self, template: Template) -> None:
        """A NULL in a MERGE predicate matches nothing, which would append a new
        cold row on every stream redelivery instead of updating in place.

        THREE columns, not four: ``row_key`` replaced the ``(step_name, epoch)``
        pair, because those are empty on a parent execution row and Athena's
        ``ExecutionParameters`` rejects a zero-length value — under the old key a
        parent execution row could not be written at all.
        """
        props = next(iter(template.find_resources("Custom::ColdTierIcebergTable").values()))[
            "Properties"
        ]
        required = {c["Name"] for c in props["Columns"] if c["Required"] == "true"}
        assert required == {"tenant_id", "execution_id", "row_key"}

    def test_step_name_and_epoch_remain_queryable_columns(self, template: Template) -> None:
        """Dropping them from the key must not drop them from the table: a query
        still needs to filter and group by step."""
        props = next(iter(template.find_resources("Custom::ColdTierIcebergTable").values()))[
            "Properties"
        ]
        names = {c["Name"] for c in props["Columns"]}
        assert {"step_name", "epoch"} <= names

    def test_the_table_waits_for_its_namespace_and_workgroup(self, template: Template) -> None:
        """A table cannot be created in a namespace that does not exist, and the
        schema-evolution path runs its DDL through the workgroup."""
        tables = template.find_resources("Custom::ColdTierIcebergTable")
        assert next(iter(tables.values())).get("DependsOn")


class TestGrantsAreConfinedToThisDomain:
    def test_the_table_write_carries_the_namespace_condition(self, template: Template) -> None:
        statement = next(
            s
            for s in _policy_statements(template)
            if s.get("Sid") == "MergeIntoOwnNamespaceOnlyMlakeDevPipelinesExec"
        )
        assert statement["Condition"] == {
            "StringEquals": {"s3tables:namespace": f"{PREFIX}_{ENVIRONMENT}_pipelines_exec"}
        }

    def test_athena_is_scoped_to_this_domains_workgroup(self, template: Template) -> None:
        statement = next(
            s
            for s in _policy_statements(template)
            if s.get("Sid") == "RunColdTierMergeMlakeDevPipelinesExec"
        )
        resources = json.dumps(statement["Resource"])
        assert f"{PREFIX}-{ENVIRONMENT}-pipelines-exec-cold" in resources

    def test_the_archiver_cannot_reshape_the_table(self, template: Template) -> None:
        statement = next(
            s
            for s in _policy_statements(template)
            if s.get("Sid") == "ReadColdTierCatalogMlakeDevPipelinesExec"
        )
        actions = statement["Action"]
        actions = [actions] if isinstance(actions, str) else actions
        assert all(action.startswith("glue:Get") for action in actions), actions

    def test_the_federated_glue_arns_carry_the_catalog_path(self, template: Template) -> None:
        """THE bug that stopped every cold write. For a federated catalog the Glue
        resource ARNs embed the catalog path —
        ``database/s3tablescatalog/{bucket}/{namespace}`` — not the plain
        ``database/{namespace}``. Granting only the plain form fails, and Athena
        reports the authorization failure as ``TABLE_NOT_FOUND`` for a table that
        plainly exists, so it reads as a missing table for as long as you believe
        the error message.
        """
        statement = next(
            s
            for s in _policy_statements(template)
            if s.get("Sid") == "ReadColdTierCatalogMlakeDevPipelinesExec"
        )
        resources = json.dumps(statement["Resource"])
        assert f"database/s3tablescatalog/{PREFIX}-{ENVIRONMENT}-cold" in resources
        assert f"table/s3tablescatalog/{PREFIX}-{ENVIRONMENT}-cold" in resources

    def test_the_merge_commit_is_granted_on_the_catalog_chain(self, template: Template) -> None:
        """An Iceberg MERGE commits a new metadata pointer, which Glue sees as
        UpdateTable — and the federated write path authorizes it against a CHAIN of
        catalog resources, not the table alone. Granting it only on the table ARN
        fails on ``:catalog``; adding just the bare catalog then fails on
        ``catalog/s3tablescatalog``. Each variant was run as the archiver role.
        """
        statement = next(
            s
            for s in _policy_statements(template)
            if s.get("Sid") == "CommitColdTierSnapshotMlakeDevPipelinesExec"
        )
        assert statement["Action"] == "glue:UpdateTable" or statement["Action"] == [
            "glue:UpdateTable"
        ]
        resources = json.dumps(statement["Resource"])
        assert '":catalog"' in resources or ':catalog"' in resources
        assert "catalog/s3tablescatalog" in resources

    def test_no_lake_formation_grant_is_created(self, template: Template) -> None:
        """It was never needed — see the construct docstring."""
        assert template.find_resources("Custom::ColdTierLakeFormationGrant") == {}


class TestSchemaSingleSource:
    def test_the_construct_reads_the_same_module_the_archiver_imports(self) -> None:
        """The assertion that catches drift at synth time instead of at TTL-expiry
        time against the last remaining copy of an execution."""
        from constants import ColdTier

        assert ColdTier.PIPELINE_EXECUTION_KEY_COLUMNS == (
            "tenant_id",
            "execution_id",
            "row_key",
        )
        assert ColdTier.EXECUTIONS_TABLE == "executions"
        # No key column may be nullable-by-omission: Athena rejects a zero-length
        # parameter, so a key that can be empty is a key that cannot be written.
        assert "row_key" in ColdTier.PIPELINE_EXECUTION_COLUMN_TYPES


class TestTheApiCanReadArchivedExecutions:
    """GET /pipelines/executions/{id} falls back to the cold copy after TTL expiry.

    Without the environment and a read-only grant the fallback has nothing to
    query and the route answers 404 for an execution that was archived.
    """

    def test_the_api_lambda_knows_the_cold_target(self, template: Template) -> None:
        env = _function(template, "pipelines-api")["Environment"]["Variables"]
        assert env["COLD_NAMESPACE"] == f"{PREFIX}_{ENVIRONMENT}_pipelines_exec"
        assert env["COLD_TABLE"] == "executions"
        assert env["COLD_WORKGROUP"] == f"{PREFIX}-{ENVIRONMENT}-pipelines-exec-cold"
        assert env["COLD_CATALOG"] == f"s3tablescatalog/{PREFIX}-{ENVIRONMENT}-cold"

    def test_the_read_grant_exists_and_is_scoped(self, template: Template) -> None:
        sids = {s.get("Sid"): s for s in _policy_statements(template)}
        select = sids["SelectFromOwnNamespaceOnlyMlakeDevPipelinesExec"]
        assert select["Condition"] == {
            "StringEquals": {"s3tables:namespace": f"{PREFIX}_{ENVIRONMENT}_pipelines_exec"}
        }
        athena = sids["RunColdTierSelectMlakeDevPipelinesExec"]
        assert f"{PREFIX}-{ENVIRONMENT}-pipelines-exec-cold" in json.dumps(athena["Resource"])

    def test_the_read_grant_cannot_write_the_table(self, template: Template) -> None:
        read_sids = {
            "RunColdTierSelectMlakeDevPipelinesExec",
            "ReadColdTierCatalogOnlyMlakeDevPipelinesExec",
            "ReadColdTierBucketMetadataOnlyMlakeDevPipelinesExec",
            "SelectFromOwnNamespaceOnlyMlakeDevPipelinesExec",
        }
        actions: list[str] = []
        for s in _policy_statements(template):
            if s.get("Sid") in read_sids:
                a = s["Action"]
                actions.extend([a] if isinstance(a, str) else a)
        assert actions
        forbidden = {
            "glue:UpdateTable",
            "s3tables:PutTableData",
            "s3tables:UpdateTableMetadataLocation",
        }
        assert not forbidden & set(actions)
