"""Property-based tests for the Stale Job Sweeper.

**Sweeper timeout safety** — For any pending job record whose
timeout_at is greater than the current epoch time, the Stale_Job_Sweeper SHALL
NOT call SendTaskFailure for that job.

**Sweeper fails stale jobs** — For any pending job record whose
timeout_at is less than the current epoch time and whose status is "pending",
the Stale_Job_Sweeper SHALL call SendTaskFailure with error="AsyncJobTimeout".

"""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

from hypothesis import given, settings
from hypothesis import strategies as st

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Tenant IDs: "t-" + alphanumeric, 5-20 chars
tenant_id_strategy = st.builds(
    lambda s: f"t-{s}",
    st.text(
        alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"),
        min_size=3,
        max_size=18,
    ),
)

# Event sources: sampled from known supported sources
event_source_strategy = st.sampled_from(
    [
        "aws.mediaconvert",
        "aws.transcribe",
        "aws.rekognition",
        "aws.bedrock",
        "media-lake.nodes",
    ]
)

# Job IDs: alphanumeric + hyphens, 5-40 chars
job_id_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-"),
    min_size=5,
    max_size=40,
)

# Task tokens: alphanumeric, 20-100 chars
task_token_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"),
    min_size=20,
    max_size=100,
)

# Timeout offsets: positive seconds in the future (1 to 86400)
future_offset_strategy = st.integers(min_value=1, max_value=86400)

# Timeout offsets: negative seconds in the past (-86400 to -1)
past_offset_strategy = st.integers(min_value=-86400, max_value=-1)


def _wire_table(mock_table, *jobs: dict) -> None:
    """Wire the GSI1 query to return full records.

    ``pending_jobs`` GSI1 projects ``ProjectionType.ALL``, so the index query
    carries every attribute the sweeper reads and it never touches the base
    table. It was once ``KEYS_ONLY``, which returns only PK/SK/GSI1PK/GSI1SK
    and made the sweeper raise ``KeyError`` on every job.
    """
    mock_table.query.return_value = {"Items": list(jobs)}


def _wire_sfn(mock_sfn) -> None:
    """Give the SFN mock real exception classes (the handler catches by type)."""
    for name in ("TaskTimedOut", "TaskDoesNotExist", "InvalidToken"):
        setattr(mock_sfn.exceptions, name, type(name, (Exception,), {}))


def _build_pending_job(
    tenant_id: str,
    event_source: str,
    job_id: str,
    task_token: str,
    timeout_at: int,
) -> dict:
    """Build a pending job DynamoDB item for testing."""
    return {
        "PK": f"TENANT#{tenant_id}",
        "SK": f"JOB#{event_source}#{job_id}",
        "tenant_id": tenant_id,
        "event_source": event_source,
        "job_id": job_id,
        "task_token": task_token,
        "status": "pending",
        "timeout_at": timeout_at,
        "output_prefix": f"executions/{tenant_id}/pipe-1/exec-1/nodes/n_wait/",
        "data_bucket": "test-data-bucket",
        "GSI1PK": "STATUS#pending",
        "GSI1SK": timeout_at,
    }


# ---------------------------------------------------------------------------
# Sweeper timeout safety
# ---------------------------------------------------------------------------


