"""Unit tests for index_audit_events logic.

Covers DynamoDB persistence (with the native-TTL ``expires_at``), the single
activity-events index write, error handling (FgacDenialError publishes the
denial and acks; OpenSearchError enqueues a retry), and the erasure stop.
"""

import json
import time
from unittest.mock import patch

import pytest

# Pre-import so @patch can resolve the module path
import audit.workers.index_audit_events.logic  # noqa: F401
from audit.domain.exceptions import FgacDenialError, OpenSearchError
from audit.workers.index_audit_events.models import IntegrationAuditRecord


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AUDIT_TABLE_NAME", "test-audit-table")
    monkeypatch.setenv("AUDIT_DYNAMO_RETENTION_DAYS", "30")
    monkeypatch.setenv(
        "AUDIT_INDEX_RETRY_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/123/retry"
    )
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("AUDIT_INGEST_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/123/ingest")


def _run(detail=None, **kwargs):
    from audit.workers.index_audit_events.logic import process_event

    args = {
        "event_id": "evt-1",
        "tenant_id": "tenant-1",
        "source": "media-lake.users",
        "detail_type": "UserCreated",
        "detail": detail if detail is not None else {"foo": "bar"},
        "timestamp": "2026-01-01T00:00:00Z",
    }
    args.update(kwargs)
    return process_event(**args)


class TestProcessEvent:
    @patch("audit.workers.index_audit_events.logic.actor_names")
    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_the_stored_and_indexed_detail_names_the_actor(self, mock_repo, mock_search, names):
        """A worker-emitted actor named by id only is named before both writes."""
        named = {"activity": {"actor": {"id": "user:u-1", "type": "user", "label": "Ann"}}}
        names.with_actor_label.return_value = named
        _run(detail={"activity": {"actor": {"id": "user:u-1", "type": "user", "label": ""}}})

        names.with_actor_label.assert_called_once()
        assert names.with_actor_label.call_args[0][0] == "tenant-1"
        record = mock_repo.put_audit_record.call_args[0][0]
        assert record.detail == named

    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_writes_the_record_and_indexes_it_once(self, mock_repo, mock_search):
        _run()

        mock_repo.put_audit_record.assert_called_once()
        record = mock_repo.put_audit_record.call_args[0][0]
        assert isinstance(record, IntegrationAuditRecord)
        assert record.event_id == "evt-1"
        assert record.tenant_id == "tenant-1"
        mock_search.index_activity_event.assert_called_once()
        assert mock_search.index_activity_event.call_args[0][0] is record

    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_expires_at_follows_the_configured_retention(self, mock_repo, mock_search):
        before = int(time.time())
        _run()
        record = mock_repo.put_audit_record.call_args[0][0]
        assert before + 30 * 86400 <= record.expires_at <= int(time.time()) + 30 * 86400

    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_an_erased_tenants_event_is_not_indexed(self, mock_repo, mock_search):
        mock_repo.put_audit_record.return_value = False
        _run()
        mock_search.index_activity_event.assert_not_called()

    @patch("audit.workers.index_audit_events.logic._sqs")
    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_os_failure_enqueues_retry_not_raises(self, mock_repo, mock_search, mock_sqs):
        mock_search.index_activity_event.side_effect = OpenSearchError("timeout")

        _run()  # should NOT raise — DynamoDB is the source of truth

        mock_sqs.send_message.assert_called_once()
        body = json.loads(mock_sqs.send_message.call_args[1]["MessageBody"])
        assert body == {"event_id": "evt-1", "tenant_id": "tenant-1"}

    @patch("audit.workers.index_audit_events.logic._sqs")
    @patch("audit.workers.index_audit_events.logic.publish_event")
    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_fgac_denial_publishes_event_and_acks(
        self, mock_repo, mock_search, mock_events, mock_sqs
    ):
        mock_search.index_activity_event.side_effect = FgacDenialError("403")

        _run()  # should NOT raise, should NOT retry (non-retryable)

        mock_events.assert_called_once()
        denial = mock_events.call_args.args[0]
        assert denial.detail_type == "FgacDenial"
        assert denial.resource_scope == "activity-event"
        mock_sqs.send_message.assert_not_called()

    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_source_region_and_account_extracted_from_detail(self, mock_repo, mock_search):
        _run(
            detail={
                "tenantId": "tenant-1",
                "sourceRegion": "eu-west-1",
                "sourceAccountId": "222222222222",
            }
        )
        record = mock_repo.put_audit_record.call_args[0][0]
        assert record.source_region == "eu-west-1"
        assert record.source_account_id == "222222222222"

    @patch("audit.workers.index_audit_events.logic.search_gateway")
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_source_fields_none_when_not_in_detail(self, mock_repo, mock_search):
        _run(detail={"tenantId": "tenant-1"})
        record = mock_repo.put_audit_record.call_args[0][0]
        assert record.source_region is None
        assert record.source_account_id is None


class TestBeginBatch:
    @patch("audit.workers.index_audit_events.logic.repositories")
    def test_delegates_to_the_repository(self, mock_repo):
        from audit.workers.index_audit_events.logic import begin_batch

        begin_batch()
        mock_repo.begin_batch.assert_called_once()
