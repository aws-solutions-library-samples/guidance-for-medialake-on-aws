"""Unit tests for the ``@async_wait_handler`` decorator.

These tests exercise the full async wait lifecycle:
- taskToken extraction from SFN event
- Context validation
- WaitRegistration dataclass validation
- DynamoDB pending_jobs record writing
- Buffered completion detection and processing
- Error paths (DynamoDB failure, buffer check failure)
"""

from __future__ import annotations

import json
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from medialake_node_core.errors import NodeContractError
from node_middleware import AsyncWaitContext, WaitRegistration, async_wait_handler

from .conftest import (
    DATA_BUCKET,
    EXECUTION_ID,
    INSTANCE_ID,
    PIPELINE_ID,
    TENANT_ID,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

TASK_TOKEN = "AQC3-fake-task-token-for-testing-12345"
CORRELATION_ID = "corr-test-001"
EXECUTION_PREFIX = f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/"


@pytest.fixture()
def wait_event() -> dict[str, Any]:
    """Return a valid SFN .waitForTaskToken event."""
    return {
        "taskToken": TASK_TOKEN,
        "payload_uri": f"s3://{DATA_BUCKET}/{EXECUTION_PREFIX}nodes/{INSTANCE_ID}/input.json",
        "context": {
            "pipeline_id": PIPELINE_ID,
            "execution_id": EXECUTION_ID,
            "tenant_id": TENANT_ID,
            "instance_id": INSTANCE_ID,
            "data_bucket": DATA_BUCKET,
            "execution_prefix": EXECUTION_PREFIX,
            "correlation_id": CORRELATION_ID,
            "config": {"timeout_seconds": 3600},
        },
    }


@pytest.fixture()
def mock_s3():
    """Mock the S3 client used by the decorator."""
    mock = MagicMock()
    # Default: input.json returns a valid job_handle
    input_data = {
        "data": {
            "event_source": "aws.mediaconvert",
            "job_id": "job-12345",
        }
    }
    mock.get_object.return_value = {
        "Body": MagicMock(read=MagicMock(return_value=json.dumps(input_data).encode()))
    }
    # Default: NoSuchKey exception class for buffer check
    mock.exceptions = MagicMock()
    mock.exceptions.NoSuchKey = type("NoSuchKey", (Exception,), {})
    return mock


@pytest.fixture()
def mock_dynamodb():
    """Mock the DynamoDB client."""
    return MagicMock()


@pytest.fixture()
def mock_sfn():
    """Mock the Step Functions client."""
    return MagicMock()


def _no_buffer_s3(mock_s3: MagicMock) -> None:
    """Configure mock_s3 to raise NoSuchKey on buffer check (no buffered completion)."""

    def get_object_side_effect(Bucket, Key):
        if "completion-buffer/" in Key:
            raise mock_s3.exceptions.NoSuchKey("NoSuchKey")
        # Default: return input.json
        input_data = {
            "data": {
                "event_source": "aws.mediaconvert",
                "job_id": "job-12345",
            }
        }
        return {"Body": MagicMock(read=MagicMock(return_value=json.dumps(input_data).encode()))}

    mock_s3.get_object.side_effect = get_object_side_effect


# ---------------------------------------------------------------------------
# Test: Happy path — valid event, user function called, DynamoDB written
# ---------------------------------------------------------------------------


class TestHappyPath:
    """Test the normal lifecycle: extract token → call user → register → return."""

    def test_returns_waiting_status(
        self, wait_event: dict, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        """Valid event → user function called → returns waiting status."""
        _no_buffer_s3(mock_s3)

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(
                event_source="aws.mediaconvert",
                job_id="job-12345",
            )

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
        ):
            result = my_wait_handler(wait_event)

        assert result["status"] == "waiting"
        assert result["job_id"] == "job-12345"
        assert result["event_source"] == "aws.mediaconvert"

    def test_user_function_receives_context_and_inputs(
        self, wait_event: dict, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        """User function receives AsyncWaitContext and parsed inputs."""
        _no_buffer_s3(mock_s3)
        captured_ctx = None
        captured_inputs = None

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            nonlocal captured_ctx, captured_inputs
            captured_ctx = ctx
            captured_inputs = inputs
            return WaitRegistration(
                event_source="aws.mediaconvert",
                job_id="job-12345",
            )

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
        ):
            my_wait_handler(wait_event)

        assert captured_ctx is not None
        assert captured_ctx.task_token == TASK_TOKEN
        assert captured_ctx.tenant_id == TENANT_ID
        assert captured_ctx.pipeline_id == PIPELINE_ID
        assert captured_ctx.execution_id == EXECUTION_ID
        assert captured_ctx.instance_id == INSTANCE_ID
        assert captured_ctx.data_bucket == DATA_BUCKET
        assert captured_ctx.correlation_id == CORRELATION_ID
        assert captured_inputs == {
            "event_source": "aws.mediaconvert",
            "job_id": "job-12345",
        }

    def test_dynamodb_put_item_called(
        self, wait_event: dict, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        """DynamoDB put_item is called with the pending_jobs record."""
        _no_buffer_s3(mock_s3)

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(
                event_source="aws.mediaconvert",
                job_id="job-12345",
            )

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
        ):
            my_wait_handler(wait_event)

        mock_dynamodb.put_item.assert_called_once()


# ---------------------------------------------------------------------------
# Test: taskToken extraction
# ---------------------------------------------------------------------------


class TestTaskTokenExtraction:
    """Test taskToken extraction from the SFN event."""

    def test_missing_task_token_raises_contract_error(self, wait_event: dict) -> None:
        """Missing taskToken raises ValueError."""
        del wait_event["taskToken"]

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(event_source="x", job_id="y")

        with pytest.raises(NodeContractError, match="taskToken"):
            my_wait_handler(wait_event)

    def test_empty_task_token_raises_contract_error(self, wait_event: dict) -> None:
        """Empty taskToken raises ValueError."""
        wait_event["taskToken"] = ""

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(event_source="x", job_id="y")

        with pytest.raises(NodeContractError, match="taskToken"):
            my_wait_handler(wait_event)


# ---------------------------------------------------------------------------
# Test: Context validation
# ---------------------------------------------------------------------------


class TestContextValidation:
    """Test context block validation."""

    def test_missing_context_block_raises_contract_error(self, wait_event: dict) -> None:
        """Missing context block raises ValueError."""
        del wait_event["context"]

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(event_source="x", job_id="y")

        with pytest.raises(NodeContractError, match="context"):
            my_wait_handler(wait_event)

    @pytest.mark.parametrize(
        "missing_field",
        [
            "pipeline_id",
            "execution_id",
            "tenant_id",
            "instance_id",
            "data_bucket",
            "execution_prefix",
        ],
    )
    def test_missing_required_context_field_raises_contract_error(
        self, wait_event: dict, missing_field: str
    ) -> None:
        """Missing required context field raises NodeContractError."""
        del wait_event["context"][missing_field]

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(event_source="x", job_id="y")

        with pytest.raises(NodeContractError, match=missing_field):
            my_wait_handler(wait_event)


# ---------------------------------------------------------------------------
# Test: WaitRegistration validation
# ---------------------------------------------------------------------------


class TestWaitRegistrationValidation:
    """Test WaitRegistration dataclass validation."""

    def test_non_wait_registration_return_raises_type_error(
        self, wait_event: dict, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        """User function returning non-WaitRegistration raises TypeError."""
        _no_buffer_s3(mock_s3)

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return {"event_source": "x", "job_id": "y"}  # type: ignore[return-value]

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
            pytest.raises(TypeError, match="WaitRegistration"),
        ):
            my_wait_handler(wait_event)

    def test_empty_event_source_raises_value_error(
        self, wait_event: dict, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        """WaitRegistration with empty event_source raises ValueError."""
        _no_buffer_s3(mock_s3)

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(event_source="", job_id="job-123")

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
            pytest.raises(ValueError, match="event_source"),
        ):
            my_wait_handler(wait_event)

    def test_empty_job_id_raises_value_error(
        self, wait_event: dict, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        """WaitRegistration with empty job_id raises ValueError."""
        _no_buffer_s3(mock_s3)

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(event_source="aws.mediaconvert", job_id="")

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
            pytest.raises(ValueError, match="job_id"),
        ):
            my_wait_handler(wait_event)


# ---------------------------------------------------------------------------
# Test: DynamoDB record structure
# ---------------------------------------------------------------------------


class TestDynamoDBWrite:
    """Test that register_wait writes the correct DynamoDB item."""

    def test_correct_item_structure(
        self,
        wait_event: dict,
        mock_s3: MagicMock,
        mock_dynamodb: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Verify the DynamoDB item has correct PK, SK, GSI1PK, GSI1SK, and all fields."""
        _no_buffer_s3(mock_s3)
        monkeypatch.setenv("PENDING_JOBS_TABLE", "pending-jobs")

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(
                event_source="aws.mediaconvert",
                job_id="job-12345",
                metadata={"job_arn": "arn:aws:mediaconvert:us-east-1:123:jobs/job-12345"},
            )

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
        ):
            my_wait_handler(wait_event)

        call_kwargs = mock_dynamodb.put_item.call_args[1]
        item = call_kwargs["Item"]

        # Key structure
        assert item["PK"] == {"S": f"TENANT#{TENANT_ID}"}
        assert item["SK"] == {"S": "JOB#aws.mediaconvert#job-12345"}

        # GSI1 keys for sweeper
        assert item["GSI1PK"] == {"S": "STATUS#pending"}
        assert "N" in item["GSI1SK"]  # timeout_at as number

        # Core fields
        assert item["task_token"] == {"S": TASK_TOKEN}
        assert item["tenant_id"] == {"S": TENANT_ID}
        assert item["event_source"] == {"S": "aws.mediaconvert"}
        assert item["job_id"] == {"S": "job-12345"}
        assert item["pipeline_id"] == {"S": PIPELINE_ID}
        assert item["execution_id"] == {"S": EXECUTION_ID}
        assert item["instance_id"] == {"S": INSTANCE_ID}
        assert item["correlation_id"] == {"S": CORRELATION_ID}
        assert item["data_bucket"] == {"S": DATA_BUCKET}
        assert item["execution_prefix"] == {"S": EXECUTION_PREFIX}
        assert item["status"] == {"S": "pending"}

        # Output prefix
        expected_output_prefix = f"{EXECUTION_PREFIX}nodes/{INSTANCE_ID}/"
        assert item["output_prefix"] == {"S": expected_output_prefix}

        # Timeout
        timeout_at = int(item["timeout_at"]["N"])
        assert timeout_at > int(time.time())

        # Metadata
        assert "metadata" in item
        metadata_json = json.loads(item["metadata"]["S"])
        assert metadata_json["job_arn"] == "arn:aws:mediaconvert:us-east-1:123:jobs/job-12345"

    def test_timeout_uses_config_value(
        self, wait_event: dict, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        """Timeout is computed from config timeout_seconds."""
        _no_buffer_s3(mock_s3)
        wait_event["context"]["config"]["timeout_seconds"] = 1800

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(
                event_source="aws.mediaconvert",
                job_id="job-12345",
            )

        before = int(time.time())

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
        ):
            my_wait_handler(wait_event)

        item = mock_dynamodb.put_item.call_args[1]["Item"]
        timeout_at = int(item["timeout_at"]["N"])
        # Should be approximately now + 1800
        assert timeout_at >= before + 1800
        assert timeout_at <= before + 1800 + 5  # Allow 5s tolerance


# ---------------------------------------------------------------------------
# Test: DynamoDB failure
# ---------------------------------------------------------------------------


class TestDynamoDBFailure:
    """Test that DynamoDB write failure re-raises for Lambda retry."""

    def test_dynamodb_exception_re_raised(
        self, wait_event: dict, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        """DynamoDB put_item failure is re-raised so Lambda retries."""
        _no_buffer_s3(mock_s3)
        mock_dynamodb.put_item.side_effect = Exception("DynamoDB throttled")

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(
                event_source="aws.mediaconvert",
                job_id="job-12345",
            )

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
            pytest.raises(Exception, match="DynamoDB throttled"),
        ):
            my_wait_handler(wait_event)


# ---------------------------------------------------------------------------
# Test: Buffered completion — found
# ---------------------------------------------------------------------------


class TestBufferedCompletionFound:
    """Test that a buffered completion triggers SendTaskSuccess."""

    def test_buffered_success_calls_send_task_success(
        self,
        wait_event: dict,
        mock_s3: MagicMock,
        mock_dynamodb: MagicMock,
        mock_sfn: MagicMock,
    ) -> None:
        """Buffered completion with success status calls SendTaskSuccess."""
        buffered_event = {"status": "COMPLETE", "output": {"result": "ok"}}

        call_count = [0]

        def get_object_side_effect(Bucket, Key):
            call_count[0] += 1
            if "completion-buffer/" in Key:
                return {
                    "Body": MagicMock(
                        read=MagicMock(return_value=json.dumps(buffered_event).encode())
                    )
                }
            # input.json
            input_data = {
                "data": {
                    "event_source": "aws.mediaconvert",
                    "job_id": "job-12345",
                }
            }
            return {"Body": MagicMock(read=MagicMock(return_value=json.dumps(input_data).encode()))}

        mock_s3.get_object.side_effect = get_object_side_effect

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(
                event_source="aws.mediaconvert",
                job_id="job-12345",
            )

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
            patch("node_middleware.async_wait._get_sfn_client", return_value=mock_sfn),
        ):
            result = my_wait_handler(wait_event)

        # SendTaskSuccess should be called
        mock_sfn.send_task_success.assert_called_once()
        call_kwargs = mock_sfn.send_task_success.call_args[1]
        assert call_kwargs["taskToken"] == TASK_TOKEN

        # Still returns waiting status (Lambda returns, SFN resumes via callback)
        assert result["status"] == "waiting"

    def test_buffered_failure_calls_send_task_failure(
        self,
        wait_event: dict,
        mock_s3: MagicMock,
        mock_dynamodb: MagicMock,
        mock_sfn: MagicMock,
    ) -> None:
        """Buffered completion with failure status calls SendTaskFailure."""
        buffered_event = {"status": "ERROR", "error": "TranscodeError", "cause": "Bad codec"}

        def get_object_side_effect(Bucket, Key):
            if "completion-buffer/" in Key:
                return {
                    "Body": MagicMock(
                        read=MagicMock(return_value=json.dumps(buffered_event).encode())
                    )
                }
            input_data = {
                "data": {
                    "event_source": "aws.mediaconvert",
                    "job_id": "job-12345",
                }
            }
            return {"Body": MagicMock(read=MagicMock(return_value=json.dumps(input_data).encode()))}

        mock_s3.get_object.side_effect = get_object_side_effect

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(
                event_source="aws.mediaconvert",
                job_id="job-12345",
            )

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
            patch("node_middleware.async_wait._get_sfn_client", return_value=mock_sfn),
        ):
            my_wait_handler(wait_event)

        # SendTaskFailure should be called
        mock_sfn.send_task_failure.assert_called_once()
        call_kwargs = mock_sfn.send_task_failure.call_args[1]
        assert call_kwargs["taskToken"] == TASK_TOKEN
        assert call_kwargs["error"] == "ExternalJobFailed"

    def test_buffered_mediaconvert_error_carries_the_error_code_and_message(
        self,
        wait_event: dict,
        mock_s3: MagicMock,
        mock_dynamodb: MagicMock,
        mock_sfn: MagicMock,
    ) -> None:
        """A buffered MediaConvert ERROR event's errorCode/errorMessage reach the SFN cause."""
        buffered_event = {
            "version": "0",
            "detail-type": "MediaConvert Job State Change",
            "source": "aws.mediaconvert",
            "region": "us-east-1",
            "detail": {
                "jobId": "job-12345",
                "status": "ERROR",
                "errorCode": 1040,
                "errorMessage": "Invalid input dimensions: height 16 is below the minimum",
                "userMetadata": {},
            },
        }

        def get_object_side_effect(**kwargs):
            if "completion-buffer/" in kwargs["Key"]:
                return {
                    "Body": MagicMock(
                        read=MagicMock(return_value=json.dumps(buffered_event).encode())
                    )
                }
            input_data = {"data": {"event_source": "aws.mediaconvert", "job_id": "job-12345"}}
            return {"Body": MagicMock(read=MagicMock(return_value=json.dumps(input_data).encode()))}

        mock_s3.get_object.side_effect = get_object_side_effect

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(event_source="aws.mediaconvert", job_id="job-12345")

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
            patch("node_middleware.async_wait._get_sfn_client", return_value=mock_sfn),
        ):
            my_wait_handler(wait_event)

        mock_sfn.send_task_failure.assert_called_once()
        cause = mock_sfn.send_task_failure.call_args[1]["cause"]
        assert cause == "1040: Invalid input dimensions: height 16 is below the minimum"
        assert len(cause) <= 256

    def test_buffer_file_deleted_after_processing(
        self,
        wait_event: dict,
        mock_s3: MagicMock,
        mock_dynamodb: MagicMock,
        mock_sfn: MagicMock,
    ) -> None:
        """Buffer file is deleted from S3 after successful processing."""
        buffered_event = {"status": "COMPLETE"}

        def get_object_side_effect(Bucket, Key):
            if "completion-buffer/" in Key:
                return {
                    "Body": MagicMock(
                        read=MagicMock(return_value=json.dumps(buffered_event).encode())
                    )
                }
            input_data = {
                "data": {
                    "event_source": "aws.mediaconvert",
                    "job_id": "job-12345",
                }
            }
            return {"Body": MagicMock(read=MagicMock(return_value=json.dumps(input_data).encode()))}

        mock_s3.get_object.side_effect = get_object_side_effect

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(
                event_source="aws.mediaconvert",
                job_id="job-12345",
            )

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
            patch("node_middleware.async_wait._get_sfn_client", return_value=mock_sfn),
        ):
            my_wait_handler(wait_event)

        # delete_object should be called for the buffer file
        mock_s3.delete_object.assert_called_once()
        call_kwargs = mock_s3.delete_object.call_args[1]
        expected_key = f"completion-buffer/{TENANT_ID}/aws.mediaconvert/job-12345.json"
        assert call_kwargs["Key"] == expected_key
        assert call_kwargs["Bucket"] == DATA_BUCKET


