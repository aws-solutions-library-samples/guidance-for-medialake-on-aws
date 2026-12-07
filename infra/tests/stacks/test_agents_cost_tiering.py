from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Template

PREFIX = "mlake"
ENVIRONMENT = "dev"

#: The stack resolves both Lambda assets and a gateway OpenAPI spec with paths
#: relative to the REPO ROOT, while pytest runs from infra/. Two different fixes
#: are needed because two different mechanisms are involved:
#:
#: - the OpenAPI spec is a plain Python ``open()``, so a ``chdir`` fixes it;
#: - Lambda assets are resolved inside the jsii Node process, whose working
#:   directory is fixed when the kernel starts. A Python ``chdir`` does NOT move
#:   it, so relative asset paths are made absolute instead.
#:
#: Doing only one of the two is why ``test_data_plane_stack.py`` ended up
#: quarantined rather than fixed.
_REPO_ROOT = Path(__file__).resolve().parents[3]

_real_from_asset = lambda_.Code.from_asset


def _absolute_from_asset(path: str, **kwargs):
    """Resolve a repo-root-relative asset path for the jsii process."""
    if not os.path.isabs(path):
        candidate = _REPO_ROOT / path
        if candidate.exists():
            return _real_from_asset(str(candidate), **kwargs)
    return _real_from_asset(path, **kwargs)


@pytest.fixture(scope="module")
def template(agents_template: Template) -> Template:
    """Delegates to the session-scoped synth in ``conftest``.

    The build moved there when a second file began asserting on this same stack: a
    fixture imported across test modules makes every consuming parameter look like a
    redefinition of the import, and session scope synthesises once for all of them.
    """
    return agents_template


def _table(template: Template) -> dict:
    """The agents table. CDK's TableV2 renders as GlobalTable, not Table."""
    tables = template.find_resources("AWS::DynamoDB::GlobalTable")
    assert len(tables) == 1, f"expected one agents table, got {len(tables)}"
    return next(iter(tables.values()))["Properties"]


def _archiver_esm(template: Template) -> dict:
    """The cost archiver's stream mapping, selected by the function it targets.

    Not "the only filtered mapping": this domain also projects invocations off the
    same stream with its own filter, and identifying the archiver by being unique
    would make these tests fail the moment a second consumer is added — which says
    nothing about whether cost tiering still works.
    """
    mappings = [
        resource["Properties"]
        for resource in template.find_resources("AWS::Lambda::EventSourceMapping").values()
        if "CostFactArchiver" in json.dumps(resource["Properties"].get("FunctionName", ""))
    ]
    assert len(mappings) == 1, "expected exactly one stream mapping for the cost archiver"
    return mappings[0]


def _cost_table(template: Template) -> dict:
    """The cost_facts table resource, selected by name.

    This domain now provisions two Iceberg tables (cost facts and invocations), so
    "the only table" is no longer a way to find this one.
    """
    tables = [
        resource["Properties"]
        for resource in template.find_resources("Custom::ColdTierIcebergTable").values()
        if resource["Properties"].get("TableName") == "cost_facts"
    ]
    assert len(tables) == 1, "expected exactly one cost_facts table"
    return tables[0]


def _policy_statements(template: Template) -> list[dict]:
    statements: list[dict] = []
    for resource in template.find_resources("AWS::IAM::Policy").values():
        statements.extend(resource["Properties"]["PolicyDocument"]["Statement"])
    return statements


class TestHotTierExpires:
    def test_ttl_is_enabled_on_the_agents_table(self, template: Template) -> None:
        """Without this, facts never expire and the cold tier is never written.

        Note the shape: CDK's TableV2 puts TimeToLiveSpecification at the TOP
        level of the GlobalTable, not on each replica — checking only the replica
        reads as "TTL missing" when it is present.
        """
        ttl = _table(template)["TimeToLiveSpecification"]
        assert ttl == {"AttributeName": "ttl", "Enabled": True}

    def test_the_stream_carries_the_old_image(self, template: Template) -> None:
        """The expiring row IS the payload. Without OLD_IMAGE the archiver is
        invoked with nothing to archive and the record is simply lost."""
        assert _table(template)["StreamSpecification"] == {"StreamViewType": "NEW_AND_OLD_IMAGES"}


