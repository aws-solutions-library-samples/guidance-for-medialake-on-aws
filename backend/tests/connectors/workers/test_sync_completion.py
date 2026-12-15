"""Sync completion monitor — batch-monitoring persistence."""

from unittest.mock import ANY, MagicMock

from connectors.workers.sync.completion.handler import (
    _persist_batch_monitoring,
    _report_location_from_desc,
)


class TestReportLocation:
    def test_builds_s3_uri_from_arn_bucket_and_prefix(self):
        desc = {
            "Report": {
                "Enabled": True,
                "Bucket": "arn:aws:s3:::infra-bkt",
                "Prefix": "sync-reports/conn-1/job-1",
            }
        }
        assert _report_location_from_desc(desc) == "s3://infra-bkt/sync-reports/conn-1/job-1"

    def test_disabled_or_absent_report_is_none(self):
        assert _report_location_from_desc({}) is None
        assert _report_location_from_desc({"Report": {"Enabled": False, "Bucket": "b"}}) is None
        assert _report_location_from_desc({"Report": {"Enabled": True}}) is None


class TestPersistBatchMonitoring:
    def test_persists_status_task_counts_and_report(self):
        table = MagicMock()
        _persist_batch_monitoring(
            table,
            "job-1",
            "Active",
            {"NumberOfTasksSucceeded": 40, "NumberOfTasksFailed": 2, "TotalNumberOfTasks": 100},
            {"Report": {"Enabled": True, "Bucket": "arn:aws:s3:::b", "Prefix": "p"}},
        )
        kwargs = table.update_item.call_args.kwargs
        expr = kwargs["UpdateExpression"]
        values = kwargs["ExpressionAttributeValues"]
        assert "metadata.batch_status = :bs" in expr
        assert values[":bs"] == "Active"
        assert values[":ok"] == 40
        assert values[":ko"] == 2
        assert values[":total"] == 100
        assert values[":report"] == "s3://b/p"

    def test_omits_total_and_report_when_absent(self):
        table = MagicMock()
        _persist_batch_monitoring(table, "job-1", "Preparing", {}, {})
        expr = table.update_item.call_args.kwargs["UpdateExpression"]
        assert "total_batch_tasks" not in expr
        assert "completion_report" not in expr

    def test_persistence_failure_never_raises(self):
        table = MagicMock()
        table.update_item.side_effect = RuntimeError("throttled")
        # Must not raise — a monitoring hiccup cannot stop the completion sweep.
        _persist_batch_monitoring(table, "job-1", "Active", {}, {})


class TestCompleteWithFailedTasks:
    def test_batch_complete_counts_failed_tasks_as_processed(self):
        """Complete is terminal: succeeded + failed = accounted for. Counting only
        successes left a run with failed tasks stuck 'processing' forever and the
        connector's sync lock never released."""
        from unittest.mock import patch

        from connectors.workers.sync.completion import handler as completion

        job_row = {
            "job_id": "job-1",
            "tenant_id": "t1",
            "connector_id": "c1",
            "status": "processing",
            "stats": {"total_objects_to_process": 6, "total_objects_processed": 0},
            "metadata": {"batch_job_id": "b-1"},
        }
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
            describe.return_value = {
                "Job": {
                    "Status": "Complete",
                    "ProgressSummary": {
                        "TotalNumberOfTasks": 6,
                        "NumberOfTasksSucceeded": 0,
                        "NumberOfTasksFailed": 6,
                    },
                }
            }
            completed = completion._check_job_completion({"job_id": "job-1"})

        assert completed is True
        release.assert_called_once()
        history.assert_called_once()


