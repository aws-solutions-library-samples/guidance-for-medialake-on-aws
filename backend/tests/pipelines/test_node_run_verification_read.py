"""Tests — the sanctioned node-run verification read.

``write_step_io`` stamps a sparse GSI1 entry
(``TENANT#{t}#NODERUN#{node_run_id}`` → ``EXEC#{execution_id}``) so scope
owners can resolve ``created_by_run_id == node_run_id`` → owning execution
record and read its TRUE ``is_test``/``draft_id`` binding server-side.
"""

from __future__ import annotations

import pytest
from domain.models import Execution, ExecutionStatus

try:
    import boto3
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False

EXECUTIONS_TABLE = "test-executions-gsi"
TENANT = "tenant-a"
EXEC = "run-1"
NODE_RUN = "nr-42"


def _create_executions_table() -> None:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=EXECUTIONS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _execution(**overrides) -> Execution:
    base = {
        "execution_id": EXEC,
        "tenant_id": TENANT,
        "pipeline_id": "pipe-1",
        "pipeline_name": "Pipe",
        "status": ExecutionStatus.RUNNING,
        "start_time": "2026-07-14T00:00:00Z",
    }
    base.update(overrides)
    return Execution(**base)


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestNodeRunVerificationRead:
    def _repo(self):
        from infra.repositories import ExecutionRepository

        return ExecutionRepository(EXECUTIONS_TABLE)

    def test_resolves_node_run_to_execution(self) -> None:
        with mock_aws():
            _create_executions_table()
            repo = self._repo()
            repo.create_execution(TENANT, _execution())
            repo.write_step_io(TENANT, EXEC, "s1", 0, node_run_id=NODE_RUN)

            resolved = repo.find_execution_by_node_run_id(TENANT, NODE_RUN)
            assert resolved is not None
            assert resolved.execution_id == EXEC
            assert resolved.is_test is False

    def test_resolves_test_run_binding(self) -> None:
        with mock_aws():
            _create_executions_table()
            repo = self._repo()
            repo.create_execution(TENANT, _execution(is_test=True, draft_id="draft-9"))
            repo.write_step_io(TENANT, EXEC, "s1", 0, node_run_id=NODE_RUN)

            resolved = repo.find_execution_by_node_run_id(TENANT, NODE_RUN)
            assert resolved.is_test is True
            assert resolved.draft_id == "draft-9"

    def test_unknown_node_run_returns_none(self) -> None:
        with mock_aws():
            _create_executions_table()
            repo = self._repo()
            repo.create_execution(TENANT, _execution())
            assert repo.find_execution_by_node_run_id(TENANT, "nr-unknown") is None

    def test_tenant_isolation(self) -> None:
        """Another tenant's node_run_id must not resolve (hard partition)."""
        with mock_aws():
            _create_executions_table()
            repo = self._repo()
            repo.create_execution(TENANT, _execution())
            repo.write_step_io(TENANT, EXEC, "s1", 0, node_run_id=NODE_RUN)
            assert repo.find_execution_by_node_run_id("tenant-b", NODE_RUN) is None

    def test_no_gsi_entry_without_node_run_id(self) -> None:
        """A step I/O write without a node_run_id must not enter the index."""
        with mock_aws():
            _create_executions_table()
            repo = self._repo()
            repo.create_execution(TENANT, _execution())
            repo.write_step_io(TENANT, EXEC, "s1", 0, step_manifest_uri="s3://b/m.json")

            item = repo._table.get_item(
                Key={"PK": f"TENANT#{TENANT}", "SK": f"EXEC#{EXEC}#STEP#s1#ATTEMPT#0"}
            )["Item"]
            assert "GSI1PK" not in item

    def test_pointer_round_trip(self) -> None:
        """write_node_run_pointer → get_execution_id_for_node_run (idempotent)."""
        with mock_aws():
            _create_executions_table()
            from infra.repositories import ExecutionRepository

            repo = ExecutionRepository(EXECUTIONS_TABLE)
            repo.write_node_run_pointer(TENANT, NODE_RUN, EXEC)
            repo.write_node_run_pointer(TENANT, NODE_RUN, EXEC)  # at-least-once safe
            assert repo.get_execution_id_for_node_run(TENANT, NODE_RUN) == EXEC
            assert repo.get_execution_id_for_node_run(TENANT, "nr-missing") is None


# The scope-owner adapter (Assets/Entities ``PipelineExecutionVerifier``) no
# longer reads this table directly — it calls the internal verification route
# (``GET /pipelines/node-runs/{id}/verification``). Its contract is
# covered by ``tests/assets/infra/test_execution_verifier.py`` /
# ``tests/entities/infra/test_execution_verifier.py`` (HTTP client, fail-closed,
# caching) and ``tests/pipelines/test_node_run_verification_route.py`` (the
# route's server-side resolution over this repository).
