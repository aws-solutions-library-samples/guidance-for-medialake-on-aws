"""Unit tests for the AsyncJobCompletionRouter handler.

Tests the _process_record() function with various scenarios including:
- Event extraction for all 5 supported sources
- Correlation validation (tenant match, status check, timeout check)
- Terminal event persistence to S3
- Success path: terminal_event.json + output.json written, SendTaskSuccess called
- Failure path: terminal_event.json + error.json written, SendTaskFailure called
- Progress event: logged but no action taken
- Early arrival: retry then buffer to S3
- Expired task token handling
- Journal events emitted

"""

from __future__ import annotations

import base64
import json
import time
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


def _make_sqs_record(event_body: dict) -> dict:
    """Create an SQS record wrapping an EventBridge event."""
    return {
        "messageId": "msg-123",
        "body": json.dumps(event_body),
    }


def _make_mediaconvert_event(
    job_id: str = "mc-job-123",
    status: str = "COMPLETE",
    tenant_id: str = "t-abc123",
) -> dict:
    """Create a MediaConvert completion EventBridge event."""
    return {
        "source": "aws.mediaconvert",
        "detail-type": "MediaConvert Job State Change",
        "detail": {
            "jobId": job_id,
            "status": status,
            "userMetadata": {"tenant_id": tenant_id},
        },
    }


def _transcribe_job_name(tenant_id: str = "t-abc123") -> str:
    """Build a Transcribe job name that carries its tenant, as the writer does.

    A real ``Transcribe Job State Change`` event's detail is only
    ``{TranscriptionJobName, TranscriptionJobStatus}`` (plus ``FailureReason`` on
    failure) — there is no ``userMetadata``, and ``StartTranscriptionJob`` has no
    UserMetadata parameter. This fixture used to invent one, which is exactly why
    the router's unfixable ``detail.userMetadata.tenant_id`` tenant path passed its
    tests while dropping every real event in production.
    """
    encoded = base64.urlsafe_b64encode(tenant_id.encode()).decode().rstrip("=")
    return f"mltx.{encoded}.0123456789abcdef0123456789abcdef"


def _make_transcribe_event(
    job_name: str | None = None,
    status: str = "COMPLETED",
    tenant_id: str = "t-abc123",
) -> dict:
    """Create a Transcribe completion EventBridge event, in its real shape."""
    return {
        "source": "aws.transcribe",
        "detail-type": "Transcribe Job State Change",
        "detail": {
            "TranscriptionJobName": job_name or _transcribe_job_name(tenant_id),
            "TranscriptionJobStatus": status,
        },
    }


def _make_rekognition_event(
    job_id: str = "rek-job-789",
    status: str = "SUCCEEDED",
    tenant_id: str = "t-abc123",
) -> dict:
    """Create a Rekognition completion EventBridge event."""
    return {
        "source": "aws.rekognition",
        "detail-type": "Rekognition Video Analysis Complete",
        "detail": {
            "jobId": job_id,
            "status": status,
            "userMetadata": {"tenant_id": tenant_id},
        },
    }


def _make_bedrock_event(
    job_id: str = "bedrock-job-101",
    status: str = "COMPLETED",
    tenant_id: str = "t-abc123",
) -> dict:
    """Create a Bedrock completion EventBridge event."""
    return {
        "source": "aws.bedrock",
        "detail-type": "Bedrock Batch Inference Complete",
        "detail": {
            "jobId": job_id,
            "status": status,
            "userMetadata": {"tenant_id": tenant_id},
        },
    }


def _make_media_lake_nodes_event(
    job_id: str = "custom-job-202",
    status: str = "completed",
    tenant_id: str = "t-abc123",
) -> dict:
    """Create a media-lake.nodes completion EventBridge event."""
    return {
        "source": "media-lake.nodes",
        "detail-type": "NodeExternalJobCompleted",
        "detail": {
            "job_id": job_id,
            "status": status,
            "tenant_id": tenant_id,
        },
    }