class TestChunkModeCompletion:
    """S1: S3 Batch counts CHUNKS; the job's stats must stay in OBJECTS."""

    def _run(self, job_row, progress):
        from unittest.mock import patch

        from connectors.workers.sync.completion import handler as completion

        table = MagicMock()
        table.get_item.return_value = {"Item": job_row}
        with (
            patch.object(completion, "SYNC_JOB_TABLE", "jobs"),
            patch.object(completion, "ACCOUNT_ID", "111122223333"),
            patch.object(completion.dynamodb, "Table", return_value=table),
            patch.object(completion, "_release_sync_lock"),
            patch.object(completion, "_update_sync_history"),
            patch.object(completion.s3control, "describe_job") as describe,
        ):
            describe.return_value = {"Job": {"Status": "Complete", "ProgressSummary": progress}}
            completed = completion._check_job_completion({"job_id": "job-1"})
        return completed, table

    def _row(self, **stats):
        return {
            "job_id": "job-1",
            "tenant_id": "t1",
            "connector_id": "c1",
            "status": "processing",
            "stats": {"total_objects_to_process": 5088, "total_objects_processed": 4000, **stats},
            "metadata": {
                "batch_job_id": "b-1",
                "manifest_mode": "chunks",
                "chunk_size": 100,
                "chunk_count": 51,
            },
        }

    @staticmethod
    def _stats_update(table):
        for call in table.update_item.call_args_list:
            expr = call.kwargs.get("UpdateExpression", "")
            if "stats.total_objects_to_process = :total" in expr:
                return call.kwargs["ExpressionAttributeValues"]
        raise AssertionError("no stats update")

    def test_totals_stay_in_objects_not_chunks(self):
        completed, table = self._run(
            self._row(errors=0),
            {"TotalNumberOfTasks": 51, "NumberOfTasksSucceeded": 51, "NumberOfTasksFailed": 0},
        )
        assert completed is True
        values = self._stats_update(table)
        assert values[":total"] == 5088
        assert values[":processed"] == 5088
        assert values[":errors"] == 0

    def test_errors_are_object_errors_plus_unreadable_chunks(self):
        """Two failed chunks: one failed because of 3 object errors (already counted by
        the processor), one could not be read at all (its objects are unknown, so the
        chunk size counts against errors)."""
        completed, table = self._run(
            self._row(errors=3, error_chunks=1),
            {"TotalNumberOfTasks": 51, "NumberOfTasksSucceeded": 49, "NumberOfTasksFailed": 2},
        )
        assert completed is True
        values = self._stats_update(table)
        assert values[":total"] == 5088
        assert values[":processed"] == 5088
        assert values[":errors"] == 103

    def test_errors_never_exceed_the_object_total(self):
        row = self._row(errors=0)
        row["stats"]["total_objects_to_process"] = 150
        _completed, table = self._run(
            row,
            {"TotalNumberOfTasks": 2, "NumberOfTasksSucceeded": 0, "NumberOfTasksFailed": 2},
        )
        assert self._stats_update(table)[":errors"] == 150

    def test_monitoring_records_chunk_counts_separately_from_task_counts(self):
        """The UI's taskCounts fall back to object processed/errors; writing chunk
        counts into tasks_* would show 51 'tasks' for a 5,088-object sync."""
        table = MagicMock()
        _persist_batch_monitoring(
            table,
            "job-1",
            "Active",
            {"NumberOfTasksSucceeded": 40, "NumberOfTasksFailed": 2, "TotalNumberOfTasks": 51},
            {},
            manifest_mode="chunks",
        )
        expr = table.update_item.call_args.kwargs["UpdateExpression"]
        assert "stats.chunks_succeeded" in expr
        assert "stats.chunks_failed" in expr
        assert "stats.total_chunks" in expr
        assert "tasks_succeeded" not in expr
        assert "total_batch_tasks" not in expr


