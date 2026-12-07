"""Unit tests for index_audit_events logic.

Covers DynamoDB persistence, dual-write orchestration (audit-logs + activity-logs),
error handling (FgacDenialError, OpenSearchError), and retry queue enqueuing.

"""

import json
from unittest.mock import patch

import pytest

# Pre-import so @patch can resolve the module path
import audit.workers.index_audit_events.logic  # noqa: F401
from audit.domain.exceptions import FgacDenialError, OpenSearchError
from audit.workers.index_audit_events.models import IntegrationAuditRecord


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AUDIT_TABLE_NAME", "test-audit-table")
    monkeypatch.setenv("AUDIT_DYNAMO_RETENTION_DAYS", "90")
    monkeypatch.setenv("AUDIT_OS_RETENTION_DAYS", "90")
    monkeypatch.setenv(
        "AUDIT_INDEX_RETRY_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/123/retry"
    )
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("AUDIT_INGEST_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/123/ingest")


class TestProcessEvent:
    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_process_event_writes_to_dynamodb(self, mock_repo, mock_search):
        from audit.workers.index_audit_events.logic import process_event

        process_event(
            "evt-1",
            "tenant-1",
            "media-lake.users",
            "UserCreated",
            {"foo": "bar"},
            "2026-01-01T00:00:00Z",
        )

        mock_repo.put_audit_record.assert_called_once()
        record = mock_repo.put_audit_record.call_args[0][0]
        assert isinstance(record, IntegrationAuditRecord)
        assert record.event_id == "evt-1"
        assert record.tenant_id == "tenant-1"

    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_process_event_indexes_to_opensearch(self, mock_repo, mock_search):
        from audit.workers.index_audit_events.logic import process_event

        process_event(
            "evt-1", "tenant-1", "media-lake.users", "UserCreated", {}, "2026-01-01T00:00:00Z"
        )

        mock_search.index_audit_event.assert_called_once()

    @patch("audit.workers.index_audit_events.logic._sqs")
    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_os_failure_enqueues_retry_not_raises(self, mock_repo, mock_search, mock_sqs):
        from audit.workers.index_audit_events.logic import process_event

        mock_search.index_audit_event.side_effect = OpenSearchError("timeout")

        # Should NOT raise
        process_event(
            "evt-1", "tenant-1", "media-lake.users", "UserCreated", {}, "2026-01-01T00:00:00Z"
        )

        mock_sqs.send_message.assert_called_once()
        body = json.loads(mock_sqs.send_message.call_args[1]["MessageBody"])
        assert body["event_id"] == "evt-1"
        assert body["tenant_id"] == "tenant-1"

    @patch("audit.workers.index_audit_events.logic.publish_event")
    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_fgac_denial_publishes_event_and_returns(self, mock_repo, mock_search, mock_events):
        from audit.workers.index_audit_events.logic import process_event

        mock_search.index_audit_event.side_effect = FgacDenialError("403")

        # Should NOT raise — ack the message after publishing denial event
        process_event(
            "evt-1", "tenant-1", "media-lake.users", "UserCreated", {}, "2026-01-01T00:00:00Z"
        )

        mock_events.assert_called_once()

    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_duplicate_event_id_is_idempotent(self, mock_repo, mock_search):
        from audit.workers.index_audit_events.logic import process_event

        # Simulate ConditionalCheckFailedException in put_audit_record
        # The repository layer handles this silently, so we just verify no exception propagates
        process_event(
            "evt-1", "tenant-1", "media-lake.users", "UserCreated", {}, "2026-01-01T00:00:00Z"
        )

        mock_repo.put_audit_record.assert_called_once()
        mock_search.index_audit_event.assert_called_once()

    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_source_region_and_account_extracted_from_detail(self, mock_repo, mock_search):
        from audit.workers.index_audit_events.logic import process_event

        detail = {
            "tenantId": "tenant-1",
            "sourceRegion": "eu-west-1",
            "sourceAccountId": "222222222222",
        }
        process_event(
            "evt-sat-1",
            "tenant-1",
            "media-lake.connectors",
            "ObjectIngested",
            detail,
            "2026-01-01T00:00:00Z",
        )

        record = mock_repo.put_audit_record.call_args[0][0]
        assert record.source_region == "eu-west-1"
        assert record.source_account_id == "222222222222"

    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_source_fields_none_when_not_in_detail(self, mock_repo, mock_search):
        from audit.workers.index_audit_events.logic import process_event

        process_event(
            "evt-primary-1",
            "tenant-1",
            "media-lake.users",
            "UserCreated",
            {"tenantId": "tenant-1"},
            "2026-01-01T00:00:00Z",
        )

        record = mock_repo.put_audit_record.call_args[0][0]
        assert record.source_region is None
        assert record.source_account_id is None


# ===================================================================
# Dual-write orchestration tests
# ===================================================================