def _make_pending_job(
    tenant_id: str = "t-abc123",
    event_source: str = "aws.mediaconvert",
    job_id: str = "mc-job-123",
    status: str = "pending",
    timeout_at: int | None = None,
    task_token: str = "token-abc-123",
    output_prefix: str = "executions/t-abc123/pipe-1/exec-1/nodes/n_wait/",
    data_bucket: str = "test-data-bucket",
) -> dict:
    """Create a pending_jobs DynamoDB record."""
    if timeout_at is None:
        timeout_at = int(time.time()) + 3600
    return {
        "PK": f"TENANT#{tenant_id}",
        "SK": f"JOB#{event_source}#{job_id}",
        "tenant_id": tenant_id,
        "event_source": event_source,
        "job_id": job_id,
        "status": status,
        "timeout_at": timeout_at,
        "task_token": task_token,
        "output_prefix": output_prefix,
        "data_bucket": data_bucket,
        "job_metadata": json.dumps(
            {
                "request_snapshot_uri": "s3://test-data-bucket/executions/t-abc123/pipe-1/exec-1/nodes/n_submit/request_snapshot.json",
                "output_paths": {"proxy_prefix": "source-bucket/folder/inv-123/proxy/"},
            }
        ),
        "GSI1PK": "STATUS#pending",
        "GSI1SK": timeout_at,
    }


# ---------------------------------------------------------------------------
# Test class
# ---------------------------------------------------------------------------


