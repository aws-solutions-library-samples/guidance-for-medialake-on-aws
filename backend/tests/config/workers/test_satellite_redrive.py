"""Tests for the Satellite Redrive Worker.

Redrive Lambda reads forwarding DLQ every
5 minutes and replays failed events with exponential backoff
(30s, 1m, 2m, 5m, 15m).
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_sqs_message(
    message_id: str = "msg-001",
    body: dict[str, Any] | None = None,
    receive_count: int = 1,
) -> dict[str, Any]:
    """Build a mock SQS message dict."""
    if body is None:
        body = {
            "source": "media-lake.connectors",
            "detail-type": "ObjectIngested",
            "detail": {"assetId": "a-123", "tenantId": "t-456"},
        }
    return {
        "MessageId": message_id,
        "ReceiptHandle": f"receipt-{message_id}",
        "Body": json.dumps(body),
        "Attributes": {"ApproximateReceiveCount": str(receive_count)},
    }


# ---------------------------------------------------------------------------
# Unit tests for pure functions
# ---------------------------------------------------------------------------


class TestGetBackoffDelay:
    """Test exponential backoff schedule: 30s, 60s, 120s, 300s, 900s."""

    def test_attempt_1_returns_30s(self):
        from config.workers.satellite_redrive.handler import get_backoff_delay

        assert get_backoff_delay(1) == 30

    def test_attempt_2_returns_60s(self):
        from config.workers.satellite_redrive.handler import get_backoff_delay

        assert get_backoff_delay(2) == 60

    def test_attempt_3_returns_120s(self):
        from config.workers.satellite_redrive.handler import get_backoff_delay

        assert get_backoff_delay(3) == 120

    def test_attempt_4_returns_300s(self):
        from config.workers.satellite_redrive.handler import get_backoff_delay

        assert get_backoff_delay(4) == 300

    def test_attempt_5_returns_900s(self):
        from config.workers.satellite_redrive.handler import get_backoff_delay

        assert get_backoff_delay(5) == 900

    def test_attempt_beyond_schedule_returns_last(self):
        from config.workers.satellite_redrive.handler import get_backoff_delay

        assert get_backoff_delay(10) == 900

    def test_attempt_zero_returns_first(self):
        from config.workers.satellite_redrive.handler import get_backoff_delay

        assert get_backoff_delay(0) == 30


class TestShouldDiscard:
    """Test max retry discard logic."""

    def test_within_retries_returns_false(self):
        from config.workers.satellite_redrive.handler import should_discard

        for attempt in range(1, 6):
            assert should_discard(attempt) is False

    def test_exceeds_retries_returns_true(self):
        from config.workers.satellite_redrive.handler import should_discard

        assert should_discard(6) is True
        assert should_discard(10) is True


# ---------------------------------------------------------------------------
# Integration-style tests for _process_messages
# ---------------------------------------------------------------------------


class TestProcessMessages:
    """Test the DLQ polling and replay logic."""

    @pytest.fixture(autouse=True)
    def _setup_env(self, monkeypatch):
        monkeypatch.setenv(
            "DLQ_QUEUE_URL", "https://sqs.eu-west-1.amazonaws.com/111111111111/test-dlq"
        )
        monkeypatch.setenv(
            "TARGET_BUS_ARN", "arn:aws:events:us-east-1:111111111111:event-bus/primary"
        )
        monkeypatch.setenv("ENVIRONMENT", "dev")
        monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "satellite-redrive")
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "MediaLake")
        # Reload module-level env vars
        import config.workers.satellite_redrive.handler as mod

        monkeypatch.setattr(
            mod, "DLQ_QUEUE_URL", "https://sqs.eu-west-1.amazonaws.com/111111111111/test-dlq"
        )
        monkeypatch.setattr(
            mod, "TARGET_BUS_ARN", "arn:aws:events:us-east-1:111111111111:event-bus/primary"
        )

    def test_replays_first_attempt_message(self):
        """First-receive message should be replayed and deleted."""
        from config.workers.satellite_redrive.handler import _process_messages

        sqs = MagicMock()
        events = MagicMock()

        msg = _make_sqs_message(receive_count=1)
        sqs.receive_message.side_effect = [
            {"Messages": [msg]},
            {"Messages": []},
        ]

        result = _process_messages(sqs, events)

        assert result["replayed"] == 1
        assert result["discarded"] == 0
        assert result["failed"] == 0

        # Verify event was put on the primary bus
        events.put_events.assert_called_once()
        entry = events.put_events.call_args[1]["Entries"][0]
        assert entry["Source"] == "media-lake.connectors"
        assert entry["DetailType"] == "ObjectIngested"

        # Verify message was deleted from DLQ
        sqs.delete_message.assert_called_once()

    def test_defers_message_on_subsequent_attempts(self):
        """Messages on attempt > 1 should be deferred via visibility timeout."""
        from config.workers.satellite_redrive.handler import _process_messages

        sqs = MagicMock()
        events = MagicMock()

        msg = _make_sqs_message(receive_count=2)
        sqs.receive_message.side_effect = [
            {"Messages": [msg]},
            {"Messages": []},
        ]

        result = _process_messages(sqs, events)

        assert result["replayed"] == 0
        assert result["discarded"] == 0
        assert result["failed"] == 0

        # Should change visibility timeout for backoff
        sqs.change_message_visibility.assert_called_once()
        call_kwargs = sqs.change_message_visibility.call_args[1]
        assert call_kwargs["VisibilityTimeout"] == 60  # attempt 2 → 60s

        # Should NOT replay or delete
        events.put_events.assert_not_called()
        sqs.delete_message.assert_not_called()

    def test_discards_message_exceeding_max_retries(self):
        """Messages with receive count > MAX_RETRIES should be discarded."""
        from config.workers.satellite_redrive.handler import _process_messages

        sqs = MagicMock()
        events = MagicMock()

        msg = _make_sqs_message(receive_count=6)
        sqs.receive_message.side_effect = [
            {"Messages": [msg]},
            {"Messages": []},
        ]

        result = _process_messages(sqs, events)

        assert result["replayed"] == 0
        assert result["discarded"] == 1
        assert result["failed"] == 0

        # Should delete the message (discard)
        sqs.delete_message.assert_called_once()
        # Should NOT replay
        events.put_events.assert_not_called()

    def test_handles_empty_queue(self):
        """No messages should result in zero counts."""
        from config.workers.satellite_redrive.handler import _process_messages

        sqs = MagicMock()
        events = MagicMock()
        sqs.receive_message.return_value = {"Messages": []}

        result = _process_messages(sqs, events)

        assert result == {"replayed": 0, "discarded": 0, "failed": 0}

    def test_handles_replay_failure(self):
        """Failed replay should increment failed count, not crash."""
        from config.workers.satellite_redrive.handler import _process_messages

        sqs = MagicMock()
        events = MagicMock()
        events.put_events.side_effect = Exception("EventBridge unavailable")

        msg = _make_sqs_message(receive_count=1)
        sqs.receive_message.side_effect = [
            {"Messages": [msg]},
            {"Messages": []},
        ]

        result = _process_messages(sqs, events)

        assert result["replayed"] == 0
        assert result["failed"] == 1

    def test_rejected_entry_keeps_message_in_dlq(self):
        """FailedEntryCount > 0 on an HTTP 200 must not delete the message."""
        from config.workers.satellite_redrive.handler import _process_messages

        sqs = MagicMock()
        events = MagicMock()
        events.put_events.return_value = {
            "FailedEntryCount": 1,
            "Entries": [{"ErrorCode": "InternalFailure", "ErrorMessage": "boom"}],
        }

        msg = _make_sqs_message(receive_count=1)
        sqs.receive_message.side_effect = [
            {"Messages": [msg]},
            {"Messages": []},
        ]

        result = _process_messages(sqs, events)

        assert result["replayed"] == 0
        assert result["failed"] == 1
        sqs.delete_message.assert_not_called()

    def test_replay_preserves_stored_envelope(self):
        """A re-emitted event keeps its original event_id (de-duplication key)."""
        import json as _json

        from config.workers.satellite_redrive.handler import _replay_event

        events = MagicMock()
        events.put_events.return_value = {"FailedEntryCount": 0, "Entries": []}

        _replay_event(
            events,
            {
                "source": "media-lake.connectors",
                "detail-type": "ObjectIngested",
                "detail": {"event_id": "evt-original", "tenantId": "t-1"},
            },
        )

        detail = _json.loads(events.put_events.call_args[1]["Entries"][0]["Detail"])
        assert detail["event_id"] == "evt-original"
        assert detail["tenantId"] == "t-1"
        assert "timestamp" in detail

    def test_discards_unparseable_body(self):
        """Messages with invalid JSON body should be discarded."""
        from config.workers.satellite_redrive.handler import _process_messages

        sqs = MagicMock()
        events = MagicMock()

        msg = {
            "MessageId": "msg-bad",
            "ReceiptHandle": "receipt-bad",
            "Body": "not-json{{{",
            "Attributes": {"ApproximateReceiveCount": "1"},
        }
        sqs.receive_message.side_effect = [
            {"Messages": [msg]},
            {"Messages": []},
        ]

        result = _process_messages(sqs, events)

        assert result["discarded"] == 1
        events.put_events.assert_not_called()

    def test_multiple_messages_mixed_outcomes(self):
        """Batch with mixed receive counts produces correct tallies."""
        from config.workers.satellite_redrive.handler import _process_messages

        sqs = MagicMock()
        events = MagicMock()

        messages = [
            _make_sqs_message("msg-1", receive_count=1),  # replay
            _make_sqs_message("msg-2", receive_count=3),  # defer
            _make_sqs_message("msg-3", receive_count=6),  # discard
        ]
        sqs.receive_message.side_effect = [
            {"Messages": messages},
            {"Messages": []},
        ]

        result = _process_messages(sqs, events)

        assert result["replayed"] == 1
        assert result["discarded"] == 1
        assert result["failed"] == 0


# ---------------------------------------------------------------------------
# Handler-level tests
# ---------------------------------------------------------------------------


class TestHandler:
    """Test the Lambda handler entry point."""

    @pytest.fixture(autouse=True)
    def _setup_env(self, monkeypatch):
        monkeypatch.setenv(
            "DLQ_QUEUE_URL", "https://sqs.eu-west-1.amazonaws.com/111111111111/test-dlq"
        )
        monkeypatch.setenv(
            "TARGET_BUS_ARN", "arn:aws:events:us-east-1:111111111111:event-bus/primary"
        )
        monkeypatch.setenv("ENVIRONMENT", "dev")
        monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "satellite-redrive")
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "MediaLake")
        import config.workers.satellite_redrive.handler as mod

        monkeypatch.setattr(
            mod, "DLQ_QUEUE_URL", "https://sqs.eu-west-1.amazonaws.com/111111111111/test-dlq"
        )
        monkeypatch.setattr(
            mod, "TARGET_BUS_ARN", "arn:aws:events:us-east-1:111111111111:event-bus/primary"
        )

    @patch("config.workers.satellite_redrive.handler.boto3")
    def test_handler_returns_ok_on_success(self, mock_boto3):
        from config.workers.satellite_redrive.handler import handler

        mock_sqs = MagicMock()
        mock_events = MagicMock()
        mock_boto3.client.side_effect = lambda svc: mock_sqs if svc == "sqs" else mock_events

        mock_sqs.receive_message.return_value = {"Messages": []}

        result = handler({}, MagicMock())

        assert result["status"] == "ok"

    @patch("config.workers.satellite_redrive.handler.boto3")
    def test_handler_returns_error_when_dlq_url_missing(self, mock_boto3, monkeypatch):
        import config.workers.satellite_redrive.handler as mod

        monkeypatch.setattr(mod, "DLQ_QUEUE_URL", "")

        from config.workers.satellite_redrive.handler import handler

        result = handler({}, MagicMock())

        assert result["status"] == "error"
        mock_boto3.client.assert_not_called()

    @patch("config.workers.satellite_redrive.handler.boto3")
    def test_handler_returns_error_when_target_bus_missing(self, mock_boto3, monkeypatch):
        import config.workers.satellite_redrive.handler as mod

        monkeypatch.setattr(mod, "TARGET_BUS_ARN", "")

        from config.workers.satellite_redrive.handler import handler

        result = handler({}, MagicMock())

        assert result["status"] == "error"
        mock_boto3.client.assert_not_called()
