"""A worker sync ends by its own report; the monitor fails it only when the reports stop.

A worker sync has no S3 Batch job to poll and a first sync of a large tree may run for
days, so neither ``describe_job`` nor the 24-hour max-age watchdog applies to it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from connectors.domain.sync_engine import WORKER_SYNC_STALE_AFTER
from connectors.workers.sync.completion import handler as completion


def _worker_job(*, created_ago: timedelta, reported_ago: timedelta | None) -> dict:
    now = datetime.now(UTC)
    row = {
        "job_id": "job-1",
        "tenant_id": "t1",
        "connector_id": "c1",
        "engine": "worker",
        "status": "processing",
        "create_time": (now - created_ago).isoformat(),
        "stats": {"total_objects_processed": 12},
        "metadata": {},
    }
    if reported_ago is not None:
        row["last_updated"] = (now - reported_ago).isoformat()
    return row


def _run(job_row):
    table = MagicMock()
    table.get_item.return_value = {"Item": job_row}
    with (
        patch.object(completion, "SYNC_JOB_TABLE", "jobs"),
        patch.object(completion, "ACCOUNT_ID", "111122223333"),
        patch.object(completion.dynamodb, "Table", return_value=table),
        patch.object(completion, "_release_sync_lock") as release,
        patch.object(completion, "_update_sync_history") as history,
        patch.object(completion.s3control, "describe_job") as describe,
    ):
        handled = completion._check_job_completion({"job_id": "job-1"})
    return handled, table, release, history, describe


def test_a_reporting_worker_sync_runs_on_past_the_max_age():
    job = _worker_job(created_ago=timedelta(days=3), reported_ago=timedelta(minutes=5))
    handled, table, release, _history, describe = _run(job)
    assert handled is False
    table.update_item.assert_not_called()
    release.assert_not_called()
    describe.assert_not_called()


def test_a_worker_sync_that_stopped_reporting_is_failed_and_its_lock_released():
    job = _worker_job(
        created_ago=timedelta(days=1), reported_ago=WORKER_SYNC_STALE_AFTER + timedelta(minutes=1)
    )
    handled, table, release, history, describe = _run(job)
    assert handled is True
    values = table.update_item.call_args.kwargs["ExpressionAttributeValues"]
    assert values[":status"] == "failed"
    assert "no sync report" in values[":msg"]
    release.assert_called_once()
    assert history.call_args.args[3] == "failed"
    describe.assert_not_called()


def test_a_worker_sync_with_no_report_yet_is_timed_from_its_start():
    young = _worker_job(created_ago=timedelta(hours=1), reported_ago=None)
    assert _run(young)[0] is False
    old = _worker_job(created_ago=WORKER_SYNC_STALE_AFTER + timedelta(hours=1), reported_ago=None)
    assert _run(old)[0] is True