class TestProcessRecord:
    """Tests for _process_record() function."""

    @pytest.fixture(autouse=True)
    def _setup_mocks(self):
        """Set up mocks for AWS clients and environment variables."""
        # Mock environment variables
        env_patch = patch.dict(
            "os.environ",
            {
                "PENDING_JOBS_TABLE": "test-pending-jobs",
                "DATA_BUCKET": "test-data-bucket",
            },
        )
        env_patch.start()

        # Mock the module-level AWS clients
        self.mock_dynamodb = MagicMock()
        self.mock_table = MagicMock()
        self.mock_dynamodb.Table.return_value = self.mock_table

        self.mock_s3 = MagicMock()
        self.mock_sfn = MagicMock()

        # Set up SFN exceptions
        self.mock_sfn.exceptions = MagicMock()
        self.mock_sfn.exceptions.TaskTimedOut = type("TaskTimedOut", (Exception,), {})
        self.mock_sfn.exceptions.TaskDoesNotExist = type("TaskDoesNotExist", (Exception,), {})

        with (
            patch(
                "pipelines.workers.async_job_router.handler._dynamodb",
                self.mock_dynamodb,
            ),
            patch(
                "pipelines.workers.async_job_router.handler._s3_client",
                self.mock_s3,
            ),
            patch(
                "pipelines.workers.async_job_router.handler._sfn_client",
                self.mock_sfn,
            ),
            patch(
                "pipelines.workers.async_job_router.handler._PENDING_JOBS_TABLE",
                "test-pending-jobs",
            ),
            patch(
                "pipelines.workers.async_job_router.handler._DATA_BUCKET",
                "test-data-bucket",
            ),
            patch(
                "pipelines.workers.async_job_router.handler.time.sleep",
            ),
        ):
            yield

        env_patch.stop()

    def _import_process_record(self):
        """Import _process_record after mocks are set up."""
        from pipelines.workers.async_job_router.handler import _process_record

        return _process_record

    # -----------------------------------------------------------------------
    # Event extraction for all 5 supported sources
    # -----------------------------------------------------------------------

    def test_extracts_mediaconvert_event(self):
        """Correctly processes a MediaConvert completion event."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event()
        pending_job = _make_pending_job()
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        # Should have called SendTaskSuccess
        self.mock_sfn.send_task_success.assert_called_once()

    def test_extracts_transcribe_event(self):
        """Correctly processes a Transcribe completion event."""
        _process_record = self._import_process_record()
        event = _make_transcribe_event()
        pending_job = _make_pending_job(
            event_source="aws.transcribe", job_id=_transcribe_job_name()
        )
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        self.mock_sfn.send_task_success.assert_called_once()

    def test_transcribe_event_for_a_foreign_job_is_skipped(self):
        """A Transcribe job this platform did not start must not be routed.

        The EventBridge rule matches every ``aws.transcribe`` event in the
        account, so jobs started elsewhere do arrive here. Without a recoverable
        tenant there is nothing to correlate, and the record must be dropped
        rather than attributed to whichever tenant happens to be looked up.
        """
        _process_record = self._import_process_record()
        event = _make_transcribe_event(job_name="someone-elses-job")
        self.mock_table.get_item.return_value = {"Item": _make_pending_job()}

        _process_record(_make_sqs_record(event))

        self.mock_sfn.send_task_success.assert_not_called()
        self.mock_sfn.send_task_failure.assert_not_called()

    def test_extracts_rekognition_event(self):
        """Correctly processes a Rekognition completion event."""
        _process_record = self._import_process_record()
        event = _make_rekognition_event()
        pending_job = _make_pending_job(event_source="aws.rekognition", job_id="rek-job-789")
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        self.mock_sfn.send_task_success.assert_called_once()

    def test_extracts_bedrock_event(self):
        """Correctly processes a Bedrock completion event."""
        _process_record = self._import_process_record()
        event = _make_bedrock_event()
        pending_job = _make_pending_job(event_source="aws.bedrock", job_id="bedrock-job-101")
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        self.mock_sfn.send_task_success.assert_called_once()

    def test_extracts_media_lake_nodes_event(self):
        """Correctly processes a media-lake.nodes completion event."""
        _process_record = self._import_process_record()
        event = _make_media_lake_nodes_event()
        pending_job = _make_pending_job(event_source="media-lake.nodes", job_id="custom-job-202")
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        self.mock_sfn.send_task_success.assert_called_once()

    # -----------------------------------------------------------------------
    # Correlation validation
    # -----------------------------------------------------------------------

    def test_tenant_mismatch_skips_processing(self):
        """When tenant_id from event doesn't match pending_job, processing is skipped."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event(tenant_id="t-different")
        pending_job = _make_pending_job(tenant_id="t-abc123")
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        # Should NOT call SendTaskSuccess or SendTaskFailure
        self.mock_sfn.send_task_success.assert_not_called()
        self.mock_sfn.send_task_failure.assert_not_called()

    def test_already_completed_status_skips_processing(self):
        """When pending_job status is 'completed', processing is skipped."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event()
        pending_job = _make_pending_job(status="completed")
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        self.mock_sfn.send_task_success.assert_not_called()
        self.mock_sfn.send_task_failure.assert_not_called()

    def test_expired_job_skips_processing(self):
        """When pending_job timeout_at is in the past, processing is skipped."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event()
        past_time = int(time.time()) - 3600
        pending_job = _make_pending_job(timeout_at=past_time)
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        self.mock_sfn.send_task_success.assert_not_called()
        self.mock_sfn.send_task_failure.assert_not_called()

    # -----------------------------------------------------------------------
    # Terminal event persistence to S3
    # -----------------------------------------------------------------------

    def test_terminal_event_written_before_callback(self):
        """terminal_event.json is written to S3 before SendTaskSuccess."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event()
        pending_job = _make_pending_job()
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        # Verify S3 put_object was called (terminal_event.json + output.json)
        put_calls = self.mock_s3.put_object.call_args_list
        assert len(put_calls) >= 2

        # First call should be terminal_event.json
        first_call_key = put_calls[0][1]["Key"]
        assert "terminal_event.json" in first_call_key

    # -----------------------------------------------------------------------
    # Success path
    # -----------------------------------------------------------------------

    def test_success_path_writes_terminal_event_and_output(self):
        """On success: terminal_event.json + output.json written, SendTaskSuccess called."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event(status="COMPLETE")
        pending_job = _make_pending_job()
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        # Verify S3 writes
        put_calls = self.mock_s3.put_object.call_args_list
        keys_written = [call[1]["Key"] for call in put_calls]
        assert any("terminal_event.json" in k for k in keys_written)
        assert any("output.json" in k for k in keys_written)

        # Verify SendTaskSuccess called
        self.mock_sfn.send_task_success.assert_called_once()
        call_kwargs = self.mock_sfn.send_task_success.call_args[1]
        assert call_kwargs["taskToken"] == "token-abc-123"
        output = json.loads(call_kwargs["output"])
        assert output["status"] == "completed"
        assert "payload_uri" in output

    def test_success_path_updates_status_to_completed(self):
        """On success: pending_jobs status is updated to 'completed'."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event(status="COMPLETE")
        pending_job = _make_pending_job()
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        # Verify update_item was called
        self.mock_table.update_item.assert_called_once()
        update_kwargs = self.mock_table.update_item.call_args[1]
        assert ":status" in update_kwargs["ExpressionAttributeValues"]
        assert update_kwargs["ExpressionAttributeValues"][":status"] == "completed"

    def test_success_path_deletes_pending_job(self):
        """On success: pending_jobs record is deleted."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event(status="COMPLETE")
        pending_job = _make_pending_job()
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        # Verify delete_item was called
        self.mock_table.delete_item.assert_called_once()

    # -----------------------------------------------------------------------
    # Failure path
    # -----------------------------------------------------------------------

    def test_failure_path_writes_terminal_event_and_error(self):
        """On failure: terminal_event.json + error.json written, SendTaskFailure called."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event(status="ERROR")
        pending_job = _make_pending_job()
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        # Verify S3 writes
        put_calls = self.mock_s3.put_object.call_args_list
        keys_written = [call[1]["Key"] for call in put_calls]
        assert any("terminal_event.json" in k for k in keys_written)
        assert any("error.json" in k for k in keys_written)

        # Verify SendTaskFailure called
        self.mock_sfn.send_task_failure.assert_called_once()
        call_kwargs = self.mock_sfn.send_task_failure.call_args[1]
        assert call_kwargs["taskToken"] == "token-abc-123"
        assert call_kwargs["error"] == "ExternalJobFailed"
        assert "ERROR" in call_kwargs["cause"]

    def test_failure_path_updates_status_to_failed(self):
        """On failure: pending_jobs status is updated to 'failed'."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event(status="ERROR")
        pending_job = _make_pending_job()
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        self.mock_table.update_item.assert_called_once()
        update_kwargs = self.mock_table.update_item.call_args[1]
        assert update_kwargs["ExpressionAttributeValues"][":status"] == "failed"

    def test_failure_path_deletes_pending_job(self):
        """On failure: pending_jobs record is deleted."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event(status="ERROR")
        pending_job = _make_pending_job()
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        self.mock_table.delete_item.assert_called_once()

    # -----------------------------------------------------------------------
    # Progress event
    # -----------------------------------------------------------------------

    def test_progress_event_skipped(self):
        """Progress events (non-terminal) are logged but no action taken."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event(status="PROGRESSING")

        record = _make_sqs_record(event)
        _process_record(record)

        # Should NOT look up pending job or call SFN
        self.mock_table.get_item.assert_not_called()
        self.mock_sfn.send_task_success.assert_not_called()
        self.mock_sfn.send_task_failure.assert_not_called()

    # -----------------------------------------------------------------------
    # Early arrival: retry then buffer to S3
    # -----------------------------------------------------------------------

    def test_early_arrival_buffers_to_s3(self):
        """When no pending_jobs record found after retries, event is buffered to S3."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event()
        # Return no item on all attempts
        self.mock_table.get_item.return_value = {}

        record = _make_sqs_record(event)
        _process_record(record)

        # 1 initial + 3 retries, then ONE strongly consistent re-check after the
        # buffer write (the write-then-read handshake with the wait node).
        assert self.mock_table.get_item.call_count == 5
        final = self.mock_table.get_item.call_args_list[-1]
        assert final.kwargs.get("ConsistentRead") is True

        # Should have written to completion buffer
        self.mock_s3.put_object.assert_called_once()
        call_kwargs = self.mock_s3.put_object.call_args[1]
        assert "completion-buffer/" in call_kwargs["Key"]
        assert "t-abc123" in call_kwargs["Key"]
        assert "aws.mediaconvert" in call_kwargs["Key"]
        assert "mc-job-123" in call_kwargs["Key"]

        # Should NOT call SFN
        self.mock_sfn.send_task_success.assert_not_called()
        self.mock_sfn.send_task_failure.assert_not_called()

    def test_early_arrival_found_on_retry(self):
        """When pending_jobs record found on retry, normal processing continues."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event()
        pending_job = _make_pending_job()

        # First call returns nothing, second returns the item
        self.mock_table.get_item.side_effect = [
            {},  # First attempt
            {"Item": pending_job},  # Second attempt (first retry)
        ]

        record = _make_sqs_record(event)
        _process_record(record)

        # Should have called SendTaskSuccess
        self.mock_sfn.send_task_success.assert_called_once()

    def test_record_written_during_buffer_write_is_recovered(self):
        """The wait node registered between the last retry and the buffer write.

        Its own buffer check then ran before the buffer existed and found
        nothing; without the post-buffer re-check the step parks until timeout
        with the job long finished (observed on a 5-second MediaConvert job).
        """
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event()
        pending_job = _make_pending_job()
        # 4 misses (initial + 3 retries), then the record is there on the
        # consistent re-check that follows the buffer write.
        self.mock_table.get_item.side_effect = [{}, {}, {}, {}, {"Item": pending_job}]

        _process_record(_make_sqs_record(event))

        self.mock_s3.put_object.assert_called()  # buffered first...
        self.mock_sfn.send_task_success.assert_called_once()  # ...then redeemed anyway

    # -----------------------------------------------------------------------
    # Expired task token handling
    # -----------------------------------------------------------------------

    def test_expired_task_token_deletes_record(self):
        """When SendTaskSuccess raises TaskTimedOut, stale record is deleted."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event()
        pending_job = _make_pending_job()
        self.mock_table.get_item.return_value = {"Item": pending_job}

        # SendTaskSuccess raises TaskTimedOut
        self.mock_sfn.send_task_success.side_effect = self.mock_sfn.exceptions.TaskTimedOut(
            "Token expired"
        )

        record = _make_sqs_record(event)
        _process_record(record)

        # Should delete the stale record
        self.mock_table.delete_item.assert_called_once()
        # Should NOT update status (since we're just cleaning up)
        self.mock_table.update_item.assert_not_called()

    def test_task_does_not_exist_deletes_record(self):
        """When SendTaskSuccess raises TaskDoesNotExist, stale record is deleted."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event()
        pending_job = _make_pending_job()
        self.mock_table.get_item.return_value = {"Item": pending_job}

        # SendTaskSuccess raises TaskDoesNotExist
        self.mock_sfn.send_task_success.side_effect = self.mock_sfn.exceptions.TaskDoesNotExist(
            "Task gone"
        )

        record = _make_sqs_record(event)
        _process_record(record)

        # Should delete the stale record
        self.mock_table.delete_item.assert_called_once()
        self.mock_table.update_item.assert_not_called()

    # -----------------------------------------------------------------------
    # Edge cases
    # -----------------------------------------------------------------------

    def test_missing_job_id_returns_early(self):
        """When job_id cannot be extracted, processing stops early."""
        _process_record = self._import_process_record()
        event = {
            "source": "aws.mediaconvert",
            "detail": {"otherField": "value", "userMetadata": {"tenant_id": "t-abc"}},
        }

        record = _make_sqs_record(event)
        _process_record(record)

        self.mock_table.get_item.assert_not_called()
        self.mock_sfn.send_task_success.assert_not_called()

    def test_missing_tenant_id_returns_early(self):
        """When tenant_id cannot be extracted, processing stops early."""
        _process_record = self._import_process_record()
        event = {
            "source": "aws.mediaconvert",
            "detail": {"jobId": "mc-123", "status": "COMPLETE"},
        }

        record = _make_sqs_record(event)
        _process_record(record)

        self.mock_table.get_item.assert_not_called()
        self.mock_sfn.send_task_success.assert_not_called()

    def test_canceled_mediaconvert_job_triggers_failure_path(self):
        """CANCELED status for MediaConvert triggers the failure path."""
        _process_record = self._import_process_record()
        event = _make_mediaconvert_event(status="CANCELED")
        pending_job = _make_pending_job()
        self.mock_table.get_item.return_value = {"Item": pending_job}

        record = _make_sqs_record(event)
        _process_record(record)

        self.mock_sfn.send_task_failure.assert_called_once()
        self.mock_sfn.send_task_success.assert_not_called()


