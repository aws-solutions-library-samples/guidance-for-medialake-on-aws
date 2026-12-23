"""A run reads as running from the moment its Resume is accepted, and events cannot undo it.

Resume redrives the SAME execution. Until the redrive's own terminal event arrives, the row
used to keep the first attempt's ``failed`` status, error, end time and duration. The resume
route now moves the row to ``running`` when Step Functions accepts the redrive, and stamps the
redrive count (``redrive_count``) it belongs to. Every event carries its own redrive count
(0 for the first attempt), so the row can order them: an event of an earlier attempt that is
late, replayed or out of order is ignored, and a terminal event of the resumed attempt sets
the final status, end time and duration (measured from the original start, as the processor
has always measured them).

The rows live in a real DynamoDB table (moto): the guarantees are conditional writes.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import boto3
import pytest
from domain.models import Execution, ExecutionStatus
from moto import mock_aws

from tests.pipelines.test_execution_event_processor import _make_sqs_record
from tests.pipelines.test_resume_execution_route import (
    EXEC_ARN,
    EXEC_ID,
    TENANT_ID,
    _make_event,
    _resolve,
)

REGION = "us-east-1"
TABLE = "test-executions"
# Recent, so the run is inside the 14-day redrive window the route enforces.
START_MS = (int(time.time()) - 2 * 3600) * 1000
FIRST_FAILURE_MS = START_MS + 60_000
FINAL_STOP_MS = START_MS + 3_600_000
START_ISO = datetime.fromtimestamp(START_MS / 1000, tz=UTC).isoformat().replace("+00:00", "Z")
FINAL_STOP_ISO = (
    datetime.fromtimestamp(FINAL_STOP_MS / 1000, tz=UTC).isoformat().replace("+00:00", "Z")
)
RATE_EXCEEDED = "Rate Exceeded. (Service: AWSLambda; Status Code: 429)"


@pytest.fixture()
def resume_resolver():
    from aws_lambda_powertools.event_handler import APIGatewayRestResolver

    import pipelines.api.routes.resume_execution as mod
    from shared_utilities import register_exception_handlers

    resolver = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(resolver)
    mod.register_resume_execution_route(resolver)
    yield resolver
    mod._exec_repository = None
    mod._sfn_client = None


@pytest.fixture()
def repo(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("EXECUTIONS_TABLE_NAME", TABLE)
    with mock_aws():
        boto3.resource("dynamodb", region_name=REGION).create_table(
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
        from infra.repositories import ExecutionRepository

        repository = ExecutionRepository(TABLE)
        repository.create_execution(
            TENANT_ID,
            Execution(
                execution_id=EXEC_ID,
                tenant_id=TENANT_ID,
                pipeline_id="pipe-001",
                pipeline_name="p",
                status=ExecutionStatus.RUNNING,
                execution_arn=EXEC_ARN,
                start_time=START_ISO,
            ),
        )
        yield repository


class _Ctx:
    tenant_id = TENANT_ID
    user_id = "user-xyz"


def _event(status: str, *, stop_ms: int | None, redrive_count: int | None, error="", cause=""):
    record = _make_sqs_record(
        sfn_status=status,
        execution_arn=EXEC_ARN,
        tenant_id=TENANT_ID,
        start_date=START_MS,
        stop_date=stop_ms,
        error=error,
        cause=cause,
    )
    if redrive_count is not None:
        body = json.loads(record["body"])
        body["detail"]["redriveCount"] = redrive_count
        record["body"] = json.dumps(body)
    return record


def _deliver(repo, record) -> None:
    from pipelines.workers.execution_event_processor.handler import _process_record

    with (
        patch("pipelines.workers.execution_event_processor.handler.publish_event"),
        patch("pipelines.workers.execution_event_processor.handler._ingest_step_timeline"),
        patch(
            "pipelines.workers.execution_event_processor.handler._get_execution_repository",
            return_value=repo,
        ),
    ):
        _process_record(record)


def _raw(repo) -> dict:
    return repo._table.get_item(Key={"PK": repo._pk(TENANT_ID), "SK": repo._exec_sk(EXEC_ID)})[
        "Item"
    ]


def _fail_first_attempt(repo) -> None:
    _deliver(
        repo,
        _event(
            "FAILED",
            stop_ms=FIRST_FAILURE_MS,
            redrive_count=None,
            error="Lambda.TooManyRequestsException",
            cause=RATE_EXCEEDED,
        ),
    )
    assert _raw(repo)["status"] == "failed"


def _resume(repo, resolver, *, redrive_count: int = 1) -> dict:
    import pipelines.api.routes.resume_execution as mod

    sfn = MagicMock()
    sfn.get_execution_history.return_value = {"events": [{"type": "TaskFailed"}]}
    sfn.redrive_execution.return_value = {"redriveDate": "2026-12-21T00:00:00Z"}
    sfn.describe_execution.return_value = {"redriveCount": redrive_count}
    mod._exec_repository = repo
    mod._sfn_client = sfn
    # The route binds ``get_current_context`` by name, so patch it where it is used.
    with (
        patch("pipelines.api.routes.resume_execution.publish_detail"),
        patch("pipelines.api.routes.resume_execution.get_current_context", return_value=_Ctx()),
    ):
        return _resolve(resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/resume"))


def test_an_accepted_resume_shows_the_run_running_with_no_error_or_end(repo, resume_resolver):
    _fail_first_attempt(repo)
    assert _raw(repo)["error_message"] == RATE_EXCEEDED

    result = _resume(repo, resume_resolver)

    assert result["statusCode"] == 202
    row = _raw(repo)
    assert row["status"] == "running"
    for gone in ("error_type", "error_message", "end_time", "duration_seconds", "ttl"):
        assert gone not in row, gone
    assert row["start_time"] == START_ISO


def test_a_late_event_of_the_first_attempt_does_not_undo_the_resume(repo, resume_resolver):
    _fail_first_attempt(repo)
    _resume(repo, resume_resolver)

    # The first attempt's FAILED event is delivered again (redelivery, or out of order).
    _deliver(
        repo,
        _event(
            "FAILED",
            stop_ms=FIRST_FAILURE_MS,
            redrive_count=0,
            error="Lambda.TooManyRequestsException",
            cause=RATE_EXCEEDED,
        ),
    )
    # A first-attempt event that carries no redrive count at all counts as attempt 0 too.
    _deliver(repo, _event("FAILED", stop_ms=FIRST_FAILURE_MS, redrive_count=None, error="X"))

    row = _raw(repo)
    assert row["status"] == "running"
    assert "error_message" not in row and "end_time" not in row


def test_the_terminal_event_after_the_resume_sets_status_end_time_and_duration(
    repo, resume_resolver
):
    _fail_first_attempt(repo)
    _resume(repo, resume_resolver)

    _deliver(repo, _event("SUCCEEDED", stop_ms=FINAL_STOP_MS, redrive_count=1))

    row = _raw(repo)
    assert row["status"] == "succeeded"
    assert row["end_time"] == FINAL_STOP_ISO
    # Measured from the original start to the final stop, as for any run.
    assert int(row["duration_seconds"]) == 3600
    assert "error_type" not in row and "error_message" not in row
    assert "ttl" in row


def test_a_resume_that_fails_again_ends_with_the_new_failure(repo, resume_resolver):
    _fail_first_attempt(repo)
    _resume(repo, resume_resolver)

    _deliver(
        repo,
        _event(
            "FAILED", stop_ms=FINAL_STOP_MS, redrive_count=1, error="NodeContractError", cause="bad"
        ),
    )

    row = _raw(repo)
    assert row["status"] == "failed"
    assert row["error_type"] == "NodeContractError"
    assert row["error_message"] == "bad"


def test_a_resume_response_that_arrives_after_the_run_finished_does_not_reopen_it(
    repo, resume_resolver
):
    _fail_first_attempt(repo)
    # The redriven attempt is so fast its terminal event is processed before the route's write.
    _deliver(repo, _event("SUCCEEDED", stop_ms=FINAL_STOP_MS, redrive_count=1))

    _resume(repo, resume_resolver)

    row = _raw(repo)
    assert row["status"] == "succeeded"
    assert row["end_time"] == FINAL_STOP_ISO


def test_a_second_resume_moves_the_row_to_the_next_attempt(repo, resume_resolver):
    _fail_first_attempt(repo)
    _resume(repo, resume_resolver, redrive_count=1)
    _deliver(repo, _event("FAILED", stop_ms=FINAL_STOP_MS, redrive_count=1, error="E1"))

    _resume(repo, resume_resolver, redrive_count=2)
    # The first redrive's FAILED event again: it is now two attempts old.
    _deliver(repo, _event("FAILED", stop_ms=FINAL_STOP_MS, redrive_count=1, error="E1"))

    assert _raw(repo)["status"] == "running"
    assert int(_raw(repo)["redrive_count"]) == 2


def test_a_resume_whose_attempt_number_cannot_be_read_still_resumes(repo, resume_resolver):
    """The redrive was accepted; failing to read its count must not fail the request."""
    import pipelines.api.routes.resume_execution as mod

    _fail_first_attempt(repo)
    sfn = MagicMock()
    sfn.get_execution_history.return_value = {"events": [{"type": "TaskFailed"}]}
    sfn.describe_execution.side_effect = RuntimeError("throttled")
    mod._exec_repository = repo
    mod._sfn_client = sfn
    with (
        patch("pipelines.api.routes.resume_execution.publish_detail"),
        patch("pipelines.api.routes.resume_execution.get_current_context", return_value=_Ctx()),
    ):
        result = _resolve(resume_resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/resume"))

    assert result["statusCode"] == 202
    # The terminal event of the redrive still sets the final state.
    _deliver(repo, _event("SUCCEEDED", stop_ms=FINAL_STOP_MS, redrive_count=1))
    assert _raw(repo)["status"] == "succeeded"