class TestProperty14SweeperTimeoutSafety:
    """Sweeper timeout safety.


    For any pending job record whose timeout_at is greater than the current
    epoch time, the Stale_Job_Sweeper SHALL NOT call SendTaskFailure for that job.
    """

    @settings(max_examples=100, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
        future_offset=future_offset_strategy,
    )
    def test_active_jobs_never_failed(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        task_token: str,
        future_offset: int,
    ):
        """Jobs with timeout_at > now are never failed via SendTaskFailure."""
        now = 1700000000  # Fixed epoch for deterministic testing
        timeout_at = now + future_offset  # Always in the future

        job = _build_pending_job(tenant_id, event_source, job_id, task_token, timeout_at)

        mock_dynamodb = MagicMock()
        mock_table = MagicMock()
        mock_dynamodb.Table.return_value = mock_table
        _wire_table(mock_table, job)

        mock_sfn = MagicMock()
        _wire_sfn(mock_sfn)

        with (
            patch(
                "pipelines.workers.stale_job_sweeper.handler._dynamodb",
                mock_dynamodb,
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler._sfn_client",
                mock_sfn,
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler._PENDING_JOBS_TABLE",
                "test-pending-jobs",
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler.time.time",
                return_value=now,
            ),
        ):
            from pipelines.workers.stale_job_sweeper.handler import handler

            result = handler({"source": "aws.events"}, MagicMock())

        # SendTaskFailure must NOT be called for active jobs
        mock_sfn.send_task_failure.assert_not_called()
        # SendTaskHeartbeat SHOULD be called
        mock_sfn.send_task_heartbeat.assert_called_once_with(taskToken=task_token)
        assert result["heartbeats_sent"] == 1
        assert result["stale_jobs_failed"] == 0

    @settings(max_examples=50, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
    )
    def test_job_at_exact_boundary_not_failed_when_future(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        task_token: str,
    ):
        """A job whose timeout_at is exactly 1 second in the future is not failed."""
        now = 1700000000  # Fixed epoch for deterministic testing
        timeout_at = now + 1  # 1 second in the future

        job = _build_pending_job(tenant_id, event_source, job_id, task_token, timeout_at)

        mock_dynamodb = MagicMock()
        mock_table = MagicMock()
        mock_dynamodb.Table.return_value = mock_table
        _wire_table(mock_table, job)

        mock_sfn = MagicMock()
        _wire_sfn(mock_sfn)

        with (
            patch(
                "pipelines.workers.stale_job_sweeper.handler._dynamodb",
                mock_dynamodb,
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler._sfn_client",
                mock_sfn,
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler._PENDING_JOBS_TABLE",
                "test-pending-jobs",
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler.time.time",
                return_value=now,
            ),
        ):
            from pipelines.workers.stale_job_sweeper.handler import handler

            result = handler({"source": "aws.events"}, MagicMock())  # noqa: F841

        mock_sfn.send_task_failure.assert_not_called()


# ---------------------------------------------------------------------------
# Sweeper fails stale jobs
# ---------------------------------------------------------------------------