# ---------------------------------------------------------------------------
# Test: Buffered completion — per-source status reading
# ---------------------------------------------------------------------------


class TestBufferedCompletionStatusIsSourceAware:
    """Where the terminal status lives inside the event differs by source.

    This path used to read ``detail.status`` and fall back to a literal
    ``"COMPLETE"`` default. Amazon Transcribe reports
    ``detail.TranscriptionJobStatus``, so a buffered Transcribe FAILURE matched
    neither and took the default — the execution was resumed with
    SendTaskSuccess and the pipeline carried on with no transcript while
    reporting success. A false success is silent; a false failure is loud and
    re-runnable, so an unreadable status now fails the task.
    """

    @staticmethod
    def _run(
        wait_event: dict,
        mock_s3: MagicMock,
        mock_dynamodb: MagicMock,
        mock_sfn: MagicMock,
        buffered_event: dict,
        event_source: str,
    ) -> None:
        def get_object_side_effect(Bucket, Key):
            if "completion-buffer/" in Key:
                return {
                    "Body": MagicMock(
                        read=MagicMock(return_value=json.dumps(buffered_event).encode())
                    )
                }
            input_data = {"data": {"event_source": event_source, "job_id": "job-12345"}}
            return {"Body": MagicMock(read=MagicMock(return_value=json.dumps(input_data).encode()))}

        mock_s3.get_object.side_effect = get_object_side_effect

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(event_source=event_source, job_id="job-12345")

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
            patch("node_middleware.async_wait._get_sfn_client", return_value=mock_sfn),
        ):
            my_wait_handler(wait_event)

    def test_buffered_transcribe_failure_fails_the_task(
        self,
        wait_event: dict,
        mock_s3: MagicMock,
        mock_dynamodb: MagicMock,
        mock_sfn: MagicMock,
    ) -> None:
        self._run(
            wait_event,
            mock_s3,
            mock_dynamodb,
            mock_sfn,
            {
                "source": "aws.transcribe",
                "detail": {
                    "TranscriptionJobName": "mltx.ZGVmYXVsdA.0123456789abcdef0123456789abcdef",
                    "TranscriptionJobStatus": "FAILED",
                    "FailureReason": "The media format is not valid.",
                },
            },
            "aws.transcribe",
        )

        mock_sfn.send_task_failure.assert_called_once()
        mock_sfn.send_task_success.assert_not_called()
        # The provider's own reason is carried through rather than a generic one.
        assert "media format" in mock_sfn.send_task_failure.call_args[1]["cause"]

    def test_buffered_transcribe_success_resumes_the_task(
        self,
        wait_event: dict,
        mock_s3: MagicMock,
        mock_dynamodb: MagicMock,
        mock_sfn: MagicMock,
    ) -> None:
        self._run(
            wait_event,
            mock_s3,
            mock_dynamodb,
            mock_sfn,
            {
                "source": "aws.transcribe",
                "detail": {
                    "TranscriptionJobName": "mltx.ZGVmYXVsdA.0123456789abcdef0123456789abcdef",
                    "TranscriptionJobStatus": "COMPLETED",
                },
            },
            "aws.transcribe",
        )

        mock_sfn.send_task_success.assert_called_once()
        mock_sfn.send_task_failure.assert_not_called()

    def test_unreadable_status_fails_the_task_rather_than_assuming_success(
        self,
        wait_event: dict,
        mock_s3: MagicMock,
        mock_dynamodb: MagicMock,
        mock_sfn: MagicMock,
    ) -> None:
        self._run(
            wait_event,
            mock_s3,
            mock_dynamodb,
            mock_sfn,
            {"source": "aws.transcribe", "detail": {"TranscriptionJobName": "x"}},
            "aws.transcribe",
        )

        mock_sfn.send_task_failure.assert_called_once()
        mock_sfn.send_task_success.assert_not_called()

    def test_mediaconvert_detail_status_still_read(
        self,
        wait_event: dict,
        mock_s3: MagicMock,
        mock_dynamodb: MagicMock,
        mock_sfn: MagicMock,
    ) -> None:
        """The change must not alter the source it was already correct for."""
        self._run(
            wait_event,
            mock_s3,
            mock_dynamodb,
            mock_sfn,
            {"source": "aws.mediaconvert", "detail": {"status": "ERROR", "jobId": "job-12345"}},
            "aws.mediaconvert",
        )

        mock_sfn.send_task_failure.assert_called_once()
        mock_sfn.send_task_success.assert_not_called()