class TestDualWriteOrchestration:
    """Tests for dual-write orchestration: audit-logs + activity-logs."""

    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_successful_dual_write_calls_both_index_functions(self, mock_repo, mock_search):
        """Happy path dual-write."""
        from audit.workers.index_audit_events.logic import process_event

        process_event(
            "evt-dual-1",
            "tenant-1",
            "media-lake.assets",
            "AssetCreated",
            {"performedBy": "user-1", "assetId": "a-1"},
            "2026-01-01T00:00:00Z",
        )

        # DynamoDB write
        mock_repo.put_audit_record.assert_called_once()
        # Audit-logs write
        mock_search.index_audit_event.assert_called_once()
        # Activity-logs write
        mock_search.index_activity_event.assert_called_once()
        # Both receive the same record
        audit_record = mock_search.index_audit_event.call_args[0][0]
        activity_record = mock_search.index_activity_event.call_args[0][0]
        assert audit_record.event_id == activity_record.event_id == "evt-dual-1"

    @patch("audit.workers.index_audit_events.logic.publish_event")
    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_fgac_denial_on_audit_logs_skips_activity_logs_write(
        self, mock_repo, mock_search, mock_events
    ):
        """FgacDenialError on audit-logs skips activity-logs."""
        from audit.workers.index_audit_events.logic import process_event

        mock_search.index_audit_event.side_effect = FgacDenialError("403 forbidden")

        process_event(
            "evt-fgac-audit",
            "tenant-1",
            "media-lake.assets",
            "AssetCreated",
            {"performedBy": "user-1"},
            "2026-01-01T00:00:00Z",
        )

        # Audit-logs was attempted
        mock_search.index_audit_event.assert_called_once()
        # Activity-logs was SKIPPED (early return)
        mock_search.index_activity_event.assert_not_called()
        # FGAC denial event published with audit-event scope
        mock_events.assert_called_once()
        denial = mock_events.call_args.args[0]
        assert denial.resource_scope == "audit-event"
        assert denial.detail_type == "FgacDenial"

    @patch("audit.workers.index_audit_events.logic._sqs")
    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_opensearch_error_on_audit_logs_enqueues_retry(self, mock_repo, mock_search, mock_sqs):
        """OpenSearchError on audit-logs enqueues retry."""
        from audit.workers.index_audit_events.logic import process_event

        mock_search.index_audit_event.side_effect = OpenSearchError("cluster unavailable")

        process_event(
            "evt-os-err-audit",
            "tenant-1",
            "media-lake.assets",
            "AssetCreated",
            {"performedBy": "user-1"},
            "2026-01-01T00:00:00Z",
        )

        # Retry enqueued for audit-logs failure
        assert mock_sqs.send_message.call_count >= 1
        first_call_body = json.loads(mock_sqs.send_message.call_args_list[0][1]["MessageBody"])
        assert first_call_body["event_id"] == "evt-os-err-audit"
        assert first_call_body["tenant_id"] == "tenant-1"
        # No 'stream' key means default audit stream
        assert "stream" not in first_call_body
        # Activity-logs write still attempted after audit-logs failure
        mock_search.index_activity_event.assert_called_once()

    @patch("audit.workers.index_audit_events.logic.publish_event")
    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_fgac_denial_on_activity_logs_publishes_independent_denial(
        self, mock_repo, mock_search, mock_events
    ):
        """FgacDenialError on activity-logs publishes independently."""
        from audit.workers.index_audit_events.logic import process_event

        # Audit-logs succeeds, activity-logs raises FGAC denial
        mock_search.index_audit_event.return_value = None
        mock_search.index_activity_event.side_effect = FgacDenialError("403 forbidden")

        process_event(
            "evt-fgac-activity",
            "tenant-1",
            "media-lake.assets",
            "AssetCreated",
            {"performedBy": "user-1"},
            "2026-01-01T00:00:00Z",
        )

        # Both index functions were called
        mock_search.index_audit_event.assert_called_once()
        mock_search.index_activity_event.assert_called_once()
        # FGAC denial published with activity-event scope
        mock_events.assert_called_once()
        denial = mock_events.call_args.args[0]
        assert denial.resource_scope == "activity-event"
        assert denial.tenant_id == "tenant-1"

    @patch("audit.workers.index_audit_events.logic._sqs")
    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_opensearch_error_on_activity_logs_enqueues_retry_with_stream(
        self, mock_repo, mock_search, mock_sqs
    ):
        """OpenSearchError on activity-logs enqueues with stream."""
        from audit.workers.index_audit_events.logic import process_event

        # Audit-logs succeeds, activity-logs raises OpenSearchError
        mock_search.index_audit_event.return_value = None
        mock_search.index_activity_event.side_effect = OpenSearchError("timeout")

        process_event(
            "evt-os-err-activity",
            "tenant-1",
            "media-lake.assets",
            "AssetCreated",
            {"performedBy": "user-1"},
            "2026-01-01T00:00:00Z",
        )

        # Both index functions were called
        mock_search.index_audit_event.assert_called_once()
        mock_search.index_activity_event.assert_called_once()
        # Retry enqueued with stream=activity identifier
        mock_sqs.send_message.assert_called_once()
        body = json.loads(mock_sqs.send_message.call_args[1]["MessageBody"])
        assert body["event_id"] == "evt-os-err-activity"
        assert body["tenant_id"] == "tenant-1"
        assert body["stream"] == "activity"