class TestHandler:
    """Tests for the top-level handler() function."""

    @pytest.fixture(autouse=True)
    def _setup_mocks(self):
        """Set up mocks for the handler."""
        env_patch = patch.dict(
            "os.environ",
            {
                "PENDING_JOBS_TABLE": "test-pending-jobs",
                "DATA_BUCKET": "test-data-bucket",
                "POWERTOOLS_SERVICE_NAME": "async-job-router",
                "POWERTOOLS_METRICS_NAMESPACE": "MediaLake",
            },
        )
        env_patch.start()

        self.mock_dynamodb = MagicMock()
        self.mock_table = MagicMock()
        self.mock_dynamodb.Table.return_value = self.mock_table

        self.mock_s3 = MagicMock()
        self.mock_sfn = MagicMock()

        self.mock_sfn.exceptions = MagicMock()
        self.mock_sfn.exceptions.TaskTimedOut = type("TaskTimedOut", (Exception,), {})
        self.mock_sfn.exceptions.TaskDoesNotExist = type("TaskDoesNotExist", (Exception,), {})

        with (
            patch(
                "pipelines.workers.async_job_router.handler._dynamodb",
                self.mock_dynamodb,
            ),
            patch(
                "pipelines.workers.async_job_router.handler._s3_client",
                self.mock_s3,
            ),
            patch(
                "pipelines.workers.async_job_router.handler._sfn_client",
                self.mock_sfn,
            ),
            patch(
                "pipelines.workers.async_job_router.handler._PENDING_JOBS_TABLE",
                "test-pending-jobs",
            ),
            patch(
                "pipelines.workers.async_job_router.handler._DATA_BUCKET",
                "test-data-bucket",
            ),
            patch(
                "pipelines.workers.async_job_router.handler.time.sleep",
            ),
        ):
            yield

        env_patch.stop()

    def test_batch_processing_returns_no_failures_on_success(self):
        """Handler returns empty batchItemFailures when all records succeed."""

        # Progress event — simplest case that succeeds
        event = _make_mediaconvert_event(status="PROGRESSING")
        sqs_event = {
            "Records": [_make_sqs_record(event)],
        }

        from pipelines.workers.async_job_router.handler import handler

        result = handler(sqs_event, MagicMock())
        assert result["batchItemFailures"] == []

    def test_batch_processing_reports_failures(self):
        """Handler reports failed records in batchItemFailures."""
        # Make get_item raise an exception to simulate a failure
        self.mock_table.get_item.side_effect = Exception("DynamoDB error")

        event = _make_mediaconvert_event(status="COMPLETE")
        sqs_event = {
            "Records": [
                {
                    "messageId": "msg-fail-1",
                    "body": json.dumps(event),
                },
            ],
        }

        from pipelines.workers.async_job_router.handler import handler

        result = handler(sqs_event, MagicMock())
        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-fail-1"


