"""Unit tests for retry_index handler."""

import json
from unittest.mock import patch

import pytest

# Pre-import so @patch can resolve the module path
import audit.workers.retry_index.handler  # noqa: F401
from audit.domain.exceptions import FgacDenialError
from audit.workers.retry_index.models import IntegrationAuditRecord


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AUDIT_TABLE_NAME", "test-audit-table")
    monkeypatch.setenv(
        "AUDIT_INDEX_RETRY_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/123/retry"
    )
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "audit")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "audit")
    monkeypatch.setenv("OPENSEARCH_ENDPOINT", "search-test.us-east-1.es.amazonaws.com")
    monkeypatch.setenv("OPENSEARCH_REGION", "us-east-1")


def _make_sqs_event(records: list[dict]) -> dict:
    return {
        "Records": [
            {
                "messageId": f"msg-{i}",
                "receiptHandle": f"handle-{i}",
                "body": json.dumps(r),
                "attributes": {},
                "messageAttributes": {},
                "md5OfBody": "",
                "eventSource": "aws:sqs",
                "eventSourceARN": "arn:aws:sqs:us-east-1:123:audit-retry",
                "awsRegion": "us-east-1",
            }
            for i, r in enumerate(records)
        ]
    }


_SAMPLE_RECORD = IntegrationAuditRecord(
    event_id="evt-1",
    tenant_id="tenant-1",
    source="media-lake.users",
    detail_type="UserCreated",
    detail={"foo": "bar"},
    timestamp="2026-01-01T00:00:00Z",
    expires_at=9999999999,
)


class TestRetryIndex:
    @patch("audit.workers.retry_index.handler.search_gateway")
    @patch("audit.workers.retry_index.handler.repositories")
    def test_retry_indexes_idempotently(self, mock_repo, mock_search, lambda_context):
        from audit.workers.retry_index.handler import handler

        mock_repo.get_audit_record.return_value = _SAMPLE_RECORD

        event = _make_sqs_event([{"event_id": "evt-1", "tenant_id": "tenant-1"}])
        handler(event, lambda_context)

        mock_search.index_audit_event.assert_called_once_with(_SAMPLE_RECORD)

    @patch("audit.workers.retry_index.handler.publish_event")
    @patch("audit.workers.retry_index.handler.search_gateway")
    @patch("audit.workers.retry_index.handler.repositories")
    def test_fgac_denial_acks_message(self, mock_repo, mock_search, mock_events, lambda_context):
        from audit.workers.retry_index.handler import handler

        mock_repo.get_audit_record.return_value = _SAMPLE_RECORD
        mock_search.index_audit_event.side_effect = FgacDenialError("403")

        event = _make_sqs_event([{"event_id": "evt-1", "tenant_id": "tenant-1"}])
        result = handler(event, lambda_context)

        # Message should be acked (no batch item failures)
        mock_events.assert_called_once()
        failures = result.get("batchItemFailures", [])
        assert len(failures) == 0


class TestRetryHonoursTheStream:
    """The indexer enqueues ``stream: "activity"`` when the activity-logs write
    failed. The retry worker used to ignore it and ALWAYS re-indexed the audit log,
    so the missing activity document was never retried and the queue looked healthy."""

    @patch("audit.workers.retry_index.handler.search_gateway")
    @patch("audit.workers.retry_index.handler.repositories")
    def test_activity_stream_reindexes_the_activity_document(
        self, mock_repo, mock_search, lambda_context
    ):
        from audit.workers.retry_index.handler import handler

        mock_repo.get_audit_record.return_value = _SAMPLE_RECORD
        event = _make_sqs_event(
            [{"event_id": "evt-1", "tenant_id": "tenant-1", "stream": "activity"}]
        )

        handler(event, lambda_context)

        mock_search.index_activity_event.assert_called_once_with(_SAMPLE_RECORD)
        mock_search.index_audit_event.assert_not_called()

    @patch("audit.workers.retry_index.handler.search_gateway")
    @patch("audit.workers.retry_index.handler.repositories")
    def test_explicit_audit_stream_and_absent_stream_both_reindex_the_audit_log(
        self, mock_repo, mock_search, lambda_context
    ):
        from audit.workers.retry_index.handler import handler

        mock_repo.get_audit_record.return_value = _SAMPLE_RECORD
        event = _make_sqs_event(
            [
                {"event_id": "evt-1", "tenant_id": "tenant-1", "stream": "audit"},
                {"event_id": "evt-1", "tenant_id": "tenant-1"},
            ]
        )

        handler(event, lambda_context)

        assert mock_search.index_audit_event.call_count == 2
        mock_search.index_activity_event.assert_not_called()

    @patch("audit.workers.retry_index.handler.search_gateway")
    @patch("audit.workers.retry_index.handler.repositories")
    def test_unknown_stream_is_a_batch_item_failure_not_a_wrong_reindex(
        self, mock_repo, mock_search, lambda_context
    ):
        from audit.workers.retry_index.handler import handler

        mock_repo.get_audit_record.return_value = _SAMPLE_RECORD
        event = _make_sqs_event(
            [
                {"event_id": "evt-1", "tenant_id": "tenant-1", "stream": "bogus"},
                {"event_id": "evt-1", "tenant_id": "tenant-1", "stream": "activity"},
            ]
        )

        result = handler(event, lambda_context)

        # Only the malformed message fails (→ DLQ); the valid one still lands.
        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == ["msg-0"]
        mock_search.index_audit_event.assert_not_called()
        mock_search.index_activity_event.assert_called_once()

    @patch("audit.workers.retry_index.handler.publish_event")
    @patch("audit.workers.retry_index.handler.search_gateway")
    @patch("audit.workers.retry_index.handler.repositories")
    def test_activity_fgac_denial_names_the_activity_scope(
        self, mock_repo, mock_search, mock_events, lambda_context
    ):
        from audit.workers.retry_index.handler import handler

        mock_repo.get_audit_record.return_value = _SAMPLE_RECORD
        mock_search.index_activity_event.side_effect = FgacDenialError("403")
        event = _make_sqs_event(
            [{"event_id": "evt-1", "tenant_id": "tenant-1", "stream": "activity"}]
        )

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []  # acked, not retried
        denial = mock_events.call_args.args[0]
        assert denial.resource_scope == "activity-event"
