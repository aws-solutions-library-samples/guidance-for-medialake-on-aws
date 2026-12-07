"""An out-of-band S3 Batch cancellation must not wedge the sync lock.

The completion monitor's ``Cancelled`` branch returned "already handled by the
cancel endpoint". That is only true for cancellations THROUGH the endpoint —
the sole path that released the connector's sync lock. A job cancelled from the
console/CLI/by AWS kept its JOB row ``processing`` forever, was re-polled every
cycle, and every new sync 409'd "already syncing". Also: no max-age watchdog
existed, so ANY missed terminal signal held the lock forever.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from connectors.workers.sync.completion import handler as completion


def _job_row(**overrides):
    row = {
        "job_id": "job-1",
        "tenant_id": "t1",
        "connector_id": "c1",
        "status": "processing",
        "create_time": datetime.now(UTC).isoformat(),
        "stats": {"total_objects_to_process": 6, "total_objects_processed": 0},
        "metadata": {"batch_job_id": "b-1"},
    }
    row.update(overrides)
    return row


def _run(job_row, describe_response=None):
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
        if describe_response is not None:
            describe.return_value = describe_response
        handled = completion._check_job_completion({"job_id": "job-1"})
    return handled, table, release, history


class TestOutOfBandCancellation:
    def test_cancelled_batch_job_releases_the_lock_and_closes_history(self):
        handled, table, release, history = _run(
            _job_row(), {"Job": {"Status": "Cancelled", "ProgressSummary": {}}}
        )

        assert handled is True
        release.assert_called_once()
        assert history.call_args.args[3] == "cancelled"
        values = table.update_item.call_args.kwargs["ExpressionAttributeValues"]
        assert values[":status"] == "cancelled"

    def test_cancelling_is_still_in_flight(self):
        handled, _table, release, _history = _run(
            _job_row(), {"Job": {"Status": "Cancelling", "ProgressSummary": {}}}
        )
        assert handled is False
        release.assert_not_called()


class TestMaxAgeWatchdog:
    def test_a_job_running_past_the_bound_is_force_failed(self):
        stale = (datetime.now(UTC) - completion.MAX_RUNNING_AGE - timedelta(minutes=1)).isoformat()
        handled, table, release, history = _run(
            _job_row(create_time=stale),
            {"Job": {"Status": "Active", "ProgressSummary": {}}},  # S3 still claims it runs
        )

        assert handled is True
        release.assert_called_once()
        assert history.call_args.args[3] == "failed"
        values = table.update_item.call_args.kwargs["ExpressionAttributeValues"]
        assert values[":status"] == "failed"
        assert "exceeded" in values[":msg"]

    def test_a_fresh_active_job_is_left_alone(self):
        handled, _table, release, _history = _run(
            _job_row(), {"Job": {"Status": "Active", "ProgressSummary": {}}}
        )
        assert handled is False
        release.assert_not_called()

    def test_watchdog_fires_even_when_describe_job_keeps_failing(self):
        stale = (datetime.now(UTC) - completion.MAX_RUNNING_AGE - timedelta(hours=1)).isoformat()
        table = MagicMock()
        table.get_item.return_value = {"Item": _job_row(create_time=stale)}
        with (
            patch.object(completion, "SYNC_JOB_TABLE", "jobs"),
            patch.object(completion, "ACCOUNT_ID", "111122223333"),
            patch.object(completion.dynamodb, "Table", return_value=table),
            patch.object(completion, "_release_sync_lock") as release,
            patch.object(completion, "_update_sync_history"),
            patch.object(completion.s3control, "describe_job", side_effect=RuntimeError("gone")),
        ):
            handled = completion._check_job_completion({"job_id": "job-1"})

        assert handled is True
        release.assert_called_once()

    def test_unparseable_or_missing_create_time_does_not_trip_the_watchdog(self):
        assert completion._running_too_long({}) is False
        assert completion._running_too_long({"create_time": "not-a-date"}) is False
