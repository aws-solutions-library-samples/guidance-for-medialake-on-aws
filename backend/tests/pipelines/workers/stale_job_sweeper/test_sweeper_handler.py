"""Unit tests for the Stale Job Sweeper handler.

Tests:
- GSI1 query returns only pending jobs
- Conditional update prevents double-processing
- SendTaskFailure called for stale jobs with correct error and cause
- SendTaskHeartbeat called for active jobs
- Jobs with future timeout_at are never failed (only heartbeated)
- Journal events emitted

"""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_pending_job(
    tenant_id: str = "t-abc123",
    event_source: str = "aws.mediaconvert",
    job_id: str = "mc-job-123",
    task_token: str = "token-abc-123",
    timeout_at: int | None = None,
    status: str = "pending",
) -> dict:
    """Create a pending_jobs DynamoDB record for testing."""
    if timeout_at is None:
        timeout_at = int(time.time()) + 3600
    return {
        "PK": f"TENANT#{tenant_id}",
        "SK": f"JOB#{event_source}#{job_id}",
        "tenant_id": tenant_id,
        "event_source": event_source,
        "job_id": job_id,
        "task_token": task_token,
        "status": status,
        "timeout_at": timeout_at,
        "output_prefix": f"executions/{tenant_id}/pipe-1/exec-1/nodes/n_wait/",
        "data_bucket": "test-data-bucket",
        "GSI1PK": "STATUS#pending",
        "GSI1SK": timeout_at,
    }


# ---------------------------------------------------------------------------
# Test class
# ---------------------------------------------------------------------------


