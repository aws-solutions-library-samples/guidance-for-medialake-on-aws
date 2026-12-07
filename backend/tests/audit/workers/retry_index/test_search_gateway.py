"""Unit tests for retry worker search gateway.

Tests that index_audit_event() writes to AUDIT_LOGS_WRITE_ALIAS and
index_activity_event() writes to ACTIVITY_LOGS_WRITE_ALIAS instead of
hardcoded index names.

"""

from unittest.mock import MagicMock, patch

import pytest

from audit.domain.exceptions import FgacDenialError, OpenSearchError
from audit.workers.retry_index.models import IntegrationAuditRecord

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_record(**overrides) -> IntegrationAuditRecord:
    defaults = {
        "event_id": "evt-retry-001",
        "tenant_id": "tenant-abc",
        "source": "media-lake.assets",
        "detail_type": "AssetCreated",
        "detail": {"performedBy": "user-42", "assetId": "a-99"},
        "timestamp": "2025-06-01T12:00:00Z",
        "expires_at": 1_800_000_000,
    }
    defaults.update(overrides)
    return IntegrationAuditRecord(**defaults)


# ===================================================================
# index_audit_event() — writes to audit-logs write alias
# ===================================================================


class TestRetryIndexAuditEvent:
    """Tests for retry worker index_audit_event()."""

    @patch("audit.workers.retry_index.search_gateway._get_client")
    def test_writes_to_audit_logs_write_alias(self, mock_get_client):
        """Writes to alias, not hardcoded index."""
        from audit.workers.retry_index.search_gateway import (
            AUDIT_LOGS_WRITE_ALIAS,
            index_audit_event,
        )

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        record = _make_record()

        index_audit_event(record)

        mock_client.index.assert_called_once()
        call_kwargs = mock_client.index.call_args
        assert call_kwargs[1]["index"] == AUDIT_LOGS_WRITE_ALIAS

    @patch("audit.workers.retry_index.search_gateway._get_client")
    def test_uses_event_id_as_document_id(self, mock_get_client):
        """Uses event_id as document ID."""
        from audit.workers.retry_index.search_gateway import index_audit_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        record = _make_record(event_id="retry-evt-unique")

        index_audit_event(record)

        call_kwargs = mock_client.index.call_args[1]
        assert call_kwargs["id"] == "retry-evt-unique"

    @patch("audit.workers.retry_index.search_gateway._get_client")
    def test_fgac_denial_propagates(self, mock_get_client):
        """FgacDenialError propagated."""
        from opensearchpy.exceptions import AuthorizationException

        from audit.workers.retry_index.search_gateway import index_audit_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.index.side_effect = AuthorizationException(403, "Forbidden", {})

        with pytest.raises(FgacDenialError):
            index_audit_event(_make_record())

    @patch("audit.workers.retry_index.search_gateway._get_client")
    def test_opensearch_error_propagates(self, mock_get_client):
        """OpenSearchError propagated."""
        from opensearchpy.exceptions import OpenSearchException

        from audit.workers.retry_index.search_gateway import index_audit_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.index.side_effect = OpenSearchException("connection timeout")

        with pytest.raises(OpenSearchError):
            index_audit_event(_make_record())


# ===================================================================
# index_activity_event() — writes to activity-logs write alias
# ===================================================================


class TestRetryIndexActivityEvent:
    """Tests for retry worker index_activity_event()."""

    @patch("audit.workers.retry_index.search_gateway._get_client")
    def test_writes_to_activity_logs_write_alias(self, mock_get_client):
        """Writes to activity-logs alias."""
        from audit.workers.retry_index.search_gateway import (
            ACTIVITY_LOGS_WRITE_ALIAS,
            index_activity_event,
        )

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        index_activity_event(_make_record())

        call_kwargs = mock_client.index.call_args[1]
        assert call_kwargs["index"] == ACTIVITY_LOGS_WRITE_ALIAS

    @patch("audit.workers.retry_index.search_gateway._get_client")
    def test_uses_act_prefixed_document_id(self, mock_get_client):
        """Act-{event_id} as document ID."""
        from audit.workers.retry_index.search_gateway import index_activity_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        index_activity_event(_make_record(event_id="evt-retry-xyz"))

        call_kwargs = mock_client.index.call_args[1]
        assert call_kwargs["id"] == "act-evt-retry-xyz"

    @patch("audit.workers.retry_index.search_gateway._get_client")
    def test_fgac_denial_propagates(self, mock_get_client):
        """FgacDenialError propagated from activity write."""
        from opensearchpy.exceptions import AuthorizationException

        from audit.workers.retry_index.search_gateway import index_activity_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.index.side_effect = AuthorizationException(403, "Forbidden", {})

        with pytest.raises(FgacDenialError):
            index_activity_event(_make_record())

    @patch("audit.workers.retry_index.search_gateway._get_client")
    def test_opensearch_error_propagates(self, mock_get_client):
        """OpenSearchError propagated from activity write."""
        from opensearchpy.exceptions import OpenSearchException

        from audit.workers.retry_index.search_gateway import index_activity_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.index.side_effect = OpenSearchException("cluster unavailable")

        with pytest.raises(OpenSearchError):
            index_activity_event(_make_record())


# ===================================================================
# Environment variable defaults
# ===================================================================


class TestRetryEnvVarDefaults:
    """Tests for alias name environment variable defaults."""

    def test_audit_logs_write_alias_default(self, monkeypatch):
        """Default audit-logs-write."""
        monkeypatch.delenv("AUDIT_LOGS_WRITE_ALIAS", raising=False)
        import importlib

        import audit.workers.retry_index.search_gateway as sg

        importlib.reload(sg)
        assert sg.AUDIT_LOGS_WRITE_ALIAS == "audit-logs-write"

    def test_activity_logs_write_alias_default(self, monkeypatch):
        """Default activity-logs-write."""
        monkeypatch.delenv("ACTIVITY_LOGS_WRITE_ALIAS", raising=False)
        import importlib

        import audit.workers.retry_index.search_gateway as sg

        importlib.reload(sg)
        assert sg.ACTIVITY_LOGS_WRITE_ALIAS == "activity-logs-write"

    def test_custom_audit_alias_from_env(self, monkeypatch):
        """Env var overrides default."""
        monkeypatch.setenv("AUDIT_LOGS_WRITE_ALIAS", "custom-retry-audit")
        import importlib

        import audit.workers.retry_index.search_gateway as sg

        importlib.reload(sg)
        assert sg.AUDIT_LOGS_WRITE_ALIAS == "custom-retry-audit"

    def test_custom_activity_alias_from_env(self, monkeypatch):
        """Env var overrides default."""
        monkeypatch.setenv("ACTIVITY_LOGS_WRITE_ALIAS", "custom-retry-activity")
        import importlib

        import audit.workers.retry_index.search_gateway as sg

        importlib.reload(sg)
        assert sg.ACTIVITY_LOGS_WRITE_ALIAS == "custom-retry-activity"