# ---------------------------------------------------------------------------
# Test: Buffered completion — not found
# ---------------------------------------------------------------------------


class TestBufferedCompletionNotFound:
    """Test that no buffer → returns normally."""

    def test_no_buffer_returns_waiting(
        self, wait_event: dict, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        """No buffered completion → returns waiting without calling SFN."""
        _no_buffer_s3(mock_s3)

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(
                event_source="aws.mediaconvert",
                job_id="job-12345",
            )

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
        ):
            result = my_wait_handler(wait_event)

        assert result["status"] == "waiting"
        assert result["job_id"] == "job-12345"


# ---------------------------------------------------------------------------
# Test: Buffer check S3 error — logs warning, returns normally
# ---------------------------------------------------------------------------


class TestBufferCheckS3Error:
    """The buffer check is the ONLY reader of a buffer the router wrote
    before the pending row existed, so it must be authoritative — retry, then fail
    the registration (Lambda retries it; put_item is idempotent) rather than
    returning "waiting" on top of an unread SUCCESS payload."""

    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch):
        import node_middleware.async_wait as mod

        monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    def _handler(self):
        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            return WaitRegistration(event_source="aws.mediaconvert", job_id="job-12345")

        return my_wait_handler

    @staticmethod
    def _input_body():
        input_data = {"data": {"event_source": "aws.mediaconvert", "job_id": "job-12345"}}
        return {"Body": MagicMock(read=MagicMock(return_value=json.dumps(input_data).encode()))}

    def test_persistent_s3_error_fails_the_registration_after_retries(
        self, wait_event: dict, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        import node_middleware.async_wait as mod

        buffer_calls = []

        def get_object_side_effect(Bucket, Key):
            if "completion-buffer/" in Key:
                buffer_calls.append(Key)
                raise RuntimeError("S3 connection timeout")
            return self._input_body()

        mock_s3.get_object.side_effect = get_object_side_effect

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch("node_middleware.async_wait._get_dynamodb_client", return_value=mock_dynamodb),
            pytest.raises(RuntimeError, match="S3 connection timeout"),
        ):
            self._handler()(wait_event)

        assert len(buffer_calls) == mod._BUFFER_CHECK_ATTEMPTS

    def test_transient_s3_error_is_retried_and_the_buffer_is_then_honoured(
        self, wait_event: dict, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        """One throttle, then the SUCCESS payload: the job must complete now, not
        time out six hours later."""
        attempts = {"n": 0}
        buffered = {
            "detail-type": "MediaConvert Job State Change",
            "detail": {"status": "COMPLETE", "jobId": "job-12345", "outputGroupDetails": []},
        }

        def get_object_side_effect(Bucket, Key):
            if "completion-buffer/" in Key:
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise RuntimeError("SlowDown")
                return {
                    "Body": MagicMock(read=MagicMock(return_value=json.dumps(buffered).encode()))
                }
            return self._input_body()

        mock_s3.get_object.side_effect = get_object_side_effect
        mock_sfn = MagicMock()

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch("node_middleware.async_wait._get_dynamodb_client", return_value=mock_dynamodb),
            patch("node_middleware.async_wait._get_sfn_client", return_value=mock_sfn),
            patch("node_middleware.async_wait._process_buffered_completion") as process,
        ):
            self._handler()(wait_event)

        assert attempts["n"] == 2
        process.assert_called_once()

    def test_no_buffer_is_still_waiting(
        self, wait_event: dict, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        _no_buffer_s3(mock_s3)
        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch("node_middleware.async_wait._get_dynamodb_client", return_value=mock_dynamodb),
        ):
            result = self._handler()(wait_event)
        assert result["status"] == "waiting"