class TestProperty15SweeperFailsStaleJobs:
    """Sweeper fails stale jobs.


    For any pending job record whose timeout_at is less than the current epoch
    time and whose status is "pending", the Stale_Job_Sweeper SHALL call
    SendTaskFailure with error="AsyncJobTimeout".
    """

    @settings(max_examples=100, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
        past_offset=past_offset_strategy,
    )
    def test_stale_jobs_always_failed(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        task_token: str,
        past_offset: int,
    ):
        """Jobs with timeout_at < now and status=pending are always failed."""
        now = int(time.time())
        timeout_at = now + past_offset  # Always in the past

        job = _build_pending_job(tenant_id, event_source, job_id, task_token, timeout_at)

        mock_dynamodb = MagicMock()
        mock_table = MagicMock()
        mock_dynamodb.Table.return_value = mock_table
        _wire_table(mock_table, job)
        # Conditional update succeeds (status was pending)
        mock_table.update_item.return_value = {}

        mock_sfn = MagicMock()
        _wire_sfn(mock_sfn)

        # Mock the ConditionalCheckFailedException so it's never raised
        mock_client = MagicMock()
        mock_client.exceptions.ConditionalCheckFailedException = type(
            "ConditionalCheckFailedException", (Exception,), {}
        )
        mock_dynamodb.meta.client = mock_client

        with (
            patch(
                "pipelines.workers.stale_job_sweeper.handler._dynamodb",
                mock_dynamodb,
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler._sfn_client",
                mock_sfn,
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler._PENDING_JOBS_TABLE",
                "test-pending-jobs",
            ),
        ):
            from pipelines.workers.stale_job_sweeper.handler import handler

            result = handler({"source": "aws.events"}, MagicMock())

        # SendTaskFailure MUST be called with error="AsyncJobTimeout"
        mock_sfn.send_task_failure.assert_called_once()
        call_kwargs = mock_sfn.send_task_failure.call_args[1]
        assert call_kwargs["taskToken"] == task_token
        assert call_kwargs["error"] == "AsyncJobTimeout"
        assert event_source in call_kwargs["cause"]
        assert job_id in call_kwargs["cause"]

        # SendTaskHeartbeat must NOT be called for stale jobs
        mock_sfn.send_task_heartbeat.assert_not_called()
        assert result["stale_jobs_failed"] == 1
        assert result["heartbeats_sent"] == 0

    @settings(max_examples=50, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
        past_offset=past_offset_strategy,
    )
    def test_stale_job_record_deleted_after_failure(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        task_token: str,
        past_offset: int,
    ):
        """After SendTaskFailure, the pending job record is deleted."""
        now = int(time.time())
        timeout_at = now + past_offset

        job = _build_pending_job(tenant_id, event_source, job_id, task_token, timeout_at)

        mock_dynamodb = MagicMock()
        mock_table = MagicMock()
        mock_dynamodb.Table.return_value = mock_table
        _wire_table(mock_table, job)
        mock_table.update_item.return_value = {}

        mock_sfn = MagicMock()
        _wire_sfn(mock_sfn)

        mock_client = MagicMock()
        mock_client.exceptions.ConditionalCheckFailedException = type(
            "ConditionalCheckFailedException", (Exception,), {}
        )
        mock_dynamodb.meta.client = mock_client

        with (
            patch(
                "pipelines.workers.stale_job_sweeper.handler._dynamodb",
                mock_dynamodb,
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler._sfn_client",
                mock_sfn,
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler._PENDING_JOBS_TABLE",
                "test-pending-jobs",
            ),
        ):
            from pipelines.workers.stale_job_sweeper.handler import handler

            handler({"source": "aws.events"}, MagicMock())

        # Record should be deleted
        mock_table.delete_item.assert_called_once_with(
            Key={"PK": f"TENANT#{tenant_id}", "SK": f"JOB#{event_source}#{job_id}"}
        )

    @settings(max_examples=50, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        event_source=event_source_strategy,
        job_id=job_id_strategy,
        task_token=task_token_strategy,
    )
    def test_stale_job_at_exact_now_is_failed(
        self,
        tenant_id: str,
        event_source: str,
        job_id: str,
        task_token: str,
    ):
        """A job whose timeout_at equals now (boundary) is treated as stale."""
        now = int(time.time())
        timeout_at = now  # Exactly at boundary (timeout_at <= now)

        job = _build_pending_job(tenant_id, event_source, job_id, task_token, timeout_at)

        mock_dynamodb = MagicMock()
        mock_table = MagicMock()
        mock_dynamodb.Table.return_value = mock_table
        _wire_table(mock_table, job)
        mock_table.update_item.return_value = {}

        mock_sfn = MagicMock()
        _wire_sfn(mock_sfn)

        mock_client = MagicMock()
        mock_client.exceptions.ConditionalCheckFailedException = type(
            "ConditionalCheckFailedException", (Exception,), {}
        )
        mock_dynamodb.meta.client = mock_client

        with (
            patch(
                "pipelines.workers.stale_job_sweeper.handler._dynamodb",
                mock_dynamodb,
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler._sfn_client",
                mock_sfn,
            ),
            patch(
                "pipelines.workers.stale_job_sweeper.handler._PENDING_JOBS_TABLE",
                "test-pending-jobs",
            ),
        ):
            from pipelines.workers.stale_job_sweeper.handler import handler

            result = handler({"source": "aws.events"}, MagicMock())

        # timeout_at == now means timeout_at <= now, so it should be failed
        mock_sfn.send_task_failure.assert_called_once()
        assert result["stale_jobs_failed"] == 1