class TestArchiverWiring:
    def test_the_archiver_exists(self, template: Template) -> None:
        functions = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::Function").values()
            if "cost-fact-archiver" in str(resource["Properties"].get("FunctionName", ""))
        ]
        assert len(functions) == 1

    def test_it_listens_only_for_removals(self, template: Template) -> None:
        """So it is not woken by every agent write, and cannot race the indexer
        (INSERT/MODIFY) over the same record."""
        mapping = _archiver_esm(template)
        # Fed by its queue, not the stream: the dispatcher is the second reader.
        assert "CostFactInQueue" in json.dumps(mapping["EventSourceArn"])
        filters = json.dumps(mapping["FilterCriteria"])
        assert "REMOVE" in filters
        assert "CostFact" in filters
        assert "INSERT" not in filters
        assert "MODIFY" not in filters

    def test_it_reports_partial_batch_failures(self, template: Template) -> None:
        """A failed archive must be redelivered. Acknowledging it loses the money
        as soon as the hot row is gone."""
        assert _archiver_esm(template)["FunctionResponseTypes"] == ["ReportBatchItemFailures"]

    def test_it_knows_where_to_publish(self, template: Template) -> None:
        functions = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::Function").values()
            if "cost-fact-archiver" in str(resource["Properties"].get("FunctionName", ""))
        ]
        env = functions[0]["Environment"]["Variables"]
        assert env["COST_COLD_TABLE"] == "cost_facts"
        assert env["COST_COLD_DATABASE"] == f"{PREFIX}_{ENVIRONMENT}_agents_cost"
        assert env["COST_COLD_WORKGROUP"] == f"{PREFIX}-{ENVIRONMENT}-agents-cost-cold"
        # S3 Tables is addressed as s3tablescatalog/{table_bucket}; the bare
        # catalog name resolves to no bucket and every MERGE fails with a
        # misleading "database not found".
        assert env["COST_COLD_CATALOG"] == f"s3tablescatalog/{PREFIX}-{ENVIRONMENT}-cold"


class TestTheColdTargetActuallyExists:
    """The archiver was wired for a namespace and table that nothing created.

    Every one of these would have passed on an env-var check alone, and the first
    MERGE would still have failed — which is why the target is asserted here and
    not just the pointer to it.
    """

    def test_the_namespace_is_created(self, template: Template) -> None:
        # Selected by name, not by being the only one: this domain also publishes an
        # invocations namespace, and the point of this test is that the cost namespace
        # exists with the right name — not that cost is the only thing tiered.
        namespaces = [
            resource["Properties"]["Namespace"]
            for resource in template.find_resources("AWS::S3Tables::Namespace").values()
        ]
        assert f"{PREFIX}_{ENVIRONMENT}_agents_cost" in namespaces

    def test_the_iceberg_table_is_created_with_the_domains_schema(self, template: Template) -> None:
        # A custom resource, not AWS::S3Tables::Table: a schema change on the L1
        # forces replacement, and CloudFormation replaces create-before-delete, so
        # the new table collides with the old one and the stack rolls back.
        assert template.find_resources("AWS::S3Tables::Table") == {}
        props = _cost_table(template)
        by_name = {c["Name"]: c for c in props["Columns"]}
        # Money is decimal, never double: binary floating point cannot represent a
        # decimal price exactly, and a total that is off by a cent with no
        # explanation is the failure this design exists to avoid.
        assert by_name["amount"]["Type"] == "decimal(38,12)"
        assert by_name["input_tokens"]["Type"] == "long"
        assert by_name["dimension"]["Type"] == "string"

    def test_the_natural_key_columns_are_required(self, template: Template) -> None:
        """A NULL in a MERGE predicate matches nothing, so a nullable key column
        would make every stream redelivery append a duplicate cost row instead of
        updating in place."""
        props = _cost_table(template)
        required = {c["Name"] for c in props["Columns"] if c["Required"] == "true"}
        assert required == {"tenant_id", "fact_id"}

    def test_the_workgroup_is_this_domains_own(self, template: Template) -> None:
        """A shared workgroup would put this domain's query results in a bucket
        every other domain's archiver can read."""
        names = [
            resource["Properties"]["Name"]
            for resource in template.find_resources("AWS::Athena::WorkGroup").values()
        ]
        assert f"{PREFIX}-{ENVIRONMENT}-agents-cost-cold" in names
        # A workgroup name is a PHYSICAL identifier, so two exports in one domain
        # sharing one would fail to deploy. Distinctness is the invariant, not count.
        assert len(names) == len(set(names)), f"duplicate workgroup names: {names}"
        props = next(
            resource["Properties"]
            for resource in template.find_resources("AWS::Athena::WorkGroup").values()
            if resource["Properties"]["Name"] == f"{PREFIX}-{ENVIRONMENT}-agents-cost-cold"
        )
        assert props["WorkGroupConfiguration"]["EnforceWorkGroupConfiguration"] is True

    def test_the_schema_matches_the_module_the_archiver_imports(self) -> None:
        """The one assertion that catches drift at synth time rather than at
        TTL-expiry time against the last remaining copy of the record."""
        from constants import ColdTier

        assert ColdTier.AGENT_COST_KEY_COLUMNS == ("tenant_id", "fact_id")
        assert ColdTier.AGENT_COST_COLUMN_TYPES["amount"] == "decimal(38,12)"


