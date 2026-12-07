"""Background retry of a sync's failed objects: pages through all of them, claims and
queues each page, records progress, and continues in a new invocation before it
runs out of time."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from connectors.workers.sync.retry import handler as retry

EVENT = {
    "jobId": "job-1",
    "runId": "run-1",
    "connectorId": "conn-1",
    "tenantId": "t1",
    "bucketName": "src-bkt",
    "targetQueueUrl": "https://sqs/ingest",
    "reason": "asset lookup returned 503",
    "prefix": "images/",
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(retry, "SYNC_JOB_TABLE", "jobs")
    monkeypatch.setattr(retry, "SYNC_WORK_QUEUE_URL", "https://sqs/work")


def _ctx(ms_left=600_000):
    ctx = MagicMock()
    ctx.get_remaining_time_in_millis.return_value = ms_left
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:1:function:retry"
    return ctx


def test_every_page_is_claimed_queued_and_counted_then_the_run_finishes():
    pages = [(["images/a.png", "images/b.png"], {"c": 1}), (["images/c.png"], None)]
    with (
        patch.object(retry.sync_failures, "page_failed", side_effect=pages) as page,
        patch.object(retry.sync_failures, "claim_keys", side_effect=lambda t, j, keys: keys),
        patch.object(retry.sync_failures, "add_run_progress") as progress,
        patch.object(retry.sync_failures, "finish_run") as finish,
        patch.object(
            retry.sync_failures, "get_run", return_value={"runId": "run-1", "status": "running"}
        ),
        patch.object(retry, "sqs") as sqs,
        patch.object(retry, "dynamodb"),
    ):
        sqs.send_message_batch.return_value = {}
        retry.handler(dict(EVENT), _ctx())

    assert page.call_args_list[0].kwargs["reason"] == "asset lookup returned 503"
    assert page.call_args_list[0].kwargs["prefix"] == "images/"
    sent = [
        json.loads(e["MessageBody"])
        for c in sqs.send_message_batch.call_args_list
        for e in c.kwargs["Entries"]
    ]
    assert [m["key"] for m in sent] == ["images/a.png", "images/b.png", "images/c.png"]
    assert all(m["retry"] is True and m["syncJobId"] == "job-1" for m in sent)
    assert [c.kwargs["queued"] for c in progress.call_args_list] == [2, 1]
    assert finish.call_args.kwargs["status"] == "completed"


def test_it_continues_in_a_new_invocation_before_its_time_runs_out():
    with (
        patch.object(retry.sync_failures, "page_failed", return_value=(["a"], {"next": 2})),
        patch.object(retry.sync_failures, "claim_keys", side_effect=lambda t, j, keys: keys),
        patch.object(retry.sync_failures, "add_run_progress"),
        patch.object(retry.sync_failures, "finish_run") as finish,
        patch.object(
            retry.sync_failures, "get_run", return_value={"runId": "run-1", "status": "running"}
        ),
        patch.object(retry, "sqs") as sqs,
        patch.object(retry, "lambda_client") as lam,
        patch.object(retry, "dynamodb"),
    ):
        sqs.send_message_batch.return_value = {}
        retry.handler(dict(EVENT), _ctx(ms_left=10_000))

    finish.assert_not_called()
    kw = lam.invoke.call_args.kwargs
    assert kw["InvocationType"] == "Event"
    payload = json.loads(kw["Payload"])
    assert payload["cursor"] == {"next": 2}
    assert payload["runId"] == "run-1"


def test_a_cancelled_or_replaced_run_stops():
    with (
        patch.object(
            retry.sync_failures, "get_run", return_value={"runId": "run-2", "status": "running"}
        ),
        patch.object(retry.sync_failures, "page_failed") as page,
        patch.object(retry, "dynamodb"),
    ):
        retry.handler(dict(EVENT), _ctx())
    page.assert_not_called()


def test_a_key_the_queue_refuses_goes_back_to_failed():
    with (
        patch.object(retry.sync_failures, "page_failed", return_value=(["a", "b"], None)),
        patch.object(retry.sync_failures, "claim_keys", side_effect=lambda t, j, keys: keys),
        patch.object(retry.sync_failures, "add_run_progress") as progress,
        patch.object(retry.sync_failures, "record_retry_failure") as back,
        patch.object(retry.sync_failures, "finish_run"),
        patch.object(
            retry.sync_failures, "get_run", return_value={"runId": "run-1", "status": "running"}
        ),
        patch.object(retry, "sqs") as sqs,
        patch.object(retry, "dynamodb"),
    ):
        sqs.send_message_batch.return_value = {"Failed": [{"Id": "1"}]}
        retry.handler(dict(EVENT), _ctx())

    assert back.call_args.args[2] == "b"
    assert progress.call_args.kwargs["queued"] == 1


def test_an_error_finishes_the_run_as_failed():
    with (
        patch.object(retry.sync_failures, "page_failed", side_effect=RuntimeError("throttled")),
        patch.object(retry.sync_failures, "finish_run") as finish,
        patch.object(
            retry.sync_failures, "get_run", return_value={"runId": "run-1", "status": "running"}
        ),
        patch.object(retry, "dynamodb"),
    ):
        with pytest.raises(RuntimeError):
            retry.handler(dict(EVENT), _ctx())
    assert finish.call_args.kwargs["status"] == "failed"
