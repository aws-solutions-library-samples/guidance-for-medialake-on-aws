"""A resumed run's error fields describe the attempt that just ended, not the one before.

A Resume redrives the SAME execution, so one execution row sees two terminal events: the
failure, then the success (or a different failure) of the redrive. The row's
``error_type`` / ``error_message`` were only ever written, never cleared, so a resumed
run that succeeded still showed the error of the attempt before it. The row is read
through a real DynamoDB table (moto), because the fix is a REMOVE in the update.
"""

from __future__ import annotations

from unittest.mock import patch

import boto3
import pytest
from domain.models import Execution, ExecutionStatus
from moto import mock_aws

from tests.pipelines.test_execution_event_processor import _make_sqs_record

REGION = "us-east-1"
TABLE = "test-executions"
TENANT = "t-abc"
EXECUTION_ID = "exec-001"
RATE_EXCEEDED = "Rate Exceeded. (Service: AWSLambda; Status Code: 429)"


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
            TENANT,
            Execution(
                execution_id=EXECUTION_ID,
                tenant_id=TENANT,
                pipeline_id="pipe-001",
                pipeline_name="p",
                status=ExecutionStatus.RUNNING,
                start_time="2023-11-14T22:13:20Z",
            ),
        )
        yield repository


def _terminal(repo, status: str, *, error: str = "", cause: str = "") -> Execution:
    from pipelines.workers.execution_event_processor.handler import _process_record

    record = _make_sqs_record(
        sfn_status=status,
        start_date=1700000000000,
        stop_date=1700003600000,
        error=error,
        cause=cause,
    )
    with (
        patch("pipelines.workers.execution_event_processor.handler.publish_event"),
        # The step timeline reads Step Functions history; this test is about the row.
        patch("pipelines.workers.execution_event_processor.handler._ingest_step_timeline"),
        patch(
            "pipelines.workers.execution_event_processor.handler._get_execution_repository",
            return_value=repo,
        ),
    ):
        _process_record(record)
    row = repo.get_execution(TENANT, EXECUTION_ID)
    assert row is not None
    return row


def test_a_resumed_run_that_succeeds_carries_no_error_from_the_failed_attempt(repo):
    failed = _terminal(repo, "FAILED", error="Lambda.TooManyRequestsException", cause=RATE_EXCEEDED)
    assert failed.error_message == RATE_EXCEEDED

    resumed = _terminal(repo, "SUCCEEDED")

    assert resumed.status == ExecutionStatus.SUCCEEDED
    assert resumed.error_type is None
    assert resumed.error_message is None


def test_a_resumed_run_that_fails_again_shows_the_new_failure(repo):
    _terminal(repo, "FAILED", error="Lambda.TooManyRequestsException", cause=RATE_EXCEEDED)

    again = _terminal(repo, "FAILED", error="NodeContractError", cause="bad input")

    assert again.status == ExecutionStatus.FAILED
    assert again.error_type == "NodeContractError"
    assert again.error_message == "bad input"


def test_a_failure_without_a_cause_does_not_keep_the_earlier_cause(repo):
    _terminal(repo, "FAILED", error="A", cause="first cause")

    again = _terminal(repo, "FAILED", error="B")

    assert again.error_type == "B"
    assert again.error_message is None


def test_a_first_failure_still_records_its_error(repo):
    failed = _terminal(repo, "FAILED", error="States.TaskFailed", cause="boom")

    assert failed.error_type == "States.TaskFailed"
    assert failed.error_message == "boom"