class TestSweeperHandler:
    """Tests for the stale job sweeper handler."""

    @pytest.fixture(autouse=True)
    def _setup_mocks(self):
        """Set up mocks for AWS clients and environment variables."""
        env_patch = patch.dict(
            "os.environ",
            {
                "PENDING_JOBS_TABLE": "test-pending-jobs",
                "POWERTOOLS_SERVICE_NAME": "stale-job-sweeper",
                "POWERTOOLS_METRICS_NAMESPACE": "MediaLake",
            },
        )
        env_patch.start()

        self.mock_dynamodb = MagicMock()
        self.mock_table = MagicMock()
        self.mock_dynamodb.Table.return_value = self.mock_table

        self.mock_sfn = MagicMock()
        # Real exception classes — the handler catches these by type, and a bare
        # MagicMock attribute would raise TypeError in the except clause.
        for _name in ("TaskTimedOut", "TaskDoesNotExist", "InvalidToken"):
            setattr(self.mock_sfn.exceptions, _name, type(_name, (Exception,), {}))

        # Set up ConditionalCheckFailedException
        mock_client = MagicMock()
        mock_client.exceptions.ConditionalCheckFailedException = type(
            "ConditionalCheckFailedException", (Exception,), {}
        )
        self.mock_dynamodb.meta.client = mock_client
        self.ConditionalCheckFailedException = (
            mock_client.exceptions.ConditionalCheckFailedException
        )

        with (
            patch(
                "pipelines.workers.stale_job_sweeper.handler._dynamodb",
                self.mock_dynamodb,
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler._sfn_client",
                self.mock_sfn,
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler._PENDING_JOBS_TABLE",
                "test-pending-jobs",
            ),
        ):
            yield

        env_patch.stop()

    def _import_handler(self):
        """Import handler after mocks are set up."""
        from pipelines.workers.stale_job_sweeper.handler import handler

        return handler

    def _stub_pending_jobs(self, *jobs: dict, pages: list[list[dict]] | None = None) -> None:
        """Wire the GSI1 query to return full records.

        GSI1 projects ``ProjectionType.ALL``, so the index query carries every
        attribute the sweeper reads. Pass ``pages`` to exercise pagination.
        """
        page_list = pages if pages is not None else [list(jobs)]

        responses: list[dict] = []
        for idx, page in enumerate(page_list):
            response: dict = {"Items": list(page)}
            if idx < len(page_list) - 1:
                response["LastEvaluatedKey"] = {"PK": f"page-{idx}"}
            responses.append(response)

        if len(responses) == 1:
            self.mock_table.query.return_value = responses[0]
        else:
            self.mock_table.query.side_effect = responses

    # -----------------------------------------------------------------------
    # GSI1 query returns only pending jobs
    # -----------------------------------------------------------------------

    def test_queries_gsi1_for_pending_jobs(self):
        """Handler queries GSI1 with GSI1PK='STATUS#pending'."""
        handler = self._import_handler()
        self.mock_table.query.return_value = {"Items": []}

        handler({"source": "aws.events"}, MagicMock())

        self.mock_table.query.assert_called_once()
        call_kwargs = self.mock_table.query.call_args[1]
        assert call_kwargs["IndexName"] == "GSI1"
        assert call_kwargs["KeyConditionExpression"] == "GSI1PK = :pk"
        assert call_kwargs["ExpressionAttributeValues"] == {":pk": "STATUS#pending"}

    def test_paginates_through_all_results(self):
        """Handler paginates through all GSI1 query results."""
        handler = self._import_handler()
        now = int(time.time())

        # First page returns items + LastEvaluatedKey
        self._stub_pending_jobs(
            pages=[
                [_make_pending_job(job_id="job-1", timeout_at=now + 100)],
                [_make_pending_job(job_id="job-2", timeout_at=now + 200)],
            ]
        )

        result = handler({"source": "aws.events"}, MagicMock())

        # Should have queried twice (pagination)
        assert self.mock_table.query.call_count == 2
        # Both active jobs should get heartbeats
        assert result["heartbeats_sent"] == 2

    # -----------------------------------------------------------------------
    # Conditional update prevents double-processing
    # -----------------------------------------------------------------------

    def test_conditional_update_prevents_double_processing(self):
        """When conditional update fails, job is skipped (not double-processed)."""
        handler = self._import_handler()
        now = int(time.time())
        stale_job = _make_pending_job(timeout_at=now - 100)
        self._stub_pending_jobs(stale_job)

        # Conditional update fails (another handler already processed it)
        self.mock_table.update_item.side_effect = self.ConditionalCheckFailedException(
            "Condition not met"
        )

        result = handler({"source": "aws.events"}, MagicMock())

        # SendTaskFailure should NOT be called
        self.mock_sfn.send_task_failure.assert_not_called()
        # Record should NOT be deleted
        self.mock_table.delete_item.assert_not_called()
        assert result["stale_jobs_failed"] == 0
        assert result["skipped"] == 1

    def test_conditional_update_succeeds_for_pending_status(self):
        """When conditional update succeeds, job is failed normally."""
        handler = self._import_handler()
        now = int(time.time())
        stale_job = _make_pending_job(timeout_at=now - 100)
        self._stub_pending_jobs(stale_job)
        self.mock_table.update_item.return_value = {}

        result = handler({"source": "aws.events"}, MagicMock())  # noqa: F841

        # Conditional update should set status to timed_out and remove GSI keys
        update_kwargs = self.mock_table.update_item.call_args[1]
        assert update_kwargs["ConditionExpression"] == "#status = :expected_status"
        assert update_kwargs["ExpressionAttributeValues"][":new_status"] == "timed_out"
        assert update_kwargs["ExpressionAttributeValues"][":expected_status"] == "pending"
        assert "REMOVE GSI1PK, GSI1SK" in update_kwargs["UpdateExpression"]

    # -----------------------------------------------------------------------
    # SendTaskFailure called for stale jobs with correct error and cause
    # -----------------------------------------------------------------------

    def test_send_task_failure_called_with_correct_error(self):
        """SendTaskFailure is called with error='AsyncJobTimeout'."""
        handler = self._import_handler()
        now = int(time.time())
        stale_job = _make_pending_job(
            job_id="mc-stale-456",
            event_source="aws.mediaconvert",
            task_token="stale-token-xyz",
            timeout_at=now - 600,
        )
        self._stub_pending_jobs(stale_job)
        self.mock_table.update_item.return_value = {}

        handler({"source": "aws.events"}, MagicMock())

        self.mock_sfn.send_task_failure.assert_called_once()
        call_kwargs = self.mock_sfn.send_task_failure.call_args[1]
        assert call_kwargs["taskToken"] == "stale-token-xyz"
        assert call_kwargs["error"] == "AsyncJobTimeout"
        assert "aws.mediaconvert" in call_kwargs["cause"]
        assert "mc-stale-456" in call_kwargs["cause"]

    def test_cause_message_truncated_to_256_chars(self):
        """Cause message is truncated to 256 characters (SFN limit)."""
        handler = self._import_handler()
        now = int(time.time())
        # Use a very long job_id to test truncation
        long_job_id = "x" * 300
        stale_job = _make_pending_job(job_id=long_job_id, timeout_at=now - 100)
        self._stub_pending_jobs(stale_job)
        self.mock_table.update_item.return_value = {}

        handler({"source": "aws.events"}, MagicMock())

        call_kwargs = self.mock_sfn.send_task_failure.call_args[1]
        assert len(call_kwargs["cause"]) <= 256

    # -----------------------------------------------------------------------
    # SendTaskHeartbeat called for active jobs
    # -----------------------------------------------------------------------

    def test_send_task_heartbeat_called_for_active_jobs(self):
        """SendTaskHeartbeat is called for jobs with timeout_at > now."""
        handler = self._import_handler()
        now = int(time.time())
        active_job = _make_pending_job(
            task_token="active-token-abc",
            timeout_at=now + 3600,
        )
        self._stub_pending_jobs(active_job)

        result = handler({"source": "aws.events"}, MagicMock())

        self.mock_sfn.send_task_heartbeat.assert_called_once_with(taskToken="active-token-abc")
        assert result["heartbeats_sent"] == 1

    def test_multiple_active_jobs_all_get_heartbeats(self):
        """All active jobs receive heartbeats."""
        handler = self._import_handler()
        now = int(time.time())
        jobs = [
            _make_pending_job(job_id="job-1", task_token="token-1", timeout_at=now + 100),
            _make_pending_job(job_id="job-2", task_token="token-2", timeout_at=now + 200),
            _make_pending_job(job_id="job-3", task_token="token-3", timeout_at=now + 300),
        ]
        self._stub_pending_jobs(*jobs)

        result = handler({"source": "aws.events"}, MagicMock())

        assert self.mock_sfn.send_task_heartbeat.call_count == 3
        assert result["heartbeats_sent"] == 3

    # -----------------------------------------------------------------------
    # Jobs with future timeout_at are never failed (only heartbeated)
    # -----------------------------------------------------------------------

    def test_future_timeout_never_failed(self):
        """Jobs with timeout_at in the future are never failed."""
        handler = self._import_handler()
        now = int(time.time())
        active_job = _make_pending_job(timeout_at=now + 7200)
        self._stub_pending_jobs(active_job)

        result = handler({"source": "aws.events"}, MagicMock())

        self.mock_sfn.send_task_failure.assert_not_called()
        self.mock_table.update_item.assert_not_called()
        self.mock_table.delete_item.assert_not_called()
        assert result["stale_jobs_failed"] == 0

    def test_mixed_stale_and_active_jobs(self):
        """Stale jobs are failed while active jobs get heartbeats."""
        handler = self._import_handler()
        now = int(time.time())
        stale_job = _make_pending_job(
            job_id="stale-1", task_token="stale-token", timeout_at=now - 100
        )
        active_job = _make_pending_job(
            job_id="active-1", task_token="active-token", timeout_at=now + 100
        )
        self._stub_pending_jobs(stale_job, active_job)
        self.mock_table.update_item.return_value = {}

        result = handler({"source": "aws.events"}, MagicMock())

        # Stale job should be failed
        self.mock_sfn.send_task_failure.assert_called_once()
        fail_kwargs = self.mock_sfn.send_task_failure.call_args[1]
        assert fail_kwargs["taskToken"] == "stale-token"

        # Active job should get heartbeat
        self.mock_sfn.send_task_heartbeat.assert_called_once_with(taskToken="active-token")

        assert result["stale_jobs_failed"] == 1
        assert result["heartbeats_sent"] == 1

    # -----------------------------------------------------------------------
    # Journal events emitted (via structured logging)
    # -----------------------------------------------------------------------

    def test_stale_job_emits_timed_out_event(self):
        """ASYNC_JOB_TIMED_OUT is logged for stale jobs."""
        handler = self._import_handler()
        now = int(time.time())
        stale_job = _make_pending_job(
            job_id="mc-stale-789",
            event_source="aws.mediaconvert",
            timeout_at=now - 100,
        )
        self._stub_pending_jobs(stale_job)
        self.mock_table.update_item.return_value = {}

        with patch("pipelines.workers.stale_job_sweeper.handler.logger") as mock_logger:
            handler({"source": "aws.events"}, MagicMock())

            # Check that ASYNC_JOB_TIMED_OUT was logged
            info_calls = mock_logger.info.call_args_list
            timed_out_calls = [c for c in info_calls if c[0][0] == "ASYNC_JOB_TIMED_OUT"]
            assert len(timed_out_calls) == 1
            extra = timed_out_calls[0][1]["extra"]
            assert extra["event_source"] == "aws.mediaconvert"
            assert extra["job_id"] == "mc-stale-789"

    def test_active_job_emits_heartbeat_sent_event(self):
        """ASYNC_JOB_HEARTBEAT_SENT is logged for active jobs."""
        handler = self._import_handler()
        now = int(time.time())
        active_job = _make_pending_job(
            job_id="mc-active-101",
            event_source="aws.transcribe",
            timeout_at=now + 3600,
        )
        self._stub_pending_jobs(active_job)

        with patch("pipelines.workers.stale_job_sweeper.handler.logger") as mock_logger:
            handler({"source": "aws.events"}, MagicMock())

            info_calls = mock_logger.info.call_args_list
            heartbeat_calls = [c for c in info_calls if c[0][0] == "ASYNC_JOB_HEARTBEAT_SENT"]
            assert len(heartbeat_calls) == 1
            extra = heartbeat_calls[0][1]["extra"]
            assert extra["event_source"] == "aws.transcribe"
            assert extra["job_id"] == "mc-active-101"

    # -----------------------------------------------------------------------
    # Error handling
    # -----------------------------------------------------------------------

    def test_sfn_error_counted_and_continues(self):
        """When SendTaskFailure raises an exception, error is counted and processing continues."""
        handler = self._import_handler()
        now = int(time.time())
        stale_job_1 = _make_pending_job(job_id="fail-1", task_token="token-1", timeout_at=now - 100)
        stale_job_2 = _make_pending_job(job_id="fail-2", task_token="token-2", timeout_at=now - 200)
        self._stub_pending_jobs(stale_job_1, stale_job_2)
        self.mock_table.update_item.return_value = {}

        # First call fails, second succeeds
        self.mock_sfn.send_task_failure.side_effect = [
            Exception("SFN error"),
            None,
        ]

        result = handler({"source": "aws.events"}, MagicMock())

        # First job errored, second succeeded
        assert result["errors"] == 1
        assert result["stale_jobs_failed"] == 1

    def test_dead_task_token_abandons_record(self):
        """A token the execution already abandoned is dropped, not an error."""
        handler = self._import_handler()
        now = int(time.time())
        active_job = _make_pending_job(
            tenant_id="t-dead1",
            event_source="aws.mediaconvert",
            job_id="mc-dead-1",
            timeout_at=now + 3600,
        )
        self._stub_pending_jobs(active_job)
        self.mock_sfn.send_task_heartbeat.side_effect = self.mock_sfn.exceptions.TaskTimedOut(
            "gone"
        )

        result = handler({"source": "aws.events"}, MagicMock())

        assert result["abandoned"] == 1
        assert result["errors"] == 0
        assert result["heartbeats_sent"] == 0
        self.mock_table.delete_item.assert_called_once_with(
            Key={"PK": "TENANT#t-dead1", "SK": "JOB#aws.mediaconvert#mc-dead-1"}
        )

    def test_already_resumed_job_is_skipped(self):
        """A record the router already flipped off 'pending' is left alone.

        The GSI1 read is eventually consistent, so the sweeper can see an index
        entry for a job that has since been resumed. It must not heartbeat or
        fail that job."""
        handler = self._import_handler()
        now = int(time.time())
        job = _make_pending_job(timeout_at=now - 100, status="completed")
        self._stub_pending_jobs(job)

        result = handler({"source": "aws.events"}, MagicMock())

        assert result["skipped"] == 1
        self.mock_sfn.send_task_failure.assert_not_called()
        self.mock_sfn.send_task_heartbeat.assert_not_called()

    def test_job_missing_task_token_is_skipped(self):
        """A malformed record with no task token is skipped, not an error.

        There is nothing to call SendTask* with, so the job cannot be acted on.
        It must not blow up the sweep for every other job."""
        handler = self._import_handler()
        now = int(time.time())
        job = _make_pending_job(timeout_at=now + 100)
        del job["task_token"]
        self._stub_pending_jobs(job)

        result = handler({"source": "aws.events"}, MagicMock())

        assert result["skipped"] == 1
        assert result["errors"] == 0
        self.mock_sfn.send_task_heartbeat.assert_not_called()
        self.mock_sfn.send_task_failure.assert_not_called()

    def test_heartbeat_needs_only_the_gsi1_query(self):
        """Regression guard for the 35-minute HeartbeatTimeout outage.

        GSI1 was provisioned KEYS_ONLY while the sweeper read ``task_token``
        and ``timeout_at`` off the query result, so every job raised KeyError,
        zero heartbeats were sent, and long waits died at HeartbeatSeconds.
        GSI1 now projects ALL, and this asserts the contract that makes that
        safe: everything the sweeper needs comes from the index query alone,
        with no base-table read. If the projection is ever narrowed, the
        sweeper has no fallback — so the two must stay in lockstep."""
        handler = self._import_handler()
        now = int(time.time())
        job = _make_pending_job(task_token="projected-token", timeout_at=now + 7200)
        self._stub_pending_jobs(job)

        result = handler({"source": "aws.events"}, MagicMock())

        self.mock_sfn.send_task_heartbeat.assert_called_once_with(taskToken="projected-token")
        assert result["heartbeats_sent"] == 1
        assert result["errors"] == 0
        self.mock_table.get_item.assert_not_called()

    def test_empty_query_returns_zero_counts(self):
        """When no pending jobs exist, all counts are zero."""
        handler = self._import_handler()
        self.mock_table.query.return_value = {"Items": []}

        result = handler({"source": "aws.events"}, MagicMock())

        assert result["stale_jobs_failed"] == 0
        assert result["heartbeats_sent"] == 0
        assert result["errors"] == 0
        assert result["skipped"] == 0

    def test_stale_job_record_deleted_after_failure(self):
        """After successful SendTaskFailure, the record is deleted."""
        handler = self._import_handler()
        now = int(time.time())
        stale_job = _make_pending_job(
            tenant_id="t-del123",
            event_source="aws.bedrock",
            job_id="bedrock-del-456",
            timeout_at=now - 50,
        )
        self._stub_pending_jobs(stale_job)
        self.mock_table.update_item.return_value = {}

        handler({"source": "aws.events"}, MagicMock())

        self.mock_table.delete_item.assert_called_once_with(
            Key={
                "PK": "TENANT#t-del123",
                "SK": "JOB#aws.bedrock#bedrock-del-456",
            }
        )
