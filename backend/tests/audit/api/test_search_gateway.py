"""Unit tests for API search gateway.

Tests that search_audit_events() queries AUDIT_LOGS_READ_ALIAS.

"""

from unittest.mock import MagicMock, patch

import pytest

from audit.api.models import AuditQueryRequest
from audit.domain.exceptions import FgacDenialError, OpenSearchError

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_query(**overrides) -> AuditQueryRequest:
    defaults = {
        "tenant_id": "tenant-abc",
        "event_type": None,
        "created_after": None,
        "created_before": None,
        "cursor": None,
        "page_size": 20,
    }
    defaults.update(overrides)
    return AuditQueryRequest(**defaults)


# ===================================================================
# search_audit_events() — queries read alias
# ===================================================================


class TestApiSearchAuditEvents:
    """Tests for API search_audit_events()."""

    @patch("audit.api.search_gateway._get_client")
    def test_queries_audit_logs_read_alias(self, mock_get_client):
        """Queries read alias, not hardcoded index."""
        from audit.api.search_gateway import (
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

    @patch("audit.api.search_gateway._get_client")
    def test_returns_items_and_cursor(self, mock_get_client):
        """Search returns items and next_cursor."""
        from audit.api.search_gateway import search_audit_events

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
        assert result["items"][0]["event_id"] == "evt-1"
        assert result["next_cursor"] == 1234567890

    @patch("audit.api.search_gateway._get_client")
    def test_empty_results_return_none_cursor(self, mock_get_client):
        """Empty results have None cursor."""
        from audit.api.search_gateway import search_audit_events

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.search.return_value = {"hits": {"hits": []}}

        result = search_audit_events(_make_query())

        assert result["items"] == []
        assert result["next_cursor"] is None

    @patch("audit.api.search_gateway._get_client")
    def test_applies_tenant_filter(self, mock_get_client):
        """Tenant_id filter applied."""
        from audit.api.search_gateway import search_audit_events

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.search.return_value = {"hits": {"hits": []}}

        search_audit_events(_make_query(tenant_id="tenant-xyz"))

        body = mock_client.search.call_args[1]["body"]
        must_clauses = body["query"]["bool"]["must"]
        tenant_filter = must_clauses[0]
        # `tenant_id` is mapped as `keyword` in AUDIT_LOGS_TEMPLATE_BODY, which is
        # already the exact-match form — it carries NO `.keyword` sub-field. Terming
        # on `tenant_id.keyword` addresses a field that does not exist: it does not
        # error, it matches nothing, and since this term is mandatory for a
        # tenant-scoped caller it made every audit query return zero results.
        #
        # The `.keyword` idiom this once asserted is correct only for a `text` field
        # with an explicit multi-field (as `title` has on the assets index). It was
        # applied here on the strength of that general habit rather than this index's
        # actual mapping.
        assert tenant_filter == {"term": {"tenant_id": "tenant-xyz"}}

    @patch("audit.api.search_gateway._get_client")
    def test_applies_event_type_filter(self, mock_get_client):
        """Event_type filter applied when present."""
        from audit.api.search_gateway import search_audit_events

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.search.return_value = {"hits": {"hits": []}}

        search_audit_events(_make_query(event_type="AssetCreated"))

        body = mock_client.search.call_args[1]["body"]
        must_clauses = body["query"]["bool"]["must"]
        assert {"term": {"detail_type": "AssetCreated"}} in must_clauses

    @patch("audit.api.search_gateway._get_client")
    def test_fgac_denial_propagates(self, mock_get_client):
        """FgacDenialError propagated."""
        from opensearchpy.exceptions import AuthorizationException

        from audit.api.search_gateway import search_audit_events

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.search.side_effect = AuthorizationException(403, "Forbidden", {})

        with pytest.raises(FgacDenialError):
            search_audit_events(_make_query())

    @patch("audit.api.search_gateway._get_client")
    def test_opensearch_error_propagates(self, mock_get_client):
        """OpenSearchError propagated."""
        from opensearchpy.exceptions import OpenSearchException

        from audit.api.search_gateway import search_audit_events

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.search.side_effect = OpenSearchException("cluster unavailable")

        with pytest.raises(OpenSearchError):
            search_audit_events(_make_query())


# ===================================================================
# Environment variable defaults
# ===================================================================


class TestApiEnvVarDefaults:
    """Tests for read alias environment variable defaults."""

    def test_audit_logs_read_alias_default(self, monkeypatch):
        """Default audit-logs-read."""
        monkeypatch.delenv("AUDIT_LOGS_READ_ALIAS", raising=False)
        import importlib

        import audit.api.search_gateway as sg

        importlib.reload(sg)
        assert sg.AUDIT_LOGS_READ_ALIAS == "audit-logs-read"

    def test_custom_read_alias_from_env(self, monkeypatch):
        """Env var overrides default."""
        monkeypatch.setenv("AUDIT_LOGS_READ_ALIAS", "custom-audit-read")
        import importlib

        import audit.api.search_gateway as sg

        importlib.reload(sg)
        assert sg.AUDIT_LOGS_READ_ALIAS == "custom-audit-read"