class TestGeneratedManifestCompletion:
    def test_an_empty_scope_completes_instead_of_failing(self):
        """Batch fails a generated manifest that matched nothing (seen on dev:
        InvalidManifestContent, "Manifest generation found no keys matching the
        filter criteria"). For a sync that is an empty scope, not a failure."""
        from unittest.mock import patch

        from connectors.workers.sync.completion import handler as completion

        job_row = {
            "job_id": "job-1",
            "tenant_id": "t1",
            "connector_id": "c1",
            "status": "processing",
            "stats": {"total_objects_to_process": 0, "total_objects_processed": 0},
            "metadata": {"batch_job_id": "b-1", "manifest_mode": "generated"},
        }
        table = MagicMock()
        table.get_item.return_value = {"Item": job_row}
        with (
            patch.object(completion, "SYNC_JOB_TABLE", "jobs"),
            patch.object(completion, "ACCOUNT_ID", "111122223333"),
            patch.object(completion.dynamodb, "Table", return_value=table),
            patch.object(completion, "_release_sync_lock") as release,
            patch.object(completion, "_update_sync_history") as history,
            patch.object(completion, "_terminate_job") as terminate,
            patch.object(completion.s3control, "describe_job") as describe,
        ):
            describe.return_value = {
                "Job": {
                    "Status": "Failed",
                    "ProgressSummary": {"TotalNumberOfTasks": 0},
                    "FailureReasons": [
                        {
                            "FailureCode": "InvalidManifestContent",
                            "FailureReason": (
                                "Manifest generation found no keys matching the filter criteria."
                            ),
                        }
                    ],
                }
            }
            completed = completion._check_job_completion({"job_id": "job-1"})

        assert completed is True
        terminate.assert_not_called()
        release.assert_called_once()
        assert history.call_args.args[3] == "completed"


class TestQueuedGeneratedCompletion:
    """Generated mode: Batch's Complete means every object was QUEUED. The sync is
    done when the queue's consumer (and the relay) have counted every object, plus
    any task Batch could not queue at all."""

    def _run(self, processed, failed_tasks=0, errors=0):
        from unittest.mock import patch

        from connectors.workers.sync.completion import handler as completion

        job_row = {
            "job_id": "job-1",
            "tenant_id": "t1",
            "connector_id": "c1",
            "status": "processing",
            "stats": {
                "total_objects_to_process": 0,
                "total_objects_processed": processed,
                "errors": errors,
            },
            "metadata": {"batch_job_id": "b-1", "manifest_mode": "generated"},
        }
        table = MagicMock()
        table.get_item.return_value = {"Item": job_row}
        with (
            patch.object(completion, "SYNC_JOB_TABLE", "jobs"),
            patch.object(completion, "ACCOUNT_ID", "111122223333"),
            patch.object(completion.dynamodb, "Table", return_value=table),
            patch.object(completion, "_release_sync_lock") as release,
            patch.object(completion, "_update_sync_history"),
            patch.object(completion.s3control, "describe_job") as describe,
        ):
            describe.return_value = {
                "Job": {
                    "Status": "Complete",
                    "ProgressSummary": {
                        "TotalNumberOfTasks": 5088,
                        "NumberOfTasksSucceeded": 5088 - failed_tasks,
                        "NumberOfTasksFailed": failed_tasks,
                    },
                }
            }
            done = completion._check_job_completion({"job_id": "job-1"})
        return done, table, release

    @staticmethod
    def _expressions(table):
        return [c.kwargs.get("UpdateExpression", "") for c in table.update_item.call_args_list]

    def test_not_done_while_queued_objects_are_still_being_processed(self):
        done, table, release = self._run(processed=4000)

        assert done is False
        release.assert_not_called()
        # The total is recorded, and the processed count is NOT overwritten with
        # Batch's task count.
        exprs = self._expressions(table)
        assert any("stats.total_objects_to_process = :total" in e for e in exprs)
        assert not any("stats.total_objects_processed = :processed" in e for e in exprs)

    def test_done_once_every_object_is_counted(self):
        done, _table, release = self._run(processed=5088)

        assert done is True
        release.assert_called_once()

    def test_tasks_batch_could_not_queue_count_as_errors_and_toward_completion(self):
        done, table, _release = self._run(processed=5086, failed_tasks=2, errors=1)

        assert done is True
        (final,) = [
            c.kwargs
            for c in table.update_item.call_args_list
            if ":completed" in c.kwargs.get("ExpressionAttributeValues", {})
        ]
        assert "stats.#errs" in final["UpdateExpression"]
        assert final["ExpressionAttributeValues"][":extra_errors"] == 2


