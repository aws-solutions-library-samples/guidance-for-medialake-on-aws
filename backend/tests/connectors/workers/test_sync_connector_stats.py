"""After a sync the connector row carries total_size and last_sync_at.

Proof of the outcome: a completed sync with N bytes ingested sets ``total_size`` (added
to the running total), ``last_sync_at`` and ``last_sync_status`` on the connector's
INFO row, and the sync history row's ``bytes_processed`` is that N, not 0.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from connectors.workers.sync.completion import handler as completion
from connectors.workers.sync.processor import handler as processor


def _run_history(status: str, job_stats: dict):
    table = MagicMock()
    table.query.return_value = {"Items": [{"PK": "p", "SK": "SYNC#t", "sync_id": "s-1"}]}
    with (
        patch.object(completion, "CONNECTORS_TABLE", "connectors"),
        patch.object(completion.dynamodb, "Table", return_value=table),
    ):
        completion._update_sync_history("t1", "c-1", "s-1", status, job_stats)
    return table


def _connector_write(table):
    calls = [c for c in table.update_item.call_args_list if c.kwargs["Key"]["SK"] == "INFO"]
    assert len(calls) == 1
    return calls[0].kwargs


def test_completed_sync_sets_total_size_and_last_sync_at():
    table = _run_history("completed", {"objects_created": 3, "bytes_processed": 4096})
    write = _connector_write(table)
    assert "last_sync_at = :now" in write["UpdateExpression"]
    assert "total_size = if_not_exists(total_size, :zero) + :size" in write["UpdateExpression"]
    values = write["ExpressionAttributeValues"]
    assert (values[":size"], values[":status"]) == (4096, "completed")
    assert write["ConditionExpression"] == "attribute_exists(PK)"  # never creates a row


def test_sync_history_reports_the_bytes():
    table = _run_history("completed", {"objects_created": 2, "bytes_processed": 1000})
    history = [c for c in table.update_item.call_args_list if c.kwargs["Key"]["SK"] == "SYNC#t"]
    assert history[0].kwargs["ExpressionAttributeValues"][":stats"]["bytes_processed"] == 1000


def test_zero_object_sync_still_stamps_last_sync_and_adds_nothing():
    table = _run_history("completed", {})
    values = _connector_write(table)["ExpressionAttributeValues"]
    assert values[":size"] == 0
    assert values[":status"] == "completed"


def test_failed_sync_stamps_status_and_keeps_bytes_already_ingested():
    table = _run_history("failed", {"objects_created": 1, "bytes_processed": 10, "errors": 4})
    values = _connector_write(table)["ExpressionAttributeValues"]
    assert (values[":status"], values[":size"]) == ("failed", 10)


def test_connector_write_failure_does_not_block_the_history_row():
    table = MagicMock()
    table.query.return_value = {"Items": [{"PK": "p", "SK": "SYNC#t", "sync_id": "s-1"}]}

    def _update(**kwargs):
        if kwargs["Key"]["SK"] == "INFO":
            raise RuntimeError("boom")

    table.update_item.side_effect = _update
    with (
        patch.object(completion, "CONNECTORS_TABLE", "connectors"),
        patch.object(completion.dynamodb, "Table", return_value=table),
    ):
        completion._update_sync_history("t1", "c-1", "s-1", "completed", {"bytes_processed": 5})
    assert any(c.kwargs["Key"]["SK"] == "SYNC#t" for c in table.update_item.call_args_list)


# -- processor: bytes counted for relayed objects only -------------------------------


def _s3_with(versions):
    s3 = MagicMock()
    s3.get_paginator.return_value.paginate.return_value = [{"Versions": versions}]
    return s3


def test_object_size_reads_the_named_version_or_the_latest():
    versions = [
        {"Key": "a", "VersionId": "v2", "IsLatest": True, "Size": 20},
        {"Key": "a", "VersionId": "v1", "IsLatest": False, "Size": 10},
        {"Key": "ab", "VersionId": "x", "IsLatest": True, "Size": 99},
    ]
    with patch.object(processor, "s3_client", _s3_with(versions)):
        assert processor._object_size("b", "a", "v1") == 10
        assert processor._object_size("b", "a", None) == 20
        assert processor._object_size("b", "a", "null") == 20


def test_object_size_is_zero_when_the_listing_fails():
    s3 = MagicMock()
    s3.get_paginator.side_effect = RuntimeError("denied")
    with patch.object(processor, "s3_client", s3):
        assert processor._object_size("b", "a", None) == 0


def _process(status, existing, versions, **kw):
    stats: dict[str, int] = {}
    with (
        patch.object(processor, "s3_client", _s3_with(versions)),
        patch.object(processor, "_asset_lookup", return_value=(status, existing)),
        patch.object(processor, "_send_to_relay"),
        patch.object(processor, "metrics"),
    ):
        outcome = processor._process_object(
            {"key": "a"}, "c-1", "j-1", "b", "q", "t1", version_stats=stats, **kw
        )
    return outcome, stats


_LATEST_100 = [{"Key": "a", "VersionId": "v1", "IsLatest": True, "Size": 100}]


def test_a_new_object_adds_its_bytes():
    outcome, stats = _process(404, {}, _LATEST_100)
    assert (outcome, stats["bytes_processed"]) == ("new", 100)


def test_a_skipped_object_adds_no_bytes():
    outcome, stats = _process(200, {"assetId": "x", "objectVersionId": "v1"}, _LATEST_100)
    assert outcome == "skipped"
    assert "bytes_processed" not in stats


def test_a_retried_object_adds_no_bytes():
    outcome, stats = _process(404, {}, _LATEST_100, retry=True)
    assert outcome == "new"
    assert "bytes_processed" not in stats


def test_job_stats_write_adds_bytes_processed():
    table = MagicMock()
    with (
        patch.object(processor, "SYNC_JOB_TABLE", "jobs"),
        patch.object(processor.dynamodb, "Table", return_value=table),
    ):
        processor._update_job_stats("j-1", 1, 1, 0, 0, 0, versions={"bytes_processed": 100})
    kwargs = table.update_item.call_args.kwargs
    assert (
        "stats.bytes_processed = if_not_exists(stats.bytes_processed, :zero)"
        in (kwargs["UpdateExpression"])
    )
    assert kwargs["ExpressionAttributeValues"][":bytes_processed"] == 100


# -- non-completed terminal path adds bytes once -------------------------------------


class _AlreadyTerminal(Exception):
    response = {"Error": {"Code": "ConditionalCheckFailedException"}}


def test_terminate_job_adds_bytes_only_when_it_changes_the_status():
    job = {"job_id": "j-1", "tenant_id": "t1", "connector_id": "c-1", "stats": {}}
    jobs = MagicMock()
    jobs.update_item.side_effect = [None, _AlreadyTerminal()]
    with (
        patch.object(completion, "_release_sync_lock"),
        patch.object(completion, "_update_sync_history") as history,
    ):
        completion._terminate_job(jobs, job, status="failed", message="m")
        completion._terminate_job(jobs, job, status="failed", message="m")
    assert jobs.update_item.call_args.kwargs["ConditionExpression"] == "#s <> :status"
    assert history.call_count == 1