class TestTheProvidersOwnReasonReachesTheCause:
    """A failed external job must say WHY, not just that it failed.

    Six consecutive pipeline runs died at the align stage and were mis-attributed to the
    aligner for several of them, because the only thing surfaced was

        External job media-lake.models/<id> failed with status: failed

    while the real reason — a signing-time rejection caused by a poisoned SDK clock offset —
    sat in the Models Service's own log. The transcribe path already showed its reason because
    it polls and reads the job record; this path publishes through EventBridge and dropped it.

    Three publishers use three shapes and this reads all of them. The Models Service one is the
    reason the bug existed: it sends `error` as an OBJECT, so any string-shaped read found
    nothing.
    """

    def test_the_models_services_object_shaped_error_is_read(self):
        from pipelines.workers.async_job_router.handler import _reason_from_detail

        reason = _reason_from_detail(
            {
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": (
                        "Invoking the inference function for 'internal/wav2vec2-align-en-onnx' "
                        "failed: Signature not yet current"
                    ),
                }
            }
        )

        assert "INTERNAL_ERROR" in reason
        assert "Signature not yet current" in reason

    def test_a_string_shaped_error_is_read(self):
        from pipelines.workers.async_job_router.handler import _reason_from_detail

        assert _reason_from_detail({"error": "child pipeline aborted"}) == "child pipeline aborted"

    def test_transcribes_own_key_is_read(self):
        """`FailureReason` is Amazon Transcribe's spelling, already honoured elsewhere."""
        from pipelines.workers.async_job_router.handler import _reason_from_detail

        assert _reason_from_detail({"FailureReason": "unsupported media format"}) == (
            "unsupported media format"
        )

    def test_nothing_to_say_stays_empty(self):
        """So the caller keeps its generic cause instead of appending a dangling separator."""
        from pipelines.workers.async_job_router.handler import _reason_from_detail

        assert _reason_from_detail({}) == ""
        assert _reason_from_detail({"error": {}}) == ""
        assert _reason_from_detail({"error": "   "}) == ""
        assert _reason_from_detail("not a dict") == ""

    def test_the_reason_is_appended_to_the_error_output(self):
        from pipelines.workers.async_job_router.handler import _build_error_output

        output = _build_error_output(
            {"event_source": "media-lake.models", "job_id": "job-1"},
            {
                "detail": {
                    "error": {"code": "INTERNAL_ERROR", "message": "Signature not yet current"}
                }
            },
            "failed",
            "s3://bucket/terminal_event.json",
        )

        assert output["error"] == "ExternalJobFailed"
        assert "failed with status: failed" in output["cause"], "the generic part should remain"
        assert "Signature not yet current" in output["cause"], "the reason must be there too"