class TestIntakeLifecycle:
    """The per-sync intake function is deleted when the sync succeeds (giving its
    reservation back) and kept, with an expiry, when it fails."""

    def _job(self, status="processing"):
        return {
            "job_id": "job-1",
            "tenant_id": "t1",
            "connector_id": "c1",
            "status": status,
            "stats": {"total_objects_to_process": 0, "total_objects_processed": 5088},
            "metadata": {
                "batch_job_id": "b-1",
                "manifest_mode": "generated",
                "intake_function": "m2-dev-sync-intake-job1",
            },
        }

    def _run(self, batch_status, processed=5088, failure=None):
        from unittest.mock import patch

        from connectors.workers.sync.completion import handler as completion

        job = self._job()
        job["stats"]["total_objects_processed"] = processed
        table = MagicMock()
        table.get_item.return_value = {"Item": job}
        desc = {
            "Status": batch_status,
            "ProgressSummary": {
                "TotalNumberOfTasks": 5088,
                "NumberOfTasksSucceeded": 5088,
                "NumberOfTasksFailed": 0,
            },
        }
        if failure:
            desc["FailureReasons"] = [failure]
        with (
            patch.object(completion, "SYNC_JOB_TABLE", "jobs"),
            patch.object(completion, "ACCOUNT_ID", "111122223333"),
            patch.object(completion, "INTAKE_PREFIX", "m2-dev-sync-intake-"),
            patch.object(completion, "FAILED_SYNC_RETENTION_DAYS", 7),
            patch.object(completion.dynamodb, "Table", return_value=table),
            patch.object(completion, "_release_sync_lock"),
            patch.object(completion, "_update_sync_history"),
            patch.object(completion.sync_intake, "delete", return_value=True) as delete,
            patch.object(completion.s3control, "describe_job", return_value={"Job": desc}),
        ):
            done = completion._check_job_completion({"job_id": "job-1"})
        return done, table, delete

    def test_a_successful_sync_deletes_its_intake_function(self):
        done, table, delete = self._run("Complete")

        assert done is True
        delete.assert_called_once_with(ANY, "m2-dev-sync-intake-job1", prefix="m2-dev-sync-intake-")
        exprs = [c.kwargs.get("UpdateExpression", "") for c in table.update_item.call_args_list]
        assert any("REMOVE metadata.intake_function" in e for e in exprs)

    def test_the_intake_function_goes_as_soon_as_batch_finishes_queueing(self):
        """Batch's Complete means nothing will call it again, even while the queued
        backlog is still being processed."""
        done, _table, delete = self._run("Complete", processed=4000)

        assert done is False
        delete.assert_called_once()

    def test_an_empty_scope_deletes_it(self):
        done, _table, delete = self._run(
            "Failed",
            failure={
                "FailureCode": "InvalidManifestContent",
                "FailureReason": "Manifest generation found no keys matching the filter criteria.",
            },
        )

        assert done is True
        delete.assert_called_once()

    def test_a_failed_sync_keeps_it_with_an_expiry(self):
        done, table, delete = self._run(
            "Failed", failure={"FailureCode": "TooManyFailures", "FailureReason": "x"}
        )

        assert done is True
        delete.assert_not_called()
        kept = [
            c.kwargs
            for c in table.update_item.call_args_list
            if "metadata.intake_expires_at" in c.kwargs.get("UpdateExpression", "")
        ]
        assert kept, "the failed sync's intake function must be given an expiry"