class TestArchiverPermissionsAreScoped:
    def test_athena_is_scoped_to_this_domains_workgroup(self, template: Template) -> None:
        """An unscoped grant would let this archiver spend against another team's
        workgroup limits and write into their results bucket."""
        athena = [
            statement
            for statement in _policy_statements(template)
            if statement.get("Sid") == "RunColdTierMergeMlakeDevAgentsCost"
        ]
        # There is one per cold writer in this domain (cost facts, invocations).
        # Asserting on EVERY one is the stronger claim: it catches an unscoped grant
        # on a writer added later, which asserting on a single statement would not.
        assert athena, "expected at least one scoped Athena grant"
        for statement in athena:
            resources = json.dumps(statement["Resource"])
            assert resources != '"*"'
            assert f"workgroup/{PREFIX}-{ENVIRONMENT}-agents-" in resources
        cost = json.dumps([s["Resource"] for s in athena])
        assert f"{PREFIX}-{ENVIRONMENT}-agents-cost-cold" in cost

    def test_glue_is_scoped_to_this_domains_database(self, template: Template) -> None:
        """The archiver publishes to its OWN namespace. It must not be able to
        write another domain's tables."""
        catalog = [
            statement
            for statement in _policy_statements(template)
            if statement.get("Sid") == "ReadColdTierCatalogMlakeDevAgentsCost"
        ]
        assert catalog, "expected at least one scoped catalog grant"
        # No writer in this domain may hold a wildcard database grant, not just the
        # cost one — a single unscoped writer reads every other domain's schema.
        for statement in catalog:
            resources = json.dumps(statement["Resource"])
            assert "database/*" not in resources
            assert "table/*" not in resources
        assert f"{PREFIX}_{ENVIRONMENT}_agents_cost" in json.dumps([s["Resource"] for s in catalog])

    def test_the_table_write_is_confined_by_a_namespace_condition(self, template: Template) -> None:
        """S3 Tables ARNs carry a table UUID, not the namespace, so ``table/*`` is
        the only workable resource pattern — and without this condition that
        pattern grants write access to EVERY domain's cold data."""
        statements = [
            s
            for s in _policy_statements(template)
            if str(s.get("Sid", "")).startswith("MergeIntoOwnNamespaceOnly")
        ]
        assert statements, "expected at least one namespace-confined write grant"
        conditions = [s["Condition"] for s in statements]
        # Every writer must be confined, and to its OWN namespace.
        for condition in conditions:
            assert set(condition) == {"StringEquals"}
            assert "s3tables:namespace" in condition["StringEquals"]
        assert {
            "StringEquals": {"s3tables:namespace": f"{PREFIX}_{ENVIRONMENT}_agents_cost"}
        } in conditions

    def test_the_archiver_cannot_reshape_the_table(self, template: Template) -> None:
        """The Iceberg table is created by CloudFormation. Granting the worker
        Create/Update/DeleteTable would let a bug in it alter the schema of the
        money record."""
        for catalog in [
            s
            for s in _policy_statements(template)
            if str(s.get("Sid", "")).startswith("ReadColdTierCatalog")
        ]:
            actions = catalog["Action"]
            actions = [actions] if isinstance(actions, str) else actions
            assert all(action.startswith("glue:Get") for action in actions), actions

    def test_the_archiver_gets_no_broad_write_actions(self, template: Template) -> None:
        for sid in (
            "RunColdTierMergeMlakeDevAgentsCost",
            "ReadColdTierCatalogMlakeDevAgentsCost",
            "MergeIntoOwnNamespaceOnlyMlakeDevAgentsCost",
        ):
            statement = next(s for s in _policy_statements(template) if s.get("Sid") == sid)
            actions = statement["Action"]
            actions = [actions] if isinstance(actions, str) else actions
            for action in actions:
                assert not action.endswith(":*"), action


class TestApiCanPriceFacts:
    def test_the_api_knows_the_hot_window_and_the_rates_origin(self, template: Template) -> None:
        """The API prices facts by calling the Models rates endpoint. Without the
        endpoint every fact silently becomes PRICING_UNAVAILABLE."""
        functions = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::Function").values()
            if str(resource["Properties"].get("FunctionName", "")).endswith("agents-api")
        ]
        assert len(functions) == 1
        env = functions[0]["Environment"]["Variables"]
        assert env["COST_FACT_TTL_DAYS"] == "7"
        assert "MEDIALAKE_API_ENDPOINT" in env
        # Bound to the signing principal by the ServiceIdentity registry.
        assert env["SERVICE_ID"] == "agents-api"
