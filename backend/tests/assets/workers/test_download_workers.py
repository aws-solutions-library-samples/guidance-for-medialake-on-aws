"""Download worker entry points: SQS step dispatch with partial batch failures, and the sweep."""

import json
from unittest.mock import MagicMock

import pytest
from aws_lambda_powertools.utilities.batch.exceptions import BatchProcessingError
from workers.download_sweep import handler as sweep_handler
from workers.downloads import handler as worker_handler


def _ctx():
    ctx = MagicMock()
    ctx.function_name = "downloads-worker"
    ctx.memory_limit_in_mb = 128
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:t"
    ctx.aws_request_id = "req"
    return ctx


def _sqs(*bodies):
    return {
        "Records": [
            {
                "messageId": f"m{i}",
                "body": json.dumps(b),
                "receiptHandle": "r",
                "attributes": {},
                "messageAttributes": {},
                "eventSource": "aws:sqs",
                "eventSourceARN": "arn:aws:sqs:us-east-1:1:q",
                "awsRegion": "us-east-1",
                "md5OfBody": "",
            }
            for i, b in enumerate(bodies)
        ]
    }


def test_each_step_is_dispatched_and_a_failing_one_is_reported_alone(monkeypatch) -> None:
    worker = MagicMock()
    worker.handle.side_effect = [None, RuntimeError("transient")]
    monkeypatch.setattr(worker_handler, "download_worker", lambda: worker)
    result = worker_handler.handler(
        _sqs(
            {"type": "plan", "tenant_id": "t", "job_id": "j1"},
            {"type": "parts", "tenant_id": "t", "job_id": "j2"},
        ),
        _ctx(),
    )
    assert worker.handle.call_count == 2
    assert result["batchItemFailures"] == [{"itemIdentifier": "m1"}]


def test_a_message_without_ids_fails_rather_than_running(monkeypatch) -> None:
    worker = MagicMock()
    monkeypatch.setattr(worker_handler, "download_worker", lambda: worker)
    with pytest.raises(BatchProcessingError):
        worker_handler.handler(_sqs({"type": "plan"}), _ctx())
    worker.handle.assert_not_called()


def test_sweep_reports_its_counts(monkeypatch) -> None:
    worker = MagicMock()
    worker.sweep.return_value = {"checked": 2, "restored": 1, "advanced": 1, "failed": 0}
    monkeypatch.setattr(sweep_handler, "download_worker", lambda: worker)
    assert sweep_handler.handler({}, _ctx())["restored"] == 1
