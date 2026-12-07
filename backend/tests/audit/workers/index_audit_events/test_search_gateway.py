"""Unit tests for worker search gateway dual-write.

Tests index_audit_event(), index_activity_event(), _build_activity_document(),
error propagation, and environment variable defaults.

"""

from unittest.mock import MagicMock, patch

import pytest

from audit.domain.exceptions import FgacDenialError, OpenSearchError
from audit.workers.index_audit_events.models import IntegrationAuditRecord
from audit.workers.index_audit_events.search_gateway import (
    _ACTION_SUFFIX_MAP,
    _SOURCE_RESOURCE_MAP,
    _build_activity_document,
    _extract_action_type,
    _extract_resource_type,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_record(**overrides) -> IntegrationAuditRecord:
    defaults = {
        "event_id": "evt-001",
        "tenant_id": "tenant-abc",
        "source": "media-lake.assets",
        "detail_type": "AssetCreated",
        "detail": {"performed_by": "user-42", "asset_id": "a-99"},
        "timestamp": "2025-06-01T12:00:00Z",
        "expires_at": 1_800_000_000,
        "source_region": "us-east-1",
        "source_account_id": "123456789012",
    }
    defaults.update(overrides)
    return IntegrationAuditRecord(**defaults)


# ===================================================================
# index_audit_event() tests
# ===================================================================


class TestIndexAuditEvent:
    """Tests for index_audit_event() — writes to audit-logs write alias."""

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_writes_to_audit_logs_write_alias(self, mock_get_client):
        """Writes to audit-logs write alias."""
        from audit.workers.index_audit_events.search_gateway import (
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

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_uses_event_id_as_document_id(self, mock_get_client):
        """Uses event_id as document ID."""
        from audit.workers.index_audit_events.search_gateway import index_audit_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        record = _make_record(event_id="my-unique-event")

        index_audit_event(record)

        call_kwargs = mock_client.index.call_args[1]
        assert call_kwargs["id"] == "my-unique-event"

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_body_contains_raw_envelope_fields(self, mock_get_client):
        """Raw event envelope indexed."""
        from audit.workers.index_audit_events.search_gateway import index_audit_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        record = _make_record(
            source_region="eu-west-1",
            source_account_id="999999999999",
        )

        index_audit_event(record)

        body = mock_client.index.call_args[1]["body"]
        assert body["event_id"] == record.event_id
        assert body["tenant_id"] == record.tenant_id
        assert body["source"] == record.source
        assert body["detail_type"] == record.detail_type
        assert body["detail"] == record.detail
        assert body["timestamp"] == record.timestamp
        assert body["source_region"] == "eu-west-1"
        assert body["source_account_id"] == "999999999999"
        assert "ingested_at" in body

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_promotes_performed_by_and_severity_to_top_level(self, mock_get_client):
        """Actor + severity are promoted to top-level doc fields so the
        audit query's top-level `performed_by`/`severity` filters match."""
        from audit.workers.index_audit_events.search_gateway import index_audit_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        record = _make_record(
            detail={"performed_by": "service:teams-service", "severity": "warning", "x": 1}
        )

        index_audit_event(record)

        body = mock_client.index.call_args[1]["body"]
        assert body["performed_by"] == "service:teams-service"
        assert body["severity"] == "warning"
        # still nested under detail too (backward compatible)
        assert body["detail"]["performed_by"] == "service:teams-service"

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_omits_top_level_fields_when_absent(self, mock_get_client):
        """No performed_by/severity in detail → not added at top level."""
        from audit.workers.index_audit_events.search_gateway import index_audit_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        record = _make_record(detail={"asset_id": "a-1"})

        index_audit_event(record)

        body = mock_client.index.call_args[1]["body"]
        assert "performed_by" not in body
        assert "severity" not in body

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_fgac_denial_propagates(self, mock_get_client):
        """FgacDenialError propagated."""
        from opensearchpy.exceptions import AuthorizationException

        from audit.workers.index_audit_events.search_gateway import index_audit_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.index.side_effect = AuthorizationException(403, "Forbidden", {})

        with pytest.raises(FgacDenialError):
            index_audit_event(_make_record())

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_opensearch_error_propagates(self, mock_get_client):
        """OpenSearchError propagated."""
        from opensearchpy.exceptions import OpenSearchException

        from audit.workers.index_audit_events.search_gateway import index_audit_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.index.side_effect = OpenSearchException("connection timeout")

        with pytest.raises(OpenSearchError):
            index_audit_event(_make_record())


# ===================================================================
# index_activity_event() tests
# ===================================================================


class TestIndexActivityEvent:
    """Tests for index_activity_event() — writes to activity-logs write alias."""

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_writes_to_activity_logs_write_alias(self, mock_get_client):
        """Writes to activity-logs write alias."""
        from audit.workers.index_audit_events.search_gateway import (
            ACTIVITY_LOGS_WRITE_ALIAS,
            index_activity_event,
        )

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        index_activity_event(_make_record())

        call_kwargs = mock_client.index.call_args[1]
        assert call_kwargs["index"] == ACTIVITY_LOGS_WRITE_ALIAS

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_uses_act_prefixed_document_id(self, mock_get_client):
        """Act-{event_id} as document ID."""
        from audit.workers.index_audit_events.search_gateway import index_activity_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        index_activity_event(_make_record(event_id="evt-xyz"))

        call_kwargs = mock_client.index.call_args[1]
        assert call_kwargs["id"] == "act-evt-xyz"

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_fgac_denial_propagates(self, mock_get_client):
        """FgacDenialError propagated from activity write."""
        from opensearchpy.exceptions import AuthorizationException

        from audit.workers.index_audit_events.search_gateway import index_activity_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.index.side_effect = AuthorizationException(403, "Forbidden", {})

        with pytest.raises(FgacDenialError):
            index_activity_event(_make_record())

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_opensearch_error_propagates(self, mock_get_client):
        """OpenSearchError propagated from activity write."""
        from opensearchpy.exceptions import OpenSearchException

        from audit.workers.index_audit_events.search_gateway import index_activity_event

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.index.side_effect = OpenSearchException("cluster unavailable")

        with pytest.raises(OpenSearchError):
            index_activity_event(_make_record())


# ===================================================================
# _build_activity_document() tests
# ===================================================================


class TestBuildActivityDocument:
    """Tests for _build_activity_document() with various event shapes."""

    def test_complete_event_extracts_all_fields(self):
        """All 14 required fields present."""
        record = _make_record(
            detail={
                "performed_by": "user-1",
                "asset_id": "a-100",
                "outcome": "success",
                "description": "Asset was created",
                "extraField": "extra-value",
            },
        )
        doc = _build_activity_document(record)

        required_fields = {
            "event_id",
            "tenant_id",
            "actor_id",
            "actor_type",
            "action_type",
            "resource_id",
            "resource_type",
            "source",
            "detail_type",
            "outcome",
            "description",
            "metadata",
            "timestamp",
            "ingested_at",
        }
        assert required_fields.issubset(doc.keys())

    def test_empty_detail_uses_defaults(self):
        """Defaults for missing fields."""
        record = _make_record(
            detail={},
            source="unknown-source",
            detail_type="SomethingHappened",
        )
        doc = _build_activity_document(record)

        assert doc["actor_id"] == "system"
        assert doc["actor_type"] == "user"
        assert doc["resource_id"] == ""
        assert doc["resource_type"] == "unknown"
        assert doc["action_type"] == "updated"
        assert doc["outcome"] == "success"
        assert doc["metadata"] == {}

    def test_unknown_source_returns_unknown_resource_type(self):
        """Unknown source defaults to 'unknown'."""
        record = _make_record(source="media-lake.nonexistent")
        doc = _build_activity_document(record)
        assert doc["resource_type"] == "unknown"

    def test_unknown_detail_type_suffix_returns_updated(self):
        """Unknown suffix defaults to 'updated'."""
        record = _make_record(detail_type="SomethingWeird")
        doc = _build_activity_document(record)
        assert doc["action_type"] == "updated"

    def test_known_source_maps_correctly(self):
        """Known source maps to resource type."""
        for source, expected_type in _SOURCE_RESOURCE_MAP.items():
            record = _make_record(source=source)
            doc = _build_activity_document(record)
            assert doc["resource_type"] == expected_type, (
                f"source={source} expected {expected_type}, got {doc['resource_type']}"
            )

    def test_known_detail_type_suffix_maps_correctly(self):
        """Known suffix maps to action type."""
        for suffix, expected_action in _ACTION_SUFFIX_MAP.items():
            record = _make_record(detail_type=f"Entity{suffix}")
            doc = _build_activity_document(record)
            assert doc["action_type"] == expected_action, (
                f"suffix={suffix} expected {expected_action}, got {doc['action_type']}"
            )

    def test_actor_id_priority_chain(self):
        """Performed_by wins over other actor keys."""
        record = _make_record(
            detail={
                "performed_by": "top-priority",
                "actor_id": "second",
                "created_by": "third",
            },
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "top-priority"

    def test_actor_id_falls_through_to_created_by(self):
        """Falls through when higher-priority keys absent."""
        record = _make_record(detail={"created_by": "creator-user"})
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "creator-user"

    def test_resource_id_priority_chain(self):
        """Resource_id wins over other resource keys."""
        record = _make_record(
            detail={
                "resource_id": "top-resource",
                "asset_id": "second-resource",
            },
        )
        doc = _build_activity_document(record)
        assert doc["resource_id"] == "top-resource"

    def test_resource_id_falls_through_to_asset_id(self):
        """Falls through to asset_id."""
        record = _make_record(detail={"asset_id": "a-fallback"})
        doc = _build_activity_document(record)
        assert doc["resource_id"] == "a-fallback"

    def test_metadata_excludes_first_class_fields(self):
        """Excluded keys not in metadata."""
        record = _make_record(
            detail={
                "performed_by": "user-1",
                "asset_id": "a-1",
                "outcome": "success",
                "customField": "should-be-in-metadata",
            },
        )
        doc = _build_activity_document(record)

        assert "performed_by" not in doc["metadata"]
        assert "asset_id" not in doc["metadata"]
        assert "outcome" not in doc["metadata"]
        assert doc["metadata"]["customField"] == "should-be-in-metadata"

    def test_ingested_at_is_iso_format(self):
        """Ingested_at is current UTC ISO timestamp."""
        record = _make_record()
        doc = _build_activity_document(record)
        ingested = doc["ingested_at"]
        assert isinstance(ingested, str)
        assert "T" in ingested  # ISO format contains T separator

    def test_ip_address_and_user_agent_extracted(self):
        """Optional fields extracted from detail."""
        record = _make_record(
            detail={
                "ip_address": "192.168.1.1",
                "user_agent": "Mozilla/5.0",
            },
        )
        doc = _build_activity_document(record)
        assert doc["ip_address"] == "192.168.1.1"
        assert doc["user_agent"] == "Mozilla/5.0"

    def test_ip_address_and_user_agent_none_when_missing(self):
        """Optional fields are None when absent."""
        record = _make_record(detail={})
        doc = _build_activity_document(record)
        assert doc["ip_address"] is None
        assert doc["user_agent"] is None

    def test_description_auto_generated_when_missing(self):
        """Description auto-generated from detail_type."""
        record = _make_record(
            detail={"performed_by": "user-x"},
            detail_type="AssetDeleted",
        )
        doc = _build_activity_document(record)
        assert "AssetDeleted" in doc["description"]
        assert "user-x" in doc["description"]

    def test_description_uses_provided_value(self):
        """Explicit description used when present."""
        record = _make_record(detail={"description": "Custom description"})
        doc = _build_activity_document(record)
        assert doc["description"] == "Custom description"

    def test_actor_type_defaults_to_user(self):
        """Actor_type defaults to 'user'."""
        record = _make_record(detail={})
        doc = _build_activity_document(record)
        assert doc["actor_type"] == "user"

    def test_actor_type_from_detail(self):
        """Actor_type extracted from detail."""
        record = _make_record(detail={"actor_type": "service"})
        doc = _build_activity_document(record)
        assert doc["actor_type"] == "service"


# ===================================================================
# _extract_action_type() tests
# ===================================================================


class TestExtractActionType:
    """Tests for _extract_action_type() helper."""

    def test_known_suffix_created(self):
        assert _extract_action_type("AssetCreated") == "created"

    def test_known_suffix_deleted(self):
        assert _extract_action_type("CollectionDeleted") == "deleted"

    def test_unknown_suffix_defaults_to_updated(self):
        assert _extract_action_type("SomethingRandom") == "updated"

    def test_empty_string_defaults_to_updated(self):
        assert _extract_action_type("") == "updated"


# ===================================================================
# _extract_resource_type() tests
# ===================================================================


class TestExtractResourceType:
    """Tests for _extract_resource_type() helper."""

    def test_known_source_assets(self):
        assert _extract_resource_type("media-lake.assets") == "asset"

    def test_known_source_collections(self):
        assert _extract_resource_type("media-lake.collections") == "collection"

    def test_unknown_source_defaults_to_unknown(self):
        assert _extract_resource_type("media-lake.nonexistent") == "unknown"

    def test_empty_source_defaults_to_unknown(self):
        assert _extract_resource_type("") == "unknown"


# ===================================================================
# Environment variable defaults
# ===================================================================


class TestEnvironmentVariableDefaults:
    """Tests for alias name environment variable defaults."""

    def test_audit_logs_write_alias_default(self, monkeypatch):
        """Default audit-logs-write."""
        monkeypatch.delenv("AUDIT_LOGS_WRITE_ALIAS", raising=False)
        # Re-import to pick up env var
        import importlib

        import audit.workers.index_audit_events.search_gateway as sg

        importlib.reload(sg)
        assert sg.AUDIT_LOGS_WRITE_ALIAS == "audit-logs-write"

    def test_activity_logs_write_alias_default(self, monkeypatch):
        """Default activity-logs-write."""
        monkeypatch.delenv("ACTIVITY_LOGS_WRITE_ALIAS", raising=False)
        import importlib

        import audit.workers.index_audit_events.search_gateway as sg

        importlib.reload(sg)
        assert sg.ACTIVITY_LOGS_WRITE_ALIAS == "activity-logs-write"

    def test_custom_audit_alias_from_env(self, monkeypatch):
        """Env var overrides default."""
        monkeypatch.setenv("AUDIT_LOGS_WRITE_ALIAS", "custom-audit-write")
        import importlib

        import audit.workers.index_audit_events.search_gateway as sg

        importlib.reload(sg)
        assert sg.AUDIT_LOGS_WRITE_ALIAS == "custom-audit-write"

    def test_custom_activity_alias_from_env(self, monkeypatch):
        """Env var overrides default."""
        monkeypatch.setenv("ACTIVITY_LOGS_WRITE_ALIAS", "custom-activity-write")
        import importlib

        import audit.workers.index_audit_events.search_gateway as sg

        importlib.reload(sg)
        assert sg.ACTIVITY_LOGS_WRITE_ALIAS == "custom-activity-write"