# A MediaConvert "Job State Change" event for status ERROR, as EventBridge delivers it.
# The reason lives in detail.errorCode / detail.errorMessage, a fourth shape.
MEDIACONVERT_ERROR_EVENT = {
    "version": "0",
    "id": "c4b9d1f2-8f67-4b55-9a27-0d3e1b8f3a11",
    "detail-type": "MediaConvert Job State Change",
    "source": "aws.mediaconvert",
    "account": "123456789012",
    "time": "2026-11-08T05:02:48Z",
    "region": "us-east-1",
    "resources": ["arn:aws:mediaconvert:us-east-1:123456789012:jobs/1794102401676-akm6tq"],
    "detail": {
        "timestamp": 1794102405000,
        "accountId": "123456789012",
        "queue": "arn:aws:mediaconvert:us-east-1:123456789012:queues/Default",
        "jobId": "1794102401676-akm6tq",
        "status": "ERROR",
        "errorCode": 1010,
        "errorMessage": "Unsupported codec in input file: [FFV1]",
        "userMetadata": {},
    },
}


class TestMediaConvertErrorReason:
    """MediaConvert's ERROR event carries errorCode + errorMessage; the cause must show both."""

    def test_mediaconverts_error_code_and_message_are_read(self):
        from pipelines.workers.async_job_router.handler import _reason_from_detail

        assert _reason_from_detail(MEDIACONVERT_ERROR_EVENT["detail"]) == (
            "1010: Unsupported codec in input file: [FFV1]"
        )

    def test_a_message_without_a_code_is_still_read(self):
        from pipelines.workers.async_job_router.handler import _reason_from_detail

        assert _reason_from_detail({"errorMessage": "Invalid input dimensions"}) == (
            "Invalid input dimensions"
        )

    def test_the_mediaconvert_reason_reaches_the_cause_within_the_sfn_cap(self):
        from pipelines.workers.async_job_router.handler import _build_error_output

        output = _build_error_output(
            {"event_source": "aws.mediaconvert", "job_id": "1794102401676-akm6tq"},
            MEDIACONVERT_ERROR_EVENT,
            "ERROR",
            "s3://bucket/terminal_event.json",
        )

        assert "failed with status: ERROR" in output["cause"]
        capped = output["cause"][:256]
        assert "1010" in capped
        assert "Unsupported codec in input file: [FFV1]" in capped
