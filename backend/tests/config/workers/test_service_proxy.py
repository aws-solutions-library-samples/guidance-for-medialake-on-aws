"""Unit tests for the Service Proxy Lambda handler.

Tests service routing, S3 transfer pattern, async task-token pattern,
and unsupported service handling.

"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

TRANSFER_BUCKET = "test-transfer-bucket"


@pytest.fixture(autouse=True)
def _env_vars():
    """Set required environment variables."""
    with patch.dict(
        os.environ,
        {
            "AWS_DEFAULT_REGION": "us-east-1",
            "TRANSFER_BUCKET": TRANSFER_BUCKET,
            "ASYNC_PROXY_MAX_WAIT_SECONDS": "900",
        },
    ):
        yield


@pytest.fixture()
def s3_bucket():
    """Create a mock S3 transfer bucket."""
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TRANSFER_BUCKET)
        yield s3


# ---------------------------------------------------------------------------
# S3 URI parsing
# ---------------------------------------------------------------------------


class TestS3UriParsing:
    """Tests for _parse_s3_uri helper."""

    def test_valid_uri(self):
        from config.workers.service_proxy.handler import _parse_s3_uri

        bucket, key = _parse_s3_uri("s3://my-bucket/path/to/file.json")
        assert bucket == "my-bucket"
        assert key == "path/to/file.json"

    def test_invalid_uri_no_prefix(self):
        from config.workers.service_proxy.handler import _parse_s3_uri

        with pytest.raises(ValueError, match="Invalid S3 URI"):
            _parse_s3_uri("http://my-bucket/key")

    def test_invalid_uri_no_key(self):
        from config.workers.service_proxy.handler import _parse_s3_uri

        with pytest.raises(ValueError, match="Invalid S3 URI"):
            _parse_s3_uri("s3://my-bucket/")


# ---------------------------------------------------------------------------
# S3 transfer optimization
# ---------------------------------------------------------------------------


class TestS3TransferOptimization:
    """Tests for payload size threshold and S3 transfer pattern."""

    def test_small_payload_no_transfer(self):
        """Payload <= 256 KB should not use S3 transfer."""
        from config.workers.service_proxy.handler import should_use_s3_transfer

        small_payload = {"key": "value"}
        assert should_use_s3_transfer(small_payload) is False

    def test_large_payload_uses_transfer(self):
        """Payload > 256 KB should use S3 transfer."""
        from config.workers.service_proxy.handler import should_use_s3_transfer

        # Create a payload larger than 256 KB
        large_payload = {"data": "x" * (256 * 1024 + 1)}
        assert should_use_s3_transfer(large_payload) is True

    def test_none_payload_no_transfer(self):
        """None payload should not use S3 transfer."""
        from config.workers.service_proxy.handler import should_use_s3_transfer

        assert should_use_s3_transfer(None) is False

    def test_upload_payload_to_s3(self, s3_bucket):
        """upload_payload_to_s3 should write to transfer bucket and return URI."""
        from config.workers.service_proxy.handler import upload_payload_to_s3

        payload = {"test": "data"}
        uri = upload_payload_to_s3(payload, prefix="test-input")
        assert uri.startswith(f"s3://{TRANSFER_BUCKET}/test-input/")
        assert uri.endswith(".json")

        # Verify the data was written
        from config.workers.service_proxy.handler import _parse_s3_uri

        bucket, key = _parse_s3_uri(uri)
        obj = s3_bucket.get_object(Bucket=bucket, Key=key)
        body = json.loads(obj["Body"].read().decode("utf-8"))
        assert body == payload

    def test_read_s3_input(self, s3_bucket):
        """read_s3_input should read JSON from S3 URI."""
        from config.workers.service_proxy.handler import read_s3_input

        payload = {"input": "data", "nested": {"key": 42}}
        s3_bucket.put_object(
            Bucket=TRANSFER_BUCKET,
            Key="test/input.json",
            Body=json.dumps(payload).encode("utf-8"),
        )

        result = read_s3_input(f"s3://{TRANSFER_BUCKET}/test/input.json")
        assert result == payload


# ---------------------------------------------------------------------------
# Service routing
# ---------------------------------------------------------------------------


class TestServiceRouting:
    """Tests for service validation and routing."""

    def test_unsupported_service_returns_error(self):
        """Unsupported service should return error."""
        from config.workers.service_proxy.handler import handler

        event = {"service": "unsupported_service", "operation": "do_something"}
        result = handler(event, MagicMock())
        assert result["status"] == "error"
        assert "Unsupported service" in result["error"]

    def test_missing_operation_returns_error(self):
        """Missing operation field should return error."""
        from config.workers.service_proxy.handler import handler

        event = {"service": "textract"}
        result = handler(event, MagicMock())
        assert result["status"] == "error"
        assert "operation" in result["error"].lower()

    def test_supported_services_list(self):
        """All expected services should be in SUPPORTED_SERVICES."""
        from config.workers.service_proxy.handler import SUPPORTED_SERVICES

        expected = {
            "textract",
            "rekognition",
            "comprehend",
            "transcribe",
            "translate",
            "polly",
            "mediaconvert",
            "bedrock",
        }
        assert expected == SUPPORTED_SERVICES

    def test_route_to_service_unsupported_raises(self):
        """route_to_service should raise ValueError for unsupported service."""
        from config.workers.service_proxy.handler import route_to_service

        with pytest.raises(ValueError, match="Unsupported service"):
            route_to_service("unknown", "op", {})


# ---------------------------------------------------------------------------
# Async task-token pattern
# ---------------------------------------------------------------------------


class TestAsyncTaskToken:
    """Tests for async proxy pattern with Step Functions task tokens."""

    @patch("config.workers.service_proxy.handler.route_to_service")
    @patch("config.workers.service_proxy.handler.send_task_success")
    def test_task_token_success(self, mock_success, mock_route):
        """On success with taskToken, should call SendTaskSuccess."""
        from config.workers.service_proxy.handler import handler

        mock_route.return_value = {"result": "ok"}

        event = {
            "service": "textract",
            "operation": "analyze_document",
            "payload": {"Document": {}},
            "taskToken": "test-token-123",
            "stateMachineArn": "arn:aws:states:us-east-1:111:stateMachine:test",
        }
        result = handler(event, MagicMock())

        assert result["status"] == "ok"
        assert result["async"] is True
        mock_success.assert_called_once_with("test-token-123", {"result": "ok"})

    @patch("config.workers.service_proxy.handler.route_to_service")
    @patch("config.workers.service_proxy.handler.send_task_failure")
    def test_task_token_failure(self, mock_failure, mock_route):
        """On failure with taskToken, should call SendTaskFailure."""
        from config.workers.service_proxy.handler import handler

        mock_route.side_effect = Exception("Service error")

        event = {
            "service": "textract",
            "operation": "analyze_document",
            "payload": {},
            "taskToken": "test-token-456",
        }
        result = handler(event, MagicMock())

        assert result["status"] == "error"
        assert result["async"] is True
        mock_failure.assert_called_once()
        call_args = mock_failure.call_args
        assert call_args[0][0] == "test-token-456"
        assert call_args[0][1] == "Exception"

    @patch("config.workers.service_proxy.handler.send_task_failure")
    def test_unsupported_service_with_token_sends_failure(self, mock_failure):
        """Unsupported service with taskToken should send task failure."""
        from config.workers.service_proxy.handler import handler

        event = {
            "service": "bad_service",
            "operation": "op",
            "taskToken": "token-789",
        }
        result = handler(event, MagicMock())

        assert result["status"] == "error"
        mock_failure.assert_called_once()


class TestCallbackIsolation:
    """A SendTask* error never re-labels or re-runs the proxied operation."""

    def _event(self):
        return {
            "service": "textract",
            "operation": "analyze_document",
            "payload": {"Document": {}},
            "taskToken": "test-token-123",
        }

    def _client_error(self, code: str):
        from botocore.exceptions import ClientError

        return ClientError({"Error": {"Code": code, "Message": code}}, "SendTaskSuccess")

    @patch("config.workers.service_proxy.handler.time.sleep", lambda _s: None)
    @patch("config.workers.service_proxy.handler.route_to_service")
    @patch("config.workers.service_proxy.handler.send_task_failure")
    @patch("config.workers.service_proxy.handler.send_task_success")
    def test_success_callback_error_does_not_send_failure(
        self, mock_success, mock_failure, mock_route
    ):
        """Operation succeeded; SendTaskSuccess throws → must NOT SendTaskFailure."""
        from config.workers.service_proxy.handler import handler

        mock_route.return_value = {"result": "ok"}
        mock_success.side_effect = self._client_error("ThrottlingException")

        result = handler(self._event(), MagicMock())

        # Operation outcome is still reported as ok; the operation ran exactly once.
        assert result == {"status": "ok", "async": True}
        mock_route.assert_called_once()
        mock_failure.assert_not_called()
        # Retried with backoff (1 initial + 3 retries), then gave up WITHOUT raising.
        assert mock_success.call_count == 4

    @patch("config.workers.service_proxy.handler.time.sleep", lambda _s: None)
    @patch("config.workers.service_proxy.handler.route_to_service")
    @patch("config.workers.service_proxy.handler.send_task_success")
    def test_transient_callback_error_is_retried_then_succeeds(self, mock_success, mock_route):
        from config.workers.service_proxy.handler import handler

        mock_route.return_value = {"result": "ok"}
        mock_success.side_effect = [self._client_error("ThrottlingException"), None]

        result = handler(self._event(), MagicMock())

        assert result == {"status": "ok", "async": True}
        assert mock_success.call_count == 2
        mock_route.assert_called_once()

    @patch("config.workers.service_proxy.handler.time.sleep", lambda _s: None)
    @patch("config.workers.service_proxy.handler.route_to_service")
    @patch("config.workers.service_proxy.handler.send_task_success")
    def test_stale_token_is_not_retried(self, mock_success, mock_route):
        from config.workers.service_proxy.handler import handler

        mock_route.return_value = {"result": "ok"}
        mock_success.side_effect = self._client_error("TaskTimedOut")

        result = handler(self._event(), MagicMock())

        assert result == {"status": "ok", "async": True}
        mock_success.assert_called_once()

    @patch("config.workers.service_proxy.handler.time.sleep", lambda _s: None)
    @patch("config.workers.service_proxy.handler.route_to_service")
    @patch("config.workers.service_proxy.handler.send_task_failure")
    def test_failure_callback_error_never_raises(self, mock_failure, mock_route):
        """Operation failed AND SendTaskFailure throws → handler must not raise.

        Raising would make Lambda retry the handler and re-execute the
        side-effecting proxied call.
        """
        from config.workers.service_proxy.handler import handler

        mock_route.side_effect = Exception("Service error")
        mock_failure.side_effect = self._client_error("ThrottlingException")

        result = handler(self._event(), MagicMock())

        assert result["status"] == "error"
        assert result["async"] is True
        mock_route.assert_called_once()
        assert mock_failure.call_count == 4


# ---------------------------------------------------------------------------
# S3 input reading
# ---------------------------------------------------------------------------


class TestS3InputReading:
    """Tests for reading input from S3 Transfer Bucket."""

    @patch("config.workers.service_proxy.handler.route_to_service")
    @patch("config.workers.service_proxy.handler.read_s3_input")
    def test_s3_input_read_before_routing(self, mock_read, mock_route):
        """When s3_input is provided, payload should be read from S3."""
        from config.workers.service_proxy.handler import handler

        mock_read.return_value = {"Document": {"S3Object": {"Bucket": "b", "Name": "k"}}}
        mock_route.return_value = {"Blocks": []}

        event = {
            "service": "textract",
            "operation": "analyze_document",
            "s3_input": "s3://transfer-bucket/input.json",
        }
        handler(event, MagicMock())

        mock_read.assert_called_once_with("s3://transfer-bucket/input.json")
        # route_to_service should receive the S3-loaded payload
        mock_route.assert_called_once()
        call_payload = mock_route.call_args[0][2]
        assert call_payload == {"Document": {"S3Object": {"Bucket": "b", "Name": "k"}}}

    @patch("config.workers.service_proxy.handler.route_to_service")
    @patch("config.workers.service_proxy.handler.write_s3_output")
    def test_s3_output_written(self, mock_write, mock_route):
        """When s3_output is provided, result should be written to S3."""
        from config.workers.service_proxy.handler import handler

        mock_route.return_value = {"Blocks": [{"Text": "hello"}]}

        event = {
            "service": "textract",
            "operation": "analyze_document",
            "payload": {},
            "s3_output": "s3://transfer-bucket/output.json",
        }
        result = handler(event, MagicMock())

        mock_write.assert_called_once_with(
            "s3://transfer-bucket/output.json",
            {"Blocks": [{"Text": "hello"}]},
        )
        assert result["result"] == {"s3_output": "s3://transfer-bucket/output.json"}