class TestIntakeSweep:
    def test_expired_kept_intake_functions_are_deleted(self):
        from unittest.mock import patch

        from connectors.workers.sync.completion import handler as completion

        table = MagicMock()
        table.scan.return_value = {
            "Items": [
                {
                    "job_id": "old",
                    "status": "failed",
                    "metadata": {
                        "intake_function": "m2-dev-sync-intake-old",
                        "intake_expires_at": "2000-01-01T00:00:00+00:00",
                    },
                },
                {
                    "job_id": "recent",
                    "status": "failed",
                    "metadata": {
                        "intake_function": "m2-dev-sync-intake-recent",
                        "intake_expires_at": "2999-01-01T00:00:00+00:00",
                    },
                },
            ]
        }
        with (
            patch.object(completion, "SYNC_JOB_TABLE", "jobs"),
            patch.object(completion, "INTAKE_PREFIX", "m2-dev-sync-intake-"),
            patch.object(completion.dynamodb, "Table", return_value=table),
            patch.object(completion.sync_intake, "delete", return_value=True) as delete,
        ):
            swept = completion._sweep_expired_intakes()

        assert swept == 1
        delete.assert_called_once_with(ANY, "m2-dev-sync-intake-old", prefix="m2-dev-sync-intake-")


class TestCompletionMessage:
    """The engine's in-progress message ("S3 Batch job … is listing and queueing
    objects") must not outlive the sync: completing it replaces or removes it."""

    def _complete(self, **kw):
        from unittest.mock import patch

        from connectors.workers.sync.completion import handler as completion

        table = MagicMock()
        table.get_item.return_value = {"Item": {"stats": {}}}
        with (
            patch.object(completion, "_release_sync_lock"),
            patch.object(completion, "_update_sync_history"),
        ):
            assert completion._mark_completed(table, {"job_id": "job-1"}, {}, **kw)
        return table.update_item.call_args.kwargs

    def test_completing_removes_the_in_progress_message(self):
        kwargs = self._complete()
        assert "REMOVE status_message" in kwargs["UpdateExpression"]

    def test_completing_can_state_a_closing_message(self):
        kwargs = self._complete(message="No objects in scope — nothing to reconcile")
        assert "status_message = :msg" in kwargs["UpdateExpression"]
        assert "REMOVE status_message" not in kwargs["UpdateExpression"]
        assert kwargs["ExpressionAttributeValues"][":msg"].startswith("No objects in scope")

    def test_extra_errors_still_land_in_the_same_write(self):
        kwargs = self._complete(extra_errors=3)
        assert ":extra_errors" in kwargs["ExpressionAttributeValues"]
        assert "REMOVE status_message" in kwargs["UpdateExpression"]


def test_sync_history_carries_the_version_counts():
    """The history row a user reads shows what history import did."""
    from unittest.mock import MagicMock, patch

    from connectors.workers.sync.completion import handler as completion

    table = MagicMock()
    table.query.return_value = {"Items": [{"PK": "p", "SK": "SYNC#t", "sync_id": "s-1"}]}
    with (
        patch.object(completion, "CONNECTORS_TABLE", "connectors"),
        patch.object(completion.dynamodb, "Table", return_value=table),
    ):
        completion._update_sync_history(
            "t1",
            "c-1",
            "s-1",
            "completed",
            {"objects_created": 1, "versions_imported": 4, "versions_beyond_retention": 2},
        )
    stats = table.update_item.call_args.kwargs["ExpressionAttributeValues"][":stats"]
    assert (stats["versions_imported"], stats["versions_beyond_retention"]) == (4, 2)
    assert "versions_skipped" not in stats


def test_sync_history_separates_skipped_from_created():
    """Objects the sync left out show as skipped on the history row, not as created."""
    from unittest.mock import MagicMock, patch

    from connectors.workers.sync.completion import handler as completion

    table = MagicMock()
    table.query.return_value = {"Items": [{"PK": "p", "SK": "SYNC#t", "sync_id": "s-1"}]}
    with (
        patch.object(completion, "CONNECTORS_TABLE", "connectors"),
        patch.object(completion.dynamodb, "Table", return_value=table),
    ):
        completion._update_sync_history(
            "t1", "c-1", "s-1", "completed", {"objects_created": 3, "objects_skipped": 5083}
        )
    stats = table.update_item.call_args.kwargs["ExpressionAttributeValues"][":stats"]
    assert (stats["objects_created"], stats["objects_skipped"]) == (3, 5083)


