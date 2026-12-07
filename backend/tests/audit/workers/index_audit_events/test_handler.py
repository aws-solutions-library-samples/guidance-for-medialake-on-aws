"""Unit tests for index_audit_events handler."""

import json
from unittest.mock import patch

import pytest

# Pre-import so @patch can resolve the module paths
import audit.workers.index_audit_events.handler  # noqa: F401
import audit.workers.index_audit_events.logic  # noqa: F401
from audit.domain.exceptions import OpenSearchError


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AUDIT_TABLE_NAME", "test-audit-table")
    monkeypatch.setenv("AUDIT_DYNAMO_RETENTION_DAYS", "90")
    monkeypatch.setenv("AUDIT_OS_RETENTION_DAYS", "90")
    monkeypatch.setenv(
        "AUDIT_INDEX_RETRY_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/123/retry"
    )
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "audit")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "audit")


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
                "eventSourceARN": "arn:aws:sqs:us-east-1:123:audit-ingest",
                "awsRegion": "us-east-1",
            }
            for i, r in enumerate(records)
        ]
    }


class TestBatchProcessing:
    @patch("audit.workers.index_audit_events.logic._sqs")
    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_batch_processing_with_partial_failure(
        self, mock_repo, mock_search, mock_sqs, lambda_context
    ):
        from audit.workers.index_audit_events.handler import handler

        # First record succeeds, second fails OS indexing
        call_count = [0]

        def side_effect(record):
            call_count[0] += 1
            if call_count[0] == 2:
                raise OpenSearchError("timeout")

        mock_search.index_audit_event.side_effect = side_effect

        event = _make_sqs_event(
            [
                {
                    "id": "evt-1",
                    "source": "media-lake.users",
                    "detail-type": "UserCreated",
                    "detail": {"tenant_id": "t1"},
                    "time": "2026-01-01T00:00:00Z",
                },
                {
                    "id": "evt-2",
                    "source": "media-lake.users",
                    "detail-type": "UserDeleted",
                    "detail": {"tenant_id": "t1"},
                    "time": "2026-01-01T00:00:01Z",
                },
            ]
        )

        handler(event, lambda_context)

        # Both should succeed because OpenSearchError is caught and enqueued for retry
        assert mock_repo.put_audit_record.call_count == 2

    @patch("audit.workers.index_audit_events.logic._sqs")
    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_tenant_id_extracted_from_canonical_tenant_id(
        self, mock_repo, mock_search, mock_sqs, lambda_context
    ):
        from audit.workers.index_audit_events.handler import handler

        event = _make_sqs_event(
            [
                {
                    "id": "evt-1",
                    "source": "media-lake.users",
                    "detail-type": "UserCreated",
                    "detail": {"tenant_id": "tenant-canonical"},
                    "time": "2026-01-01T00:00:00Z",
                },
            ]
        )

        handler(event, lambda_context)

        record = mock_repo.put_audit_record.call_args[0][0]
        assert record.tenant_id == "tenant-canonical"

    @patch("audit.workers.index_audit_events.logic._sqs")
    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_missing_tenant_id_fails_record(self, mock_repo, mock_search, mock_sqs, lambda_context):
        from aws_lambda_powertools.utilities.batch.exceptions import BatchProcessingError

        from audit.workers.index_audit_events.handler import handler

        event = _make_sqs_event(
            [
                {
                    "id": "evt-1",
                    "source": "media-lake.users",
                    "detail-type": "UserCreated",
                    "detail": {"someField": "value"},
                    "time": "2026-01-01T00:00:00Z",
                },
            ]
        )

        # When all records fail, BatchProcessor raises BatchProcessingError
        with pytest.raises(BatchProcessingError):
            handler(event, lambda_context)

        mock_repo.put_audit_record.assert_not_called()
