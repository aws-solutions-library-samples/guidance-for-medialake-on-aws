"""The ingest worker's single activity-events write.

The document is the envelope plus the EMITTER-declared semantics flattened from
``detail.activity`` — nothing is guessed. Covers the flattening, the
deprecation fallback for un-annotated events, the summary line, error
propagation and the alias env override.
"""

from unittest.mock import MagicMock, patch

import pytest

from audit.domain.exceptions import FgacDenialError, OpenSearchError
from audit.workers.index_audit_events.models import IntegrationAuditRecord
from audit.workers.index_audit_events.search_gateway import (
    _flatten_activity,
    _summary,
    index_activity_event,
)

ACTIVITY = {
    "actor": {"id": "user:u-1", "type": "user", "label": "Jane Doe"},
    "action": "deleted",
    "resource": {"type": "asset", "id": "a-99", "label": "clip.mp4"},
    "severity": "warning",
}


def _make_record(**overrides) -> IntegrationAuditRecord:
    defaults = {
        "event_id": "evt-001",
        "tenant_id": "tenant-abc",
        "source": "media-lake.assets",
        "detail_type": "AssetDeleted",
        "detail": {"performed_by": "u-1", "asset_id": "a-99", "activity": dict(ACTIVITY)},
        "timestamp": "2026-06-01T12:00:00Z",
        "expires_at": 1_800_000_000,
        "source_region": "us-east-1",
        "source_account_id": "123456789012",
    }
    defaults.update(overrides)
    return IntegrationAuditRecord(**defaults)


class TestFlattenActivity:
    def test_flattens_every_declared_field(self):
        fields = _flatten_activity({"activity": ACTIVITY})
        assert fields == {
            "actor_id": "user:u-1",
            "actor_type": "user",
            "actor_label": "Jane Doe",
            "action_type": "deleted",
            "resource_type": "asset",
            "resource_id": "a-99",
            "resource_label": "clip.mp4",
            "severity": "warning",
        }

    def test_omits_what_the_emitter_did_not_declare(self):
        fields = _flatten_activity(
            {"activity": {"action": "verified", "resource": {"type": "tenant"}}}
        )
        assert fields == {"action_type": "verified", "resource_type": "tenant", "severity": "info"}

    def test_unannotated_event_falls_back_to_performed_by_and_info(self):
        fields = _flatten_activity({"performed_by": "user:u-9"})
        assert fields == {"actor_id": "user:u-9", "severity": "info"}

    def test_unannotated_event_without_actor_is_unattributed(self):
        assert _flatten_activity({}) == {"severity": "info"}

    def test_unknown_severity_clamps_to_info(self):
        fields = _flatten_activity({"activity": {**ACTIVITY, "severity": "shocking"}})
        assert fields["severity"] == "info"

    def test_actor_without_id_is_omitted(self):
        fields = _flatten_activity({"activity": {**ACTIVITY, "actor": {"label": "x"}}})
        assert "actor_id" not in fields and "actor_label" not in fields


class TestSummary:
    def test_builds_one_searchable_line(self):
        fields = _flatten_activity({"activity": ACTIVITY})
        assert _summary(fields, "AssetDeleted") == "Jane Doe deleted asset clip.mp4 AssetDeleted"

    def test_falls_back_to_ids_then_detail_type(self):
        assert (
            _summary({"actor_id": "user:u-1", "action_type": "deleted"}, "AssetDeleted")
            == "user:u-1 deleted AssetDeleted"
        )
        assert _summary({}, "AssetDeleted") == "AssetDeleted"


class TestIndexActivityEvent:
    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_document_shape(self, mock_get_client):
        client = MagicMock()
        mock_get_client.return_value = client
        record = _make_record()

        index_activity_event(record)

        kwargs = client.index.call_args[1]
        assert kwargs["index"] == "activity-events-write"
        assert kwargs["id"] == "evt-001"
        body = kwargs["body"]
        assert body["event_id"] == "evt-001"
        assert body["tenant_id"] == "tenant-abc"
        assert body["source"] == "media-lake.assets"
        assert body["detail_type"] == "AssetDeleted"
        assert body["actor_label"] == "Jane Doe"
        assert body["action_type"] == "deleted"
        assert body["resource_label"] == "clip.mp4"
        assert body["severity"] == "warning"
        assert body["summary"].startswith("Jane Doe deleted asset")
        assert body["detail"] == record.detail
        assert body["timestamp"] == "2026-06-01T12:00:00Z"
        assert body["ingested_at"]
        assert body["source_region"] == "us-east-1"
        assert body["source_account_id"] == "123456789012"

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_alias_env_override(self, mock_get_client, monkeypatch):
        import importlib

        import audit.workers.index_audit_events.search_gateway as gw

        monkeypatch.setenv("ACTIVITY_EVENTS_WRITE_ALIAS", "custom-write")
        importlib.reload(gw)
        try:
            client = MagicMock()
            with patch.object(gw, "_get_client", return_value=client):
                gw.index_activity_event(_make_record())
            assert client.index.call_args[1]["index"] == "custom-write"
        finally:
            monkeypatch.delenv("ACTIVITY_EVENTS_WRITE_ALIAS")
            importlib.reload(gw)

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_fgac_denial_maps(self, mock_get_client):
        from opensearchpy.exceptions import AuthorizationException

        client = MagicMock()
        client.index.side_effect = AuthorizationException(403, "denied")
        mock_get_client.return_value = client
        with pytest.raises(FgacDenialError):
            index_activity_event(_make_record())

    @patch("audit.workers.index_audit_events.search_gateway._get_client")
    def test_opensearch_error_maps(self, mock_get_client):
        from opensearchpy.exceptions import OpenSearchException

        client = MagicMock()
        client.index.side_effect = OpenSearchException("boom")
        mock_get_client.return_value = client
        with pytest.raises(OpenSearchError):
            index_activity_event(_make_record())