# ---------------------------------------------------------------------------
# Test: Lifecycle execution order
# ---------------------------------------------------------------------------


class TestLifecycleOrder:
    """Test that the lifecycle phases execute in the correct order."""

    def test_execution_order(
        self, wait_event: dict, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        """Phases execute in order: extract token → read input → user fn → register → buffer check."""
        _no_buffer_s3(mock_s3)
        execution_log: list[str] = []

        original_put_item = mock_dynamodb.put_item

        def tracked_put_item(**kwargs):
            execution_log.append("dynamodb_put_item")
            return original_put_item(**kwargs)

        mock_dynamodb.put_item = tracked_put_item

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            execution_log.append("user_function")
            return WaitRegistration(
                event_source="aws.mediaconvert",
                job_id="job-12345",
            )

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
        ):
            my_wait_handler(wait_event)

        # User function must be called before DynamoDB write
        assert execution_log.index("user_function") < execution_log.index("dynamodb_put_item")


# ---------------------------------------------------------------------------
# Test: wave-based input assembly — read the PRIMARY source output
# ---------------------------------------------------------------------------


class TestWaveInputSourceAssembly:
    """Under wave execution the wait node reads its PRIMARY input source's
    ``output.json`` (S3 assembly), not its own ``input.json`` — which is only
    seeded for wave-1 nodes. This is the fix that keeps the default video
    pipeline's ``wait-for-async-job`` node working after the generator dropped
    ``payload_uri`` state threading (under the wave model)."""

    def test_reads_primary_source_output_json(
        self, mock_s3: MagicMock, mock_dynamodb: MagicMock
    ) -> None:
        # Event WITHOUT payload_uri, WITH input_sources referencing the
        # upstream mediaconvert-submit node (n_submit).
        event = {
            "taskToken": TASK_TOKEN,
            "context": {
                "pipeline_id": PIPELINE_ID,
                "execution_id": EXECUTION_ID,
                "tenant_id": TENANT_ID,
                "instance_id": INSTANCE_ID,
                "data_bucket": DATA_BUCKET,
                "execution_prefix": EXECUTION_PREFIX,
                "correlation_id": CORRELATION_ID,
                "config": {"timeout_seconds": 3600},
                "input_sources": [
                    {
                        "instance_id": "n_submit",
                        "alias": "mediaconvert_submit",
                        "handle": "job_handle",
                    }
                ],
            },
        }

        def get_object_side_effect(Bucket, Key):
            if "completion-buffer/" in Key:
                raise mock_s3.exceptions.NoSuchKey("NoSuchKey")
            if f"nodes/{INSTANCE_ID}/input.json" in Key:
                # This node is NOT wave-1, so its own input.json is never
                # seeded. If the decorator wrongly read it, the job_handle
                # would be empty and the user function would raise.
                raise mock_s3.exceptions.NoSuchKey("NoSuchKey")
            if "nodes/n_submit/output.json" in Key:
                env = {"data": {"event_source": "aws.mediaconvert", "job_id": "job-upstream-999"}}
                return {"Body": MagicMock(read=MagicMock(return_value=json.dumps(env).encode()))}
            raise AssertionError(f"unexpected S3 key: {Key}")

        mock_s3.get_object.side_effect = get_object_side_effect

        captured_inputs: dict | None = None

        @async_wait_handler
        def my_wait_handler(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration:
            nonlocal captured_inputs
            captured_inputs = inputs
            return WaitRegistration(
                event_source=inputs["event_source"],
                job_id=inputs["job_id"],
            )

        with (
            patch("node_middleware.async_wait._get_s3_client", return_value=mock_s3),
            patch(
                "node_middleware.async_wait._get_dynamodb_client",
                return_value=mock_dynamodb,
            ),
        ):
            result = my_wait_handler(event)

        # The job_handle came from the upstream output.json, not own input.json.
        assert captured_inputs == {
            "event_source": "aws.mediaconvert",
            "job_id": "job-upstream-999",
        }
        assert result["status"] == "waiting"
        assert result["job_id"] == "job-upstream-999"


class TestMissingInputJsonIsNotAWarning:
    """A downstream wait node has no input.json of its own; that is normal.

    Found by post-deploy validation: every wait-node run logged "Failed to read
    input.json" at WARNING with NoSuchKey, which buried real read failures.
    """

    def test_no_such_key_is_a_missing_object(self):
        from botocore.exceptions import ClientError
        from node_middleware.async_wait import _is_missing_object

        exc = ClientError({"Error": {"Code": "NoSuchKey", "Message": "x"}}, "GetObject")
        assert _is_missing_object(exc)

    def test_access_denied_is_not(self):
        from botocore.exceptions import ClientError
        from node_middleware.async_wait import _is_missing_object

        exc = ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "GetObject")
        assert not _is_missing_object(exc)

    def test_a_corrupt_body_is_not(self):
        from node_middleware.async_wait import _is_missing_object

        assert not _is_missing_object(ValueError("Expecting value: line 1 column 1"))