class TestCompletionLogsCarryTheJobId:
    """The sync live view shows a job's log lines by filtering on its job id, so every
    line the completion monitor writes about a job must carry it, including those
    written by helpers that only know the connector (lock release, history row)."""

    @staticmethod
    def _capture():
        """Point the monitor's logger at a buffer (its handler holds the stdout it saw
        at import, so capsys does not see every line)."""
        import io

        from connectors.workers.sync.completion import handler as completion

        handler = completion.logger.registered_handler
        buf, old = io.StringIO(), handler.stream
        handler.setStream(buf)
        return buf, lambda: handler.setStream(old)

    @staticmethod
    def _lines(buf):
        import json as _json

        out = []
        for line in buf.getvalue().splitlines():
            try:
                out.append(_json.loads(line))
            except ValueError:
                continue
        return out

    def test_every_line_written_while_checking_a_job_names_it(self):
        from unittest.mock import patch

        from connectors.workers.sync.completion import handler as completion

        def _check(job):
            # Helpers that know only the connector or the function still log.
            completion.logger.error("Failed to release sync lock", extra={"connector_id": "c1"})
            completion.logger.info("Sync intake function deleted", extra={"function_name": "f"})
            return True

        buf, restore = self._capture()
        with (
            patch.object(completion, "_sweep_expired_intakes", return_value=0),
            patch.object(
                completion,
                "_check_active_jobs",
                return_value=[
                    {"job_id": "11111111-1111-4111-8111-111111111111", "connector_id": "c1"},
                    {"job_id": "22222222-2222-4222-8222-222222222222", "connector_id": "c2"},
                ],
            ),
            patch.object(completion, "_check_job_completion", side_effect=_check),
        ):
            completion.handler({}, MagicMock())
        restore()

        lines = self._lines(buf)
        per_job = [ln for ln in lines if ln.get("message") != "Completion check done"]
        assert [ln.get("job_id") for ln in per_job] == [
            "11111111-1111-4111-8111-111111111111",
            "11111111-1111-4111-8111-111111111111",
            "22222222-2222-4222-8222-222222222222",
            "22222222-2222-4222-8222-222222222222",
        ]
        (summary,) = [ln for ln in lines if ln.get("message") == "Completion check done"]
        # The summary names the jobs it checked, and no single job's id leaks onto it.
        assert summary["job_ids"] == [
            "11111111-1111-4111-8111-111111111111",
            "22222222-2222-4222-8222-222222222222",
        ]
        assert "job_id" not in summary

    def test_a_failed_job_check_does_not_leave_its_id_on_later_lines(self):
        from unittest.mock import patch

        import pytest as _pytest

        from connectors.workers.sync.completion import handler as completion

        buf, restore = self._capture()
        with (
            patch.object(completion, "_sweep_expired_intakes", return_value=0),
            patch.object(
                completion,
                "_check_active_jobs",
                return_value=[{"job_id": "11111111-1111-4111-8111-111111111111"}],
            ),
            patch.object(completion, "_check_job_completion", side_effect=RuntimeError("boom")),
            _pytest.raises(RuntimeError),
        ):
            completion.handler({}, MagicMock())
        completion.logger.info("after")
        restore()
        (after,) = [ln for ln in self._lines(buf) if ln.get("message") == "after"]
        assert "job_id" not in after

    def test_the_intake_sweep_names_the_job(self):
        from unittest.mock import patch

        from connectors.workers.sync.completion import handler as completion

        table = MagicMock()
        table.scan.return_value = {
            "Items": [
                {
                    "job_id": "33333333-3333-4333-8333-333333333333",
                    "metadata": {"intake_function": "f", "intake_expires_at": "2000-01-01"},
                }
            ]
        }
        with (
            patch.object(completion, "SYNC_JOB_TABLE", "jobs"),
            patch.object(completion.dynamodb, "Table", return_value=table),
            patch.object(completion.sync_intake, "delete", side_effect=RuntimeError("denied")),
            patch.object(completion.logger, "warning") as warn,
        ):
            completion._sweep_expired_intakes()
        assert warn.call_args.kwargs["extra"]["job_id"] == "33333333-3333-4333-8333-333333333333"
