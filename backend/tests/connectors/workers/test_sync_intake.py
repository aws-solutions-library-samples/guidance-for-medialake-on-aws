"""Sync intake: the Lambda S3 Batch calls, once per object, in generated-manifest mode.

The engine creates one for each sync with reserved concurrency, so Batch is never
throttled by the rest of the account. It only puts each object on the sync work
queue; the shared consumer does the lookups at its own configured pace.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from connectors.workers.sync.intake import handler as intake


def _event(*keys, bucket="src-bkt", schema="2.0"):
    return {
        "invocationSchemaVersion": schema,
        "invocationId": "inv-1",
        "job": {
            "id": "batch-1",
            "userArguments": {
                "connectorId": "conn-1",
                "syncJobId": "job-1",
                "bucketName": "src-bkt",
                "targetQueueUrl": "https://sqs/q",
                "tenantId": "default",
                "manifestMode": "generated",
            },
        },
        "tasks": [
            {"taskId": f"t{i}", "s3Bucket": bucket, "s3Key": k, "s3VersionId": None}
            for i, k in enumerate(keys)
        ],
    }


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(intake, "SYNC_WORK_QUEUE_URL", "https://sqs/work")
    monkeypatch.setattr(intake, "SYNC_JOB_TABLE", "jobs")


def test_each_object_is_queued_with_its_key_decoded_as_inventory_encodes_it():
    # Seen on dev: "+" is a space, "%2B" is a plus.
    with patch.object(intake, "sqs") as sqs, patch.object(intake, "dynamodb") as ddb:
        out = intake.handler(
            _event("images/file++with+spaces.png", "images/e%2Bf.png"), MagicMock()
        )

    bodies = [json.loads(c.kwargs["MessageBody"]) for c in sqs.send_message.call_args_list]
    assert [b["key"] for b in bodies] == ["images/file  with spaces.png", "images/e+f.png"]
    assert all(c.kwargs["QueueUrl"] == "https://sqs/work" for c in sqs.send_message.call_args_list)
    assert bodies[0] == {
        "connectorId": "conn-1",
        "tenantId": "default",
        "syncJobId": "job-1",
        "bucketName": "src-bkt",
        "targetQueueUrl": "https://sqs/q",
        "key": "images/file  with spaces.png",
        # No version id (unversioned bucket) and history import off.
        "importHistory": False,
        "maxVersions": 0,
    }
    assert [r["resultCode"] for r in out["results"]] == ["Succeeded", "Succeeded"]
    assert out["invocationSchemaVersion"] == "2.0"
    assert out["invocationId"] == "inv-1"
    ddb.update_item.assert_not_called()


def test_a_failed_send_is_retried_by_batch_and_the_rest_still_go():
    with patch.object(intake, "sqs") as sqs, patch.object(intake, "dynamodb"):
        sqs.send_message.side_effect = [RuntimeError("throttled"), {}]
        out = intake.handler(_event("a.png", "b.png"), MagicMock())

    assert [r["resultCode"] for r in out["results"]] == ["TemporaryFailure", "Succeeded"]
    assert "throttled" in out["results"][0]["resultString"]


def test_a_folder_placeholder_is_counted_skipped_and_not_queued():
    """A generated list includes keys ending in '/'. Counting them keeps the sync's
    processed count able to reach the total Batch reports."""
    with patch.object(intake, "sqs") as sqs, patch.object(intake, "dynamodb") as ddb:
        out = intake.handler(_event("media/sub/", "a.png"), MagicMock())

    assert sqs.send_message.call_count == 1
    assert out["results"][0] == {
        "taskId": "t0",
        "resultCode": "Succeeded",
        "resultString": "skipped",
    }
    kw = ddb.update_item.call_args.kwargs
    assert kw["TableName"] == "jobs"
    assert kw["Key"] == {"PK": {"S": "JOB#job-1"}, "SK": {"S": "INFO"}}
    assert kw["ExpressionAttributeValues"][":n"] == {"N": "1"}


def test_an_object_in_another_bucket_is_refused():
    """The intake Lambda queues only the connector's own bucket's objects."""
    with patch.object(intake, "sqs") as sqs, patch.object(intake, "dynamodb"):
        out = intake.handler(_event("a.png", bucket="someone-elses"), MagicMock())

    sqs.send_message.assert_not_called()
    assert out["results"][0]["resultCode"] == "PermanentFailure"


def test_it_carries_no_platform_dependencies():
    """Created per sync from one small package, with no layers attached."""
    import ast
    from pathlib import Path

    tree = ast.parse(Path(intake.__file__).read_text())
    imported = {
        (n.module or "").split(".")[0] if isinstance(n, ast.ImportFrom) else a.name.split(".")[0]
        for n in ast.walk(tree)
        if isinstance(n, ast.Import | ast.ImportFrom)
        for a in (n.names if isinstance(n, ast.Import) else [n])
    }
    assert imported <= {"__future__", "json", "logging", "os", "typing", "urllib", "boto3"}, (
        imported
    )


def test_each_invocation_logs_one_summary_line_with_the_job_id(caplog):
    """The sync live view shows a job's log lines by filtering on its id."""
    import logging

    caplog.set_level(logging.INFO)
    with patch.object(intake, "sqs") as sqs, patch.object(intake, "dynamodb"):
        sqs.send_message.side_effect = [{}, RuntimeError("throttled")]
        intake.handler(_event("a.png", "b.png"), MagicMock())

    summaries = [
        json.loads(r.getMessage()) for r in caplog.records if "Sync intake batch" in r.getMessage()
    ]
    assert summaries == [
        {
            "message": "Sync intake batch",
            "job_id": "job-1",
            "queued": 1,
            "skipped": 0,
            "retry": 1,
            "refused": 0,
        }
    ]
