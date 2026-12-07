"""step-failure-handled worker: a tolerated failure is recorded on its step row."""

from __future__ import annotations

import json

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

TABLE = "test-executions-fh"
TENANT = "t-1"
EXEC = "exec-1"


def _create_table() -> None:
    boto3.resource("dynamodb", region_name="us-east-1").create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _step(name: str, status: str, attempt: int = 0, instance: str | None = None):
    from domain.models import NodeStatus, StepExecution

    return StepExecution(
        execution_id=EXEC,
        tenant_id=TENANT,
        step_name=name,
        attempt=attempt,
        status=NodeStatus(status),
        node_instance_id=instance,
    )


def _message(detail: dict, message_id: str = "m-1") -> dict:
    return {
        "messageId": message_id,
        "body": json.dumps({"detail-type": "StepFailureHandled", "detail": detail}),
    }


DETAIL = {
    "tenant_id": TENANT,
    "pipeline_id": "p-1",
    "execution_id": EXEC,
    "step": "enrich",
    "node_instance_id": "n_enrich",
    "node_id": "http-request",
    "handling": "continue",
    "error": "NodeTransientError",
    "cause": "x" * 5000,
    "occurred_at": "2026-10-30T10:00:00Z",
}


# --- picking the row (pure) -------------------------------------------------


def test_picks_the_newest_failed_attempt_by_alias_or_instance() -> None:
    from domain.failure_handled import pick_handled_step

    steps = [
        _step("enrich", "failed", 0),
        _step("enrich", "failed", 1),
        _step("other", "succeeded", 0),
    ]
    assert pick_handled_step(steps, step="enrich", node_instance_id="n_enrich").attempt == 1
    # Alias collision: the state is named by the instance id.
    assert (
        pick_handled_step(
            [_step("n_enrich", "timed_out")], step="enrich", node_instance_id="n_enrich"
        ).step_name
        == "n_enrich"
    )
    # The I/O ingest's node_instance_id identifies it too.
    assert (
        pick_handled_step(
            [_step("weird", "failed", instance="n_enrich")],
            step="enrich",
            node_instance_id="n_enrich",
        )
        is not None
    )


def test_a_step_not_finished_yet_is_not_picked() -> None:
    from domain.failure_handled import pick_handled_step

    assert (
        pick_handled_step([_step("enrich", "running")], step="enrich", node_instance_id="n") is None
    )


def test_a_caught_failure_recorded_as_succeeded_is_picked_for_correction() -> None:
    """The vended logs' TaskFailed carries no state name; only the exit is recorded."""
    from domain.failure_handled import needs_status_correction, pick_handled_step

    row = pick_handled_step([_step("enrich", "succeeded")], step="enrich", node_instance_id="n")
    assert row is not None and needs_status_correction(row)
    assert not needs_status_correction(_step("enrich", "failed"))


# --- the worker -------------------------------------------------------------


@pytest.fixture()
def repo(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        from infra.repositories import ExecutionRepository

        yield ExecutionRepository(TABLE)


def test_stamps_the_failed_row(repo) -> None:
    from pipelines.workers.step_failure_handled import handler as h

    repo.put_step_execution(TENANT, _step("enrich", "failed"))
    assert h.process({"Records": [_message(DETAIL)]}, repo) == {"batchItemFailures": []}
    row = repo.get_step_execution(TENANT, EXEC, "enrich", 0)
    assert row.status.value == "failed"  # the lifecycle is untouched
    assert row.failure_handled["handling"] == "continue"
    assert row.failure_handled["error"] == "NodeTransientError"
    assert len(row.failure_handled["cause"]) == 2000


def test_a_row_not_written_yet_is_redelivered_soon(repo, monkeypatch) -> None:
    from unittest.mock import MagicMock

    from pipelines.workers.step_failure_handled import handler as h

    sqs = MagicMock()
    monkeypatch.setattr(h, "_sqs", sqs)
    msg = {
        **_message(DETAIL, "m-9"),
        "receiptHandle": "rh-1",
        "eventSourceARN": "arn:aws:sqs:us-east-1:111122223333:m2-dev-pipe-step-failure-handled",
    }
    out = h.process({"Records": [msg]}, repo)
    assert out == {"batchItemFailures": [{"itemIdentifier": "m-9"}]}
    sqs.change_message_visibility.assert_called_once_with(
        QueueUrl="https://sqs.us-east-1.amazonaws.com/111122223333/m2-dev-pipe-step-failure-handled",
        ReceiptHandle="rh-1",
        VisibilityTimeout=h.RETRY_AFTER_SECONDS,
    )


def test_a_malformed_event_is_dropped_not_retried(repo) -> None:
    from pipelines.workers.step_failure_handled import handler as h

    bad = {k: v for k, v in DETAIL.items() if k != "execution_id"}
    records = [_message(bad, "m-1"), {"messageId": "m-2", "body": "not json"}]
    assert h.process({"Records": records}, repo) == {"batchItemFailures": []}


def test_the_step_route_shows_the_marker(repo) -> None:
    from pipelines.api.routes.execution_steps import _step_to_dict

    repo.put_step_execution(TENANT, _step("enrich", "failed"))
    repo.set_step_failure_handled(TENANT, EXEC, "enrich", 0, failure_handled={"handling": "route"})
    data = _step_to_dict(repo.get_step_execution(TENANT, EXEC, "enrich", 0))
    assert data["failure_handled"] == {"handling": "route"}


def test_a_row_recorded_as_succeeded_is_corrected_to_failed(repo) -> None:
    from pipelines.workers.step_failure_handled import handler as h

    repo.put_step_execution(TENANT, _step("enrich", "succeeded"))
    assert h.process({"Records": [_message(DETAIL)]}, repo) == {"batchItemFailures": []}
    row = repo.get_step_execution(TENANT, EXEC, "enrich", 0)
    assert row.status.value == "failed"
    assert row.error_type == "NodeTransientError"
    assert row.failure_handled["handling"] == "continue"


def test_a_correction_never_overrides_another_terminal_status(repo) -> None:
    repo.put_step_execution(TENANT, _step("enrich", "timed_out"))
    assert not repo.set_step_failure_handled(
        TENANT, EXEC, "enrich", 0, failure_handled={"error": "x"}, mark_failed=True
    )
    assert repo.get_step_execution(TENANT, EXEC, "enrich", 0).status.value == "timed_out"


def test_correct_step_to_failed_only_changes_a_succeeded_row(repo) -> None:
    """Used by the execution-terminal history fill (execution_event_processor)."""
    repo.put_step_execution(TENANT, _step("enrich", "succeeded"))
    assert repo.correct_step_to_failed(
        TENANT, EXEC, "enrich", 0, error_type="NodeContractError", error_message="a broke"
    )
    row = repo.get_step_execution(TENANT, EXEC, "enrich", 0)
    assert (row.status.value, row.error_type, row.error_message) == (
        "failed",
        "NodeContractError",
        "a broke",
    )
    # A second call, or a row in another terminal status, is left alone.
    assert not repo.correct_step_to_failed(
        TENANT, EXEC, "enrich", 0, error_type="X", error_message=""
    )
    assert not repo.correct_step_to_failed(
        TENANT, EXEC, "missing", 0, error_type="X", error_message=""
    )
