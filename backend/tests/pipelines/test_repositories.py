"""Unit tests for PipelineRepository and ExecutionRepository.

Uses moto for DynamoDB mocking with the full table schemas
(PK/SK + GSI2 for pipelines, PK/SK + GSI1-3 for executions).

"""

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

PIPELINES_TABLE = "test-pipelines"
EXECUTIONS_TABLE = "test-executions"
TENANT_A = "tenant-a"
TENANT_B = "tenant-b"


def _create_pipelines_table():
    """Create the pipelines DynamoDB table with PK/SK + GSI2."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    dynamodb.create_table(
        TableName=PIPELINES_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI2",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _create_executions_table():
    """Create the executions DynamoDB table with PK/SK + GSI1-3."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    gsi_attr_defs = []
    gsis = []
    for i in range(1, 4):
        pk_name = f"GSI{i}PK"
        sk_name = f"GSI{i}SK"
        gsi_attr_defs.extend(
            [
                {"AttributeName": pk_name, "AttributeType": "S"},
                {"AttributeName": sk_name, "AttributeType": "S"},
            ]
        )
        gsis.append(
            {
                "IndexName": f"GSI{i}",
                "KeySchema": [
                    {"AttributeName": pk_name, "KeyType": "HASH"},
                    {"AttributeName": sk_name, "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        )

    dynamodb.create_table(
        TableName=EXECUTIONS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            *gsi_attr_defs,
        ],
        GlobalSecondaryIndexes=gsis,
        BillingMode="PAY_PER_REQUEST",
    )


def _sample_pipeline(**overrides):
    """Build a minimal Pipeline domain object."""
    from domain.models import (
        DeploymentStatus,
        Pipeline,
        PipelineConfiguration,
        PipelineSettings,
    )

    defaults = {
        "pipeline_id": "pipe-001",
        "tenant_id": TENANT_A,
        "name": "My Pipeline",
        "description": "Test pipeline",
        "active": False,
        "status": DeploymentStatus.DRAFT,
        "configuration": PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
    }
    defaults.update(overrides)
    return Pipeline(**defaults)


def _sample_execution(**overrides):
    """Build a minimal Execution domain object."""
    from domain.models import Execution, ExecutionStatus

    defaults = {
        "execution_id": "exec-001",
        "tenant_id": TENANT_A,
        "pipeline_id": "pipe-001",
        "pipeline_name": "My Pipeline",
        "status": ExecutionStatus.RUNNING,
        "state_machine_arn": "arn:aws:states:us-east-1:123456789012:stateMachine:test",
        "execution_arn": "arn:aws:states:us-east-1:123456789012:execution:test:run-1",
        "start_time": "2023-11-14T22:13:20Z",
    }
    defaults.update(overrides)
    return Execution(**defaults)


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------


@pytest.fixture
def pipeline_repo():
    """Create a moto-backed PipelineRepository."""
    with mock_aws():
        _create_pipelines_table()
        from infra.repositories import PipelineRepository

        yield PipelineRepository(PIPELINES_TABLE)


@pytest.fixture
def execution_repo():
    """Create a moto-backed ExecutionRepository."""
    with mock_aws():
        _create_executions_table()
        from infra.repositories import ExecutionRepository

        yield ExecutionRepository(EXECUTIONS_TABLE)


# ==================================================================
# PipelineRepository Tests
# ==================================================================


class TestPipelineCreate:
    """Test pipeline creation."""

    def test_create_pipeline(self, pipeline_repo):
        pipeline = _sample_pipeline()
        result = pipeline_repo.create(TENANT_A, pipeline)

        assert result.pipeline_id == "pipe-001"
        assert result.name == "My Pipeline"
        assert result.created_at is not None

    def test_create_duplicate_raises(self, pipeline_repo):
        pipeline = _sample_pipeline()
        pipeline_repo.create(TENANT_A, pipeline)

        with pytest.raises(ValueError, match="already exists"):
            pipeline_repo.create(TENANT_A, pipeline)


class TestPipelineGet:
    """Test pipeline retrieval."""

    def test_get_existing(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline())
        result = pipeline_repo.get(TENANT_A, "pipe-001")

        assert result is not None
        assert result.pipeline_id == "pipe-001"
        assert result.name == "My Pipeline"

    def test_get_nonexistent_returns_none(self, pipeline_repo):
        result = pipeline_repo.get(TENANT_A, "nonexistent")
        assert result is None

    def test_tenant_isolation(self, pipeline_repo):
        """Tenant B cannot read Tenant A's pipeline."""
        pipeline_repo.create(TENANT_A, _sample_pipeline())
        result = pipeline_repo.get(TENANT_B, "pipe-001")
        assert result is None


class TestPipelineUpdate:
    """Test pipeline update."""

    def test_update_existing(self, pipeline_repo):
        pipeline = _sample_pipeline()
        pipeline_repo.create(TENANT_A, pipeline)

        pipeline.name = "Updated Pipeline"
        pipeline.description = "Updated description"
        result = pipeline_repo.update(TENANT_A, pipeline)

        assert result.name == "Updated Pipeline"

        fetched = pipeline_repo.get(TENANT_A, "pipe-001")
        assert fetched.name == "Updated Pipeline"
        assert fetched.description == "Updated description"

    def test_update_nonexistent_raises(self, pipeline_repo):
        pipeline = _sample_pipeline(pipeline_id="nonexistent")
        with pytest.raises(ValueError, match="not found"):
            pipeline_repo.update(TENANT_A, pipeline)


class TestPipelineDelete:
    """Test pipeline deletion."""

    def test_delete_existing(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline())
        pipeline_repo.delete(TENANT_A, "pipe-001")

        result = pipeline_repo.get(TENANT_A, "pipe-001")
        assert result is None

    def test_delete_nonexistent_no_error(self, pipeline_repo):
        """Deleting a non-existent pipeline should not raise."""
        pipeline_repo.delete(TENANT_A, "nonexistent")


class TestNameHistory:
    """The name is a label; the id is the identity. Create and rename write the
    timeline in the same transaction; delete leaves a tombstone."""

    def test_create_writes_revision_one(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline(created_by="u-1"))
        assert pipeline_repo.get(TENANT_A, "pipe-001").name_revision == 1
        [first] = pipeline_repo.list_name_history(TENANT_A, "pipe-001")
        assert first["resource"] == {"kind": "pipeline", "id": "pipe-001"}
        assert (first["revision"], first["name"], first["previousName"], first["reason"]) == (
            1,
            "My Pipeline",
            None,
            "created",
        )
        assert first["changedBy"] == "u-1"

    def test_rename_appends_a_revision_and_bumps_the_counter(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline())
        pipeline = pipeline_repo.get(TENANT_A, "pipe-001")
        pipeline.name = "Better Name"
        pipeline_repo.update(TENANT_A, pipeline, renamed_from="My Pipeline", changed_by="u-2")
        pipeline = pipeline_repo.get(TENANT_A, "pipe-001")
        assert (pipeline.name, pipeline.name_revision) == ("Better Name", 2)
        history = pipeline_repo.list_name_history(TENANT_A, "pipe-001")
        assert [(h["revision"], h["name"], h["previousName"]) for h in history] == [
            (1, "My Pipeline", None),
            (2, "Better Name", "My Pipeline"),
        ]
        assert history[1]["changedBy"] == "u-2"

    def test_previous_names_are_denormalised_for_search(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline())
        pipeline = pipeline_repo.get(TENANT_A, "pipe-001")
        pipeline.name = "Second"
        pipeline_repo.update(TENANT_A, pipeline, renamed_from="My Pipeline")
        pipeline = pipeline_repo.get(TENANT_A, "pipe-001")
        pipeline.name = "Third"
        pipeline_repo.update(TENANT_A, pipeline, renamed_from="Second")
        assert pipeline_repo.get(TENANT_A, "pipe-001").previous_names == ["My Pipeline", "Second"]

    def test_update_without_rename_leaves_the_timeline_alone(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline())
        pipeline = pipeline_repo.get(TENANT_A, "pipe-001")
        pipeline.description = "edited"
        pipeline_repo.update(TENANT_A, pipeline, renamed_from="My Pipeline")
        assert len(pipeline_repo.list_name_history(TENANT_A, "pipe-001")) == 1
        assert pipeline_repo.get(TENANT_A, "pipe-001").name_revision == 1

    def test_stale_rename_is_rejected_and_records_nothing(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline())
        stale = pipeline_repo.get(TENANT_A, "pipe-001")
        fresh = pipeline_repo.get(TENANT_A, "pipe-001")
        fresh.name = "First Rename"
        pipeline_repo.update(TENANT_A, fresh, renamed_from="My Pipeline")
        stale.name = "Second Rename"
        with pytest.raises(pipeline_repo.ConditionalCheckFailed):
            pipeline_repo.update(TENANT_A, stale, renamed_from="My Pipeline")
        assert pipeline_repo.get(TENANT_A, "pipe-001").name == "First Rename"
        assert [h["revision"] for h in pipeline_repo.list_name_history(TENANT_A, "pipe-001")] == [
            1,
            2,
        ]

    def test_delete_leaves_a_tombstone_and_the_timeline(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline())
        pipeline = pipeline_repo.get(TENANT_A, "pipe-001")
        pipeline.name = "Final Name"
        pipeline_repo.update(TENANT_A, pipeline, renamed_from="My Pipeline")
        pipeline_repo.delete(TENANT_A, "pipe-001", deleted_by="u-9")
        assert pipeline_repo.get(TENANT_A, "pipe-001") is None
        tombstone = pipeline_repo.get_tombstone(TENANT_A, "pipe-001")
        assert tombstone["lastName"] == "Final Name"
        assert tombstone["deletedBy"] == "u-9"
        assert tombstone["resource"] == {"kind": "pipeline", "id": "pipe-001"}
        assert len(pipeline_repo.list_name_history(TENANT_A, "pipe-001")) == 2

    def test_tombstone_is_tenant_scoped(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline())
        pipeline_repo.delete(TENANT_A, "pipe-001")
        assert pipeline_repo.get_tombstone(TENANT_B, "pipe-001") is None


class TestPipelineUpdateStatus:
    """Test status-only updates."""

    def test_update_status(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline())
        pipeline_repo.update_status(TENANT_A, "pipe-001", "deployed")

        result = pipeline_repo.get(TENANT_A, "pipe-001")
        assert result.status.value == "deployed"

    def test_update_status_with_resources(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline())
        pipeline_repo.update_status(
            TENANT_A,
            "pipe-001",
            "deployed",
            resources={"state_machine_arn": "arn:aws:states:us-east-1:123:sm:test"},
        )

        result = pipeline_repo.get(TENANT_A, "pipe-001")
        assert result.status.value == "deployed"
        assert result.state_machine_arn == "arn:aws:states:us-east-1:123:sm:test"


class TestNameUniqueness:
    """Test GSI2 name uniqueness check."""

    def test_unique_name_returns_true(self, pipeline_repo):
        assert pipeline_repo.check_name_unique(TENANT_A, "New Pipeline") is True

    def test_duplicate_name_returns_false(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline(name="Existing"))
        assert pipeline_repo.check_name_unique(TENANT_A, "Existing") is False

    def test_same_name_different_tenant_is_unique(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline(name="Shared Name"))
        assert pipeline_repo.check_name_unique(TENANT_B, "Shared Name") is True

    def test_soft_deleted_name_is_reusable(self, pipeline_repo):
        """A deleted pipeline must not hold its name.

        Deletion is a soft delete, so counting tombstones made the name
        unusable forever — which also blocked deploy-time re-hydration from
        replacing a stale default pipeline.
        """
        pipeline_repo.create(TENANT_A, _sample_pipeline(name="Recycled"))
        assert pipeline_repo.check_name_unique(TENANT_A, "Recycled") is False

        pipeline_repo.update_status(TENANT_A, "pipe-001", "deleted")

        assert pipeline_repo.check_name_unique(TENANT_A, "Recycled") is True

    def test_live_name_still_blocked_when_a_tombstone_shares_it(self, pipeline_repo):
        """A tombstone must not mask a LIVE holder of the same name.

        Guards the removal of ``Limit=1``: DynamoDB applies Limit before the
        filter, so a tombstone in the first slot would hide the live match.
        """
        pipeline_repo.create(TENANT_A, _sample_pipeline(pipeline_id="pipe-dead", name="Contested"))
        pipeline_repo.update_status(TENANT_A, "pipe-dead", "deleted")
        pipeline_repo.create(TENANT_A, _sample_pipeline(pipeline_id="pipe-live", name="Contested"))

        assert pipeline_repo.check_name_unique(TENANT_A, "Contested") is False


class TestVersioning:
    """Test version snapshot CRUD."""

    def test_create_and_list_versions(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline())

        pipeline_repo.create_version(TENANT_A, "pipe-001", 1, {"nodes": [], "edges": []})
        pipeline_repo.create_version(
            TENANT_A, "pipe-001", 2, {"nodes": [{"id": "n1"}], "edges": []}
        )

        versions, next_cursor = pipeline_repo.list_versions(TENANT_A, "pipe-001")
        assert len(versions) == 2
        assert versions[0]["version"] == 1
        assert versions[1]["version"] == 2
        assert next_cursor is None

    def test_list_versions_empty(self, pipeline_repo):
        versions, next_cursor = pipeline_repo.list_versions(TENANT_A, "pipe-001")
        assert versions == []
        assert next_cursor is None

    def test_versions_isolated_by_pipeline(self, pipeline_repo):
        pipeline_repo.create(TENANT_A, _sample_pipeline(pipeline_id="pipe-001"))
        pipeline_repo.create(TENANT_A, _sample_pipeline(pipeline_id="pipe-002", name="Other"))

        pipeline_repo.create_version(TENANT_A, "pipe-001", 1, {"v": 1})
        pipeline_repo.create_version(TENANT_A, "pipe-002", 1, {"v": 1})

        versions_1, _ = pipeline_repo.list_versions(TENANT_A, "pipe-001")
        versions_2, _ = pipeline_repo.list_versions(TENANT_A, "pipe-002")
        assert len(versions_1) == 1
        assert len(versions_2) == 1


# ==================================================================
# ExecutionRepository Tests
# ==================================================================


class TestExecutionCreate:
    """Test execution creation."""

    def test_create_execution(self, execution_repo):
        execution = _sample_execution()
        result = execution_repo.create_execution(TENANT_A, execution)

        assert result.execution_id == "exec-001"
        assert result.pipeline_id == "pipe-001"

    def test_create_duplicate_raises(self, execution_repo):
        execution = _sample_execution()
        execution_repo.create_execution(TENANT_A, execution)

        with pytest.raises(ValueError, match="already exists"):
            execution_repo.create_execution(TENANT_A, execution)


class TestExecutionGet:
    """Test execution retrieval."""

    def test_get_existing(self, execution_repo):
        execution_repo.create_execution(TENANT_A, _sample_execution())
        result = execution_repo.get_execution(TENANT_A, "exec-001")

        assert result is not None
        assert result.execution_id == "exec-001"
        assert result.pipeline_name == "My Pipeline"
        assert result.status.value == "running"

    def test_get_nonexistent_returns_none(self, execution_repo):
        result = execution_repo.get_execution(TENANT_A, "nonexistent")
        assert result is None

    def test_tenant_isolation(self, execution_repo):
        """Tenant B cannot read Tenant A's execution."""
        execution_repo.create_execution(TENANT_A, _sample_execution())
        result = execution_repo.get_execution(TENANT_B, "exec-001")
        assert result is None


class TestExecutionUpdate:
    """Test execution updates."""

    def test_update_status(self, execution_repo):
        execution_repo.create_execution(TENANT_A, _sample_execution())
        # end_time is an ISO-8601 string on the Execution model; callers
        # (e.g. the execution event processor) convert SFN epoch-millis stop
        # dates to ISO before persisting — the repo stores verbatim.
        execution_repo.update_execution(
            TENANT_A,
            "exec-001",
            {
                "status": "succeeded",
                "end_time": "2023-11-14T23:13:20Z",
                "duration_seconds": 3600,
            },
        )

        result = execution_repo.get_execution(TENANT_A, "exec-001")
        assert result.status.value == "succeeded"
        assert result.end_time == "2023-11-14T23:13:20Z"
        assert result.duration_seconds == 3600

    def test_update_with_error_details(self, execution_repo):
        execution_repo.create_execution(TENANT_A, _sample_execution())
        execution_repo.update_execution(
            TENANT_A,
            "exec-001",
            {
                "status": "failed",
                "error_type": "States.TaskFailed",
                "error_message": "Lambda returned error",
                "failed_state_name": "ProcessVideo",
            },
        )

        result = execution_repo.get_execution(TENANT_A, "exec-001")
        assert result.status.value == "failed"
        assert result.error_type == "States.TaskFailed"
        assert result.error_message == "Lambda returned error"
        assert result.failed_state_name == "ProcessVideo"

    def test_update_empty_dict_is_noop(self, execution_repo):
        execution_repo.create_execution(TENANT_A, _sample_execution())
        execution_repo.update_execution(TENANT_A, "exec-001", {})

        result = execution_repo.get_execution(TENANT_A, "exec-001")
        assert result.status.value == "running"


# ==================================================================
# StepExecution row tests — attempt-keyed
# ==================================================================


def _sample_step(**overrides):
    from domain.models import NodeStatus, StepExecution

    defaults = {
        "execution_id": "exec-001",
        "tenant_id": TENANT_A,
        "step_name": "transcode_1080p",
        "attempt": 1,
        "status": NodeStatus.SUCCEEDED,
        "node_instance_id": "n_abc123",
        "node_run_id": "nr-1",
        "duration_ms": 4200,
    }
    defaults.update(overrides)
    return StepExecution(**defaults)


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestStepExecutionRows:
    def test_put_and_get_round_trip(self, execution_repo):
        from domain.models import NodeStatus

        execution_repo.put_step_execution(TENANT_A, _sample_step())
        got = execution_repo.get_step_execution(TENANT_A, "exec-001", "transcode_1080p", 1)
        assert got is not None
        assert got.status == NodeStatus.SUCCEEDED
        assert got.node_run_id == "nr-1"
        assert got.duration_ms == 4200

    def test_attempts_are_distinct_rows(self, execution_repo):
        from domain.models import NodeStatus

        execution_repo.put_step_execution(
            TENANT_A, _sample_step(attempt=1, status=NodeStatus.FAILED, node_run_id="nr-1")
        )
        # Resume re-enters the same state at a new epoch — must not overwrite.
        execution_repo.put_step_execution(
            TENANT_A, _sample_step(attempt=2, status=NodeStatus.SUCCEEDED, node_run_id="nr-2")
        )

        a1 = execution_repo.get_step_execution(TENANT_A, "exec-001", "transcode_1080p", 1)
        a2 = execution_repo.get_step_execution(TENANT_A, "exec-001", "transcode_1080p", 2)
        assert a1.status == NodeStatus.FAILED
        assert a2.status == NodeStatus.SUCCEEDED
        assert a1.node_run_id == "nr-1"
        assert a2.node_run_id == "nr-2"

    def test_list_returns_all_steps_of_execution_only(self, execution_repo):
        execution_repo.put_step_execution(TENANT_A, _sample_step(step_name="a", attempt=1))
        execution_repo.put_step_execution(TENANT_A, _sample_step(step_name="b", attempt=1))
        execution_repo.put_step_execution(TENANT_A, _sample_step(step_name="a", attempt=2))
        # A step of a different execution must not leak into the list.
        execution_repo.put_step_execution(
            TENANT_A, _sample_step(execution_id="exec-999", step_name="a", attempt=1)
        )

        steps = execution_repo.list_step_executions(TENANT_A, "exec-001")
        assert len(steps) == 3
        assert all(s.execution_id == "exec-001" for s in steps)
        keys = {(s.step_name, s.attempt) for s in steps}
        assert keys == {("a", 1), ("b", 1), ("a", 2)}

    def test_get_missing_step_returns_none(self, execution_repo):
        assert execution_repo.get_step_execution(TENANT_A, "exec-001", "nope", 1) is None

    def test_step_row_does_not_collide_with_execution_row(self, execution_repo):
        # Execution record and its step rows coexist under the same partition.
        execution_repo.create_execution(TENANT_A, _sample_execution())
        execution_repo.put_step_execution(TENANT_A, _sample_step())
        assert execution_repo.get_execution(TENANT_A, "exec-001") is not None
        assert len(execution_repo.list_step_executions(TENANT_A, "exec-001")) == 1
