"""Unit tests for infra search gateway.

Tests that index_audit_event() writes to AUDIT_LOGS_WRITE_ALIAS,
search_audit_events() queries AUDIT_LOGS_READ_ALIAS, and
delete_old_audit_events() is a no-op.

"""

from unittest.mock import MagicMock, patch

import pytest

from audit.domain.exceptions import FgacDenialError, OpenSearchError
from audit.domain.models import AuditQuery, AuditRecord

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_record(**overrides) -> AuditRecord:
    defaults = {
        "event_id": "evt-infra-001",
        "tenant_id": "tenant-abc",
        "source": "media-lake.assets",
        "detail_type": "AssetCreated",
        "detail": {"performedBy": "user-42", "assetId": "a-99"},
        "timestamp": "2025-06-01T12:00:00Z",
        "expires_at": 1_800_000_000,
    }
    defaults.update(overrides)
    return AuditRecord(**defaults)


def _make_query(**overrides) -> AuditQuery:
    defaults = {
        "tenant_id": "tenant-abc",
        "event_type": None,
        "start_time": None,
        "end_time": None,
        "cursor": None,
        "page_size": 20,
    }
    defaults.update(overrides)
    return AuditQuery(**defaults)


# ===================================================================
# index_audit_event() — writes to write alias
# ===================================================================


class TestInfraIndexAuditEvent:
    """Tests for infra index_audit_event()."""

    @patch("audit.infra.search_gateway._get_client")
    def test_writes_to_audit_logs_write_alias(self, mock_get_client):
        """Writes to write alias, not hardcoded index."""
        from audit.infra.search_gateway import (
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

    @patch("audit.infra.search_gateway._get_client")
    def test_uses_event_id_as_document_id(self, mock_get_client):
        """Uses event_id as document ID."""
        from audit.infra.search_gateway import index_audit_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        record = _make_record(event_id="infra-evt-unique")

        index_audit_event(record)

        call_kwargs = mock_client.index.call_args[1]
        assert call_kwargs["id"] == "infra-evt-unique"

    @patch("audit.infra.search_gateway._get_client")
    def test_fgac_denial_propagates(self, mock_get_client):
        """FgacDenialError propagated."""
        from opensearchpy.exceptions import AuthorizationException

        from audit.infra.search_gateway import index_audit_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.index.side_effect = AuthorizationException(403, "Forbidden", {})

        with pytest.raises(FgacDenialError):
            index_audit_event(_make_record())

    @patch("audit.infra.search_gateway._get_client")
    def test_opensearch_error_propagates(self, mock_get_client):
        """OpenSearchError propagated."""
        from opensearchpy.exceptions import OpenSearchException

        from audit.infra.search_gateway import index_audit_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.index.side_effect = OpenSearchException("connection timeout")

        with pytest.raises(OpenSearchError):
            index_audit_event(_make_record())


# ===================================================================
# search_audit_events() — queries read alias
# ===================================================================


class TestInfraSearchAuditEvents:
    """Tests for infra search_audit_events()."""

    @patch("audit.infra.search_gateway._get_client")
    def test_queries_audit_logs_read_alias(self, mock_get_client):
        """Queries read alias, not hardcoded index."""
        from audit.infra.search_gateway import (
            AUDIT_LOGS_READ_ALIAS,
            search_audit_events,
        )

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.search.return_value = {"hits": {"hits": []}}

        search_audit_events(_make_query())

        mock_client.search.assert_called_once()
        call_kwargs = mock_client.search.call_args
        assert call_kwargs[1]["index"] == AUDIT_LOGS_READ_ALIAS

    @patch("audit.infra.search_gateway._get_client")
    def test_returns_items_and_cursor(self, mock_get_client):
        """Search returns items and next_cursor."""
        from audit.infra.search_gateway import search_audit_events

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.search.return_value = {
            "hits": {
                "hits": [
                    {
                        "_source": {"event_id": "evt-1", "tenant_id": "tenant-abc"},
                        "sort": [1234567890],
                    }
                ]
            }
        }

        result = search_audit_events(_make_query())

        assert len(result["items"]) == 1
        assert result["next_cursor"] == 1234567890

    @patch("audit.infra.search_gateway._get_client")
    def test_fgac_denial_propagates(self, mock_get_client):
        """FgacDenialError propagated."""
        from opensearchpy.exceptions import AuthorizationException

        from audit.infra.search_gateway import search_audit_events

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.search.side_effect = AuthorizationException(403, "Forbidden", {})

        with pytest.raises(FgacDenialError):
            search_audit_events(_make_query())


# ===================================================================
# delete_old_audit_events() — no-op
# ===================================================================


class TestInfraDeleteOldAuditEvents:
    """Tests for infra delete_old_audit_events() — ISM handles lifecycle."""

    def test_delete_old_audit_events_is_noop(self):
        """No OpenSearch delete_by_query call."""
        from audit.infra.search_gateway import delete_old_audit_events

        result = delete_old_audit_events("2025-01-01T00:00:00Z")

        assert result == {}

    @patch("audit.infra.search_gateway._get_client")
    def test_delete_old_audit_events_does_not_call_opensearch(self, mock_get_client):
        """No OpenSearch interaction."""
        from audit.infra.search_gateway import delete_old_audit_events

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        delete_old_audit_events("2025-01-01T00:00:00Z")

        mock_client.delete_by_query.assert_not_called()
        mock_client.search.assert_not_called()
        mock_client.index.assert_not_called()


# ===================================================================
# Environment variable defaults
# ===================================================================


class TestInfraEnvVarDefaults:
    """Tests for alias name environment variable defaults."""

    def test_audit_logs_write_alias_default(self, monkeypatch):
        """Default audit-logs-write."""
        monkeypatch.delenv("AUDIT_LOGS_WRITE_ALIAS", raising=False)
        import importlib

        import audit.infra.search_gateway as sg

        importlib.reload(sg)
        assert sg.AUDIT_LOGS_WRITE_ALIAS == "audit-logs-write"

    def test_audit_logs_read_alias_default(self, monkeypatch):
        """Default audit-logs-read."""
        monkeypatch.delenv("AUDIT_LOGS_READ_ALIAS", raising=False)
        import importlib

        import audit.infra.search_gateway as sg

        importlib.reload(sg)
        assert sg.AUDIT_LOGS_READ_ALIAS == "audit-logs-read"
