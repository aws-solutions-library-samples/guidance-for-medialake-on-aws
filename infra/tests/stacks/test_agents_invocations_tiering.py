"""Synth-time tests for the agents invocations archival path.

Sibling of ``test_agents_cost_tiering``. The two exports live in the same stack and
read the same DynamoDB stream, which is precisely why these exist: the failure modes
here are about the two paths CONFUSING each other — a shared physical name, a shared
filter, a grant scoped to the wrong namespace — none of which either path's own tests
would notice.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk.assertions import Template

from constants import ColdTier

PREFIX = "mlake"
ENVIRONMENT = "dev"


@pytest.fixture(scope="module")
def template(agents_template_with_nested: Template) -> Template:
    """The agents stack, synthesised once per session in ``conftest``."""
    return agents_template_with_nested


def _esm_for(template: Template, marker: str) -> dict:
    mappings = [
        resource["Properties"]
        for resource in template.find_resources("AWS::Lambda::EventSourceMapping").values()
        if marker in json.dumps(resource["Properties"].get("FunctionName", ""))
    ]
    assert len(mappings) == 1, f"expected exactly one mapping for {marker}, got {len(mappings)}"
    return mappings[0]


def _invocations_table(template: Template) -> dict:
    tables = [
        resource["Properties"]
        for resource in template.find_resources("Custom::ColdTierIcebergTable").values()
        if resource["Properties"].get("TableName") == "invocations"
    ]
    assert len(tables) == 1
    return tables[0]


class TestTheTwoExportsDoNotCollide:
    """The bug class this file exists for."""

    def test_workgroup_names_are_unique(self, template: Template) -> None:
        """A workgroup name is a PHYSICAL identifier.

        Both cold tables in this domain derived their workgroup name from the domain
        alone, so both synthesised ``AWS::Athena::WorkGroup`` with the SAME name and
        the stack would have failed to deploy on the second — a failure no per-export
        test could see, because each export is correct in isolation.
        """
        names = [
            resource["Properties"]["Name"]
            for resource in template.find_resources("AWS::Athena::WorkGroup").values()
        ]
        assert len(names) == len(set(names)), f"colliding workgroup names: {names}"

    def test_namespace_names_are_unique(self, template: Template) -> None:
        names = [
            resource["Properties"]["Namespace"]
            for resource in template.find_resources("AWS::S3Tables::Namespace").values()
        ]
        assert len(names) == len(set(names)), f"colliding namespaces: {names}"

    def test_the_invocations_export_has_its_own_namespace(self, template: Template) -> None:
        """Not the cost namespace: a shared one would make the conformed cost union
        read invocation rows it must then remember to filter out."""
        names = [
            resource["Properties"]["Namespace"]
            for resource in template.find_resources("AWS::S3Tables::Namespace").values()
        ]
        assert f"{PREFIX}_{ENVIRONMENT}_agents_invocations" in names

    def test_each_writer_is_confined_to_its_own_namespace(self, template: Template) -> None:
        """``table/*`` is the only workable S3 Tables resource pattern, so the
        namespace condition is the ONLY thing stopping the invocations archiver from
        merging into the cost table."""
        conditions = []
        for resource in template.find_resources("AWS::IAM::Policy").values():
            for statement in resource["Properties"]["PolicyDocument"]["Statement"]:
                if str(statement.get("Sid", "")).startswith("MergeIntoOwnNamespaceOnly"):
                    conditions.append(statement["Condition"]["StringEquals"]["s3tables:namespace"])
        assert f"{PREFIX}_{ENVIRONMENT}_agents_invocations" in conditions
        assert f"{PREFIX}_{ENVIRONMENT}_agents_cost" in conditions


class TestTheArchiveReader:
    def test_it_exists_as_its_own_function(self, template: Template) -> None:
        """Separate from the API even though both are Python.

        An Athena query takes seconds and is billed by bytes scanned, so running it in
        the API function would tie up compute sized for interactive reads and put one
        slow archive query in the same concurrency pool as every fast one.
        """
        names = [
            resource["Properties"].get("FunctionName")
            for resource in template.find_resources("AWS::Lambda::Function").values()
        ]
        assert f"{PREFIX}-{ENVIRONMENT}-agents-invocations-archive-reader" in names

    def test_the_api_knows_where_to_find_it(self, template: Template) -> None:
        """This env var is also what the list endpoint's coldQueryAvailable is gated
        on, so its absence is what stops the UI offering a search nothing serves."""
        api = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::Function").values()
            if str(resource["Properties"].get("FunctionName", "")).endswith("agents-api")
        ]
        assert api, "agents api function not found"
        assert "INVOCATIONS_ARCHIVE_READER_FUNCTION" in api[0]["Environment"]["Variables"]

    def test_the_api_cannot_query_the_lake_itself(self, template: Template) -> None:
        """The whole point of the reader being separate: Athena and Glue stay off the
        API role, so the interactive path cannot scan the export at all."""
        for resource in template.find_resources("AWS::IAM::Policy").values():
            roles = json.dumps(resource["Properties"].get("Roles", []))
            if "ApiFn" not in roles and "AgentsApi" not in roles:
                continue
            actions = json.dumps(resource["Properties"]["PolicyDocument"]["Statement"])
            assert "athena:StartQueryExecution" not in actions


@pytest.mark.parametrize("worker", ["InvocationsProjector", "InvocationsIndexer"])
def test_the_invocation_workers_read_the_dispatchers_queues_decision_a(template, worker) -> None:
    """One run is one invocation (2026-11-07, A). The agents stream keeps two
    readers per shard, so the stream dispatcher forwards run writes to a queue per
    worker; neither worker reads the stream itself."""
    esm = _esm_for(template, worker)
    assert "StreamArn" not in json.dumps(esm["EventSourceArn"])
    assert esm["FunctionResponseTypes"] == ["ReportBatchItemFailures"]


def test_the_dispatcher_forwards_agent_run_writes(template) -> None:
    (mapping,) = [
        r["Properties"]
        for r in template.find_resources("AWS::Lambda::EventSourceMapping").values()
        if "StreamDispatcher" in json.dumps(r["Properties"]["FunctionName"])
    ]
    patterns = [json.loads(f["Pattern"]) for f in mapping["FilterCriteria"]["Filters"]]
    assert {
        "eventName": ["INSERT", "MODIFY"],
        "dynamodb": {
            "NewImage": {
                "record_type": {"S": ["fabric_run"]},
                "agent_id": {"S": [{"exists": True}]},
            }
        },
    } in patterns
    (fn,) = [
        r["Properties"]
        for r in template.find_resources("AWS::Lambda::Function").values()
        if str(r["Properties"].get("FunctionName", "")).endswith("agents-stream-dispatcher")
    ]
    env = fn["Environment"]["Variables"]
    assert {"INVOCATIONS_PROJECTOR_QUEUE_URL", "INVOCATIONS_INDEXER_QUEUE_URL"} <= set(env)


class TestTheProjectorStream:
    def test_it_reports_partial_batch_failures(self, template: Template) -> None:
        esm = _esm_for(template, "InvocationsProjector")
        assert esm["FunctionResponseTypes"] == ["ReportBatchItemFailures"]


class TestTheArchiver:
    def test_it_drains_the_buffer_queue_in_large_batches(self, template: Template) -> None:
        """One Iceberg commit per batch is the point; a small batch would mean a commit
        per handful of rows and a metadata file for each."""
        esm = _esm_for(template, "InvocationsArchiver")
        assert esm["BatchSize"] == 1000
        assert esm["FunctionResponseTypes"] == ["ReportBatchItemFailures"]

    def test_it_writes_to_the_invocations_table(self, template: Template) -> None:
        functions = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::Function").values()
            if "agents-invocations-archiver" in json.dumps(resource["Properties"]).lower()
        ]
        assert functions, "archiver function not found"
        env = functions[0]["Environment"]["Variables"]
        assert env["COLD_TABLE"] == "invocations"
        assert env["COLD_NAMESPACE"] == f"{PREFIX}_{ENVIRONMENT}_agents_invocations"
        # The catalog must be the s3tablescatalog/<bucket> form; a bare catalog name
        # resolves to no bucket and every query fails with a misleading
        # "database not found".
        assert env["COLD_CATALOG"].startswith("s3tablescatalog/")

    def test_the_buffer_outlives_the_stream(self, template: Template) -> None:
        """DynamoDB Streams retain 24h. A queue retaining less would turn a writer
        outage longer than the stream window into silent data loss."""
        queues = [
            resource["Properties"]
            for resource in template.find_resources("AWS::SQS::Queue").values()
            if resource["Properties"].get("QueueName")
            == f"{PREFIX}-{ENVIRONMENT}-agents-invocations-archival"
        ]
        assert queues, "buffer queue not found"
        assert queues[0]["MessageRetentionPeriod"] == 14 * 24 * 60 * 60


class TestTheSchemaMatchesTheWorker:
    def test_the_table_is_created_with_the_workers_schema(self, template: Template) -> None:
        """Catches drift at synth time rather than on the first archive attempt."""
        props = _invocations_table(template)
        declared = {column["Name"] for column in props["Columns"]}
        assert declared == set(ColdTier.AGENT_INVOCATIONS_COLUMN_TYPES)

    def test_the_natural_key_columns_are_required(self, template: Template) -> None:
        """A NULL in a MERGE predicate matches nothing, so a nullable key column would
        make every redelivery append a duplicate instead of updating in place."""
        props = _invocations_table(template)
        required = {c["Name"] for c in props["Columns"] if c["Required"] == "true"}
        assert required == set(ColdTier.AGENT_INVOCATIONS_KEY_COLUMNS)

    def test_the_partition_column_is_stored(self, template: Template) -> None:
        """Neither s3tables:CreateTable (schema only) nor Athena's Iceberg DDL (no
        partition evolution) can declare a partition spec, so the partition has to be
        a real column the writer populates and the retention DELETE compares."""
        props = _invocations_table(template)
        assert ColdTier.AGENT_INVOCATIONS_PARTITION_COLUMN in {c["Name"] for c in props["Columns"]}

    @pytest.mark.parametrize("column", ["started_at", "completed_at"])
    def test_timestamps_are_strings(self, template: Template, column: str) -> None:
        """Trino's CAST from VARCHAR to TIMESTAMP rejects both the T separator and the
        +00:00 offset that isoformat() produces, and the writer renders values as
        CAST(<literal> AS <type>). Millisecond ISO-8601 sorts chronologically as text,
        which is what makes the range queries and retention DELETE work anyway."""
        by_name = {c["Name"]: c for c in _invocations_table(template)["Columns"]}
        assert by_name[column]["Type"] == "string"


class TestTheFastTierIndexer:
    """A SECOND consumer of the same stream, not a step after the archiver.

    The two tiers must fail independently: an OpenSearch rejection cannot be allowed to
    stop the durable export, and an Athena outage cannot stop the interactive list.
    Chaining them would make the weaker one gate the stronger.
    """

    def test_it_exists_as_its_own_function(self, template: Template) -> None:
        names = [
            resource["Properties"].get("FunctionName")
            for resource in template.find_resources("AWS::Lambda::Function").values()
        ]
        assert f"{PREFIX}-{ENVIRONMENT}-agents-invocations-indexer" in names

    def test_it_reads_the_stream_directly(self, template: Template) -> None:
        """Not the archiver's SQS buffer. Reading the buffer would couple the tiers and
        make the index lag the archiver's batching window for no reason."""
        esm = _esm_for(template, "InvocationsIndexer")
        assert "EventSourceArn" in esm

    def test_it_reports_partial_batch_failures(self, template: Template) -> None:
        esm = _esm_for(template, "InvocationsIndexer")
        assert esm["FunctionResponseTypes"] == ["ReportBatchItemFailures"]

    def test_it_writes_to_the_agents_stream(self, template: Template) -> None:
        """Not the models one. Sharing would make one domain's write volume determine the
        other's rollover point, so a busy Models day would age out Agents history."""
        functions = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::Function").values()
            if resource["Properties"].get("FunctionName")
            == f"{PREFIX}-{ENVIRONMENT}-agents-invocations-indexer"
        ]
        env = functions[0]["Environment"]["Variables"]
        assert env["INVOCATIONS_INDEX"] == "ml-agent-invocations-write"

    def test_the_archiver_and_indexer_are_separate_consumers(self, template: Template) -> None:
        """Each reads its own dispatcher queue; neither depends on the other's success."""
        projector = json.dumps(_esm_for(template, "InvocationsProjector")["EventSourceArn"])
        indexer = json.dumps(_esm_for(template, "InvocationsIndexer")["EventSourceArn"])
        assert "InvocationsProjectorQueue" in projector
        assert "InvocationsIndexerQueue" in indexer


class TestTheArchiverIsSingleFlight:
    """Iceberg commits are optimistically concurrent.

    Two writers committing to one table at the same moment conflict and one loses with
    ICEBERG_COMMIT_ERROR. SQS will happily run several archiver invocations in parallel,
    and that is exactly what happened on the first real batch in a dev account: one shape
    committed and its sibling failed.

    Reserved concurrency of 1 serialises the writer, which is the correct shape for an
    Iceberg table - it accepts one commit at a time. Throughput is not the constraint: the
    batching window already coalesces a minute of invocations into one commit.
    """

    def test_the_archiver_reserves_one_execution(self, template: Template) -> None:
        functions = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::Function").values()
            if resource["Properties"].get("FunctionName")
            == f"{PREFIX}-{ENVIRONMENT}-agents-invocations-archiver"
        ]
        assert functions, "archiver not found"
        assert functions[0].get("ReservedConcurrentExecutions") == 1

    def test_the_indexer_is_not_throttled(self, template: Template) -> None:
        """Only the Iceberg writer needs serialising. OpenSearch handles concurrent bulk
        writes, and throttling the indexer would delay the interactive tier for no reason.
        """
        functions = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::Function").values()
            if resource["Properties"].get("FunctionName")
            == f"{PREFIX}-{ENVIRONMENT}-agents-invocations-indexer"
        ]
        assert functions, "indexer not found"
        assert "ReservedConcurrentExecutions" not in functions[0]


class TestTheIndexerCanOpenAnOpenSearchClient:
    """It needs the client layer, and nothing in this domain previously did.

    The META index worker beside it is a stub that counts stream records and never opens a
    client, so there was no existing path here to inherit the layer from. Without it the
    handler fails at import on `from opensearch_client import get_client`, which surfaces as
    silent invocations and no "Indexed" log line — the stream is consumed and nothing is
    written. Measured in a dev account: 18 invocations, zero documents.
    """

    def test_the_indexer_has_more_than_one_layer(self, template: Template) -> None:
        functions = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::Function").values()
            if resource["Properties"].get("FunctionName")
            == f"{PREFIX}-{ENVIRONMENT}-agents-invocations-indexer"
        ]
        assert functions, "indexer not found"
        layers = functions[0].get("Layers", [])
        # Powertools + shared utilities + domain + opensearch client. The precise count is
        # not the point; the point is that a client layer was added beyond the defaults.
        assert len(layers) >= 4, (
            f"expected the opensearch client layer to be attached, got {len(layers)}"
        )

    def test_the_archiver_does_not_need_it(self, template: Template) -> None:
        """It writes to Iceberg through Athena, not to OpenSearch. Attaching a client layer
        it never opens would be cargo cult."""
        functions = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::Function").values()
            if resource["Properties"].get("FunctionName")
            == f"{PREFIX}-{ENVIRONMENT}-agents-invocations-archiver"
        ]
        assert functions, "archiver not found"
        indexer = [
            r["Properties"]
            for r in template.find_resources("AWS::Lambda::Function").values()
            if r["Properties"].get("FunctionName")
            == f"{PREFIX}-{ENVIRONMENT}-agents-invocations-indexer"
        ][0]
        assert len(functions[0].get("Layers", [])) < len(indexer.get("Layers", []))


class TestTheIndexerHasEverythingItsClientReads:
    """``opensearch_client.get_client`` reads its config with ``os.environ[...]``.

    Not ``.get()`` — so a missing variable is a KeyError at client construction, and the
    traceback ends in ``<frozen os> __getitem__`` naming no variable at all. That is why
    supplying only the endpoint looked sufficient and cost a second deploy cycle.
    """

    REQUIRED = ("OPENSEARCH_ENDPOINT", "OPENSEARCH_REGION", "INVOCATIONS_INDEX")

    def test_every_variable_the_client_reads_is_set(self, template: Template) -> None:
        functions = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::Function").values()
            if resource["Properties"].get("FunctionName")
            == f"{PREFIX}-{ENVIRONMENT}-agents-invocations-indexer"
        ]
        assert functions, "indexer not found"
        env = functions[0]["Environment"]["Variables"]
        missing = [key for key in self.REQUIRED if key not in env]
        assert not missing, f"the OpenSearch client will KeyError on: {missing}"


class TestTheIndexerCanReachTheDomain:
    """The OpenSearch domain is VPC-only.

    Outside the VPC the client resolves the host and then hangs until the socket times out —
    a ConnectionTimeout, which points at nothing. Three separate gaps had to be closed
    before this indexer could write a single document: the client layer, the region
    variable, and the VPC. Each failed in a way that named none of the others.
    """

    def test_the_indexer_is_in_the_vpc(self, template: Template) -> None:
        functions = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::Function").values()
            if resource["Properties"].get("FunctionName")
            == f"{PREFIX}-{ENVIRONMENT}-agents-invocations-indexer"
        ]
        assert functions, "indexer not found"
        assert "VpcConfig" in functions[0], "the indexer cannot reach a VPC-only domain"

    def test_the_archiver_stays_out_of_the_vpc(self, template: Template) -> None:
        """It reaches Athena and S3 Tables over public endpoints. Putting it in the VPC
        would need NAT or interface endpoints for no benefit."""
        functions = [
            resource["Properties"]
            for resource in template.find_resources("AWS::Lambda::Function").values()
            if resource["Properties"].get("FunctionName")
            == f"{PREFIX}-{ENVIRONMENT}-agents-invocations-archiver"
        ]
        assert functions, "archiver not found"
        assert "VpcConfig" not in functions[0]
