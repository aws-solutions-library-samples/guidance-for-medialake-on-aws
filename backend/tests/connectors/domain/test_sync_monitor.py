"""Pure sync batch-job monitoring shaping."""

from datetime import UTC, datetime, timedelta

from connectors.domain.sync_monitor import (
    build_batch_job_card,
    completion_report_location,
    compute_eta_seconds,
    compute_progress,
    map_batch_status,
    normalize_status,
    task_counts,
    worker_version_badge,
)

NOW = datetime(2026, 7, 12, 12, 0, 0, tzinfo=UTC)


class TestStatusMapping:
    def test_batch_statuses_map_to_normalized_vocabulary(self):
        assert map_batch_status("New") == "queued"
        assert map_batch_status("Preparing") == "queued"
        assert map_batch_status("Active") == "running"
        assert map_batch_status("Complete") == "completed"
        assert map_batch_status("Failed") == "failed"
        assert map_batch_status("Cancelled") == "cancelled"

    def test_unknown_or_absent_batch_status_is_none(self):
        assert map_batch_status(None) is None
        assert map_batch_status("") is None
        assert map_batch_status("SomethingNew") is None

    def test_live_batch_status_wins_over_job_row_status(self):
        # The JOB# row may lag (still "processing") while S3 Batch already completed.
        assert normalize_status("processing", "Complete") == "completed"

    def test_terminal_job_row_wins_over_a_stale_non_terminal_batch_status(self):
        # A re-sync that skips every object completes in seconds; the monitor marks the
        # row completed and stops sweeping, leaving batch_status frozen at "Completing".
        assert normalize_status("completed", "Completing") == "completed"
        assert normalize_status("completed", "Active") == "completed"
        assert normalize_status("failed", "Active") == "failed"
        assert normalize_status("cancelled", "Pausing") == "cancelled"

    def test_a_terminal_batch_status_still_wins_over_a_terminal_row(self):
        assert normalize_status("completed", "Failed") == "failed"

    def test_falls_back_to_job_row_status_before_a_batch_job_exists(self):
        assert normalize_status("discovering", None) == "running"
        assert normalize_status("pending", None) == "queued"
        assert normalize_status("cancelled", None) == "cancelled"
        assert normalize_status(None, None) == "queued"


class TestProgressAndTasks:
    def test_progress_derives_remaining(self):
        stats = {"total_objects_to_process": 100, "total_objects_processed": 30}
        assert compute_progress(stats) == {"discovered": 100, "processed": 30, "remaining": 70}

    def test_progress_never_negative_and_caps_processed(self):
        stats = {"total_objects_to_process": 10, "total_objects_processed": 15}
        assert compute_progress(stats) == {"discovered": 10, "processed": 10, "remaining": 0}

    def test_empty_stats_are_zero(self):
        assert compute_progress({}) == {"discovered": 0, "processed": 0, "remaining": 0}

    def test_task_counts_prefer_batch_fields(self):
        stats = {"tasks_succeeded": 90, "tasks_failed": 3, "errors": 99}
        assert task_counts(stats) == {"succeeded": 90, "failed": 3}

    def test_task_counts_fall_back_before_batch_data(self):
        stats = {"total_objects_processed": 40, "errors": 2}
        assert task_counts(stats) == {"succeeded": 40, "failed": 2}


class TestEta:
    def test_eta_from_elapsed_rate(self):
        started = (NOW - timedelta(seconds=100)).isoformat()
        # 50 of 100 processed in 100s -> 0.5 obj/s -> 50 remaining -> 100s ETA.
        assert compute_eta_seconds(started, 100, 50, NOW) == 100

    def test_no_eta_without_signal(self):
        started = (NOW - timedelta(seconds=100)).isoformat()
        assert compute_eta_seconds(started, 0, 0, NOW) is None  # nothing discovered
        assert compute_eta_seconds(started, 100, 0, NOW) is None  # nothing processed
        assert compute_eta_seconds(started, 100, 100, NOW) is None  # already done
        assert compute_eta_seconds(None, 100, 50, NOW) is None  # no start time
        assert compute_eta_seconds("not-a-date", 100, 50, NOW) is None


class TestReportAndBadge:
    def test_report_location(self):
        assert (
            completion_report_location("infra-bkt", "conn-1", "job-1")
            == "s3://infra-bkt/connector-sync/sync-reports/conn-1/job-1"
        )

    def test_report_location_needs_all_parts(self):
        assert completion_report_location(None, "c", "j") is None
        assert completion_report_location("b", "", "j") is None

    def test_worker_badge(self):
        assert worker_version_badge("3.0.0") == "Same Worker v3.0.0"
        # Stored form is {type}#{semver} — the badge strips the type prefix
        # (the badge once rendered "Same Worker vs3#3.0.0").
        assert worker_version_badge("s3#3.0.0") == "Same Worker v3.0.0"
        assert worker_version_badge(None) == "Same Worker vunknown"


class TestBuildCard:
    def _job_row(self, **overrides):
        row = {
            "job_id": "job-1",
            "connector_id": "conn-1",
            "tenant_id": "tenant-1",
            "status": "processing",
            "status_message": "S3 Batch job b-9 processing",
            "create_time": (NOW - timedelta(seconds=200)).isoformat(),
            "last_updated": NOW.isoformat(),
            "stats": {
                "total_objects_to_process": 100,
                "total_objects_processed": 50,
                "tasks_succeeded": 48,
                "tasks_failed": 2,
            },
            "metadata": {"batch_job_id": "b-9", "batch_status": "Active"},
        }
        row.update(overrides)
        return row

    def test_full_card_shape(self):
        card = build_batch_job_card(
            self._job_row(),
            deployed_version="3.0.0",
            reports_bucket="infra-bkt",
            now=NOW,
        )
        assert card["jobId"] == "job-1"
        assert card["batchJobId"] == "b-9"
        assert card["status"] == "running"
        assert card["progress"] == {"discovered": 100, "processed": 50, "remaining": 50}
        assert card["taskCounts"] == {"succeeded": 48, "failed": 2}
        assert card["workerBadge"] == "Same Worker v3.0.0"
        assert card["etaSeconds"] == 200  # 50 in 200s -> 0.25/s -> 50 left -> 200s
        assert card["completionReport"] == {
            "location": "s3://infra-bkt/connector-sync/sync-reports/conn-1/job-1",
            "scope": "failed_tasks_only",
        }

    def test_persisted_completion_report_wins_over_derived(self):
        row = self._job_row()
        row["metadata"]["completion_report"] = "s3://other/sync-reports/conn-1/job-1"
        card = build_batch_job_card(row, reports_bucket="infra-bkt", now=NOW)
        assert card["completionReport"]["location"] == "s3://other/sync-reports/conn-1/job-1"

    def test_card_before_batch_job_exists(self):
        row = self._job_row(metadata={}, stats={})
        card = build_batch_job_card(row, now=NOW)
        assert card["batchJobId"] is None
        assert card["status"] == "running"  # falls back to the JOB# row status
        assert card["etaSeconds"] is None
        assert card["completionReport"] is None
