"""The retry worker's activity-events write — a per-Lambda copy kept in sync.

Flat ``/var/task`` packaging forces each function to carry its own gateway
copy; the old copies drifted (the retry one silently dropped the promoted
fields). The parity test pins the semantic functions to be IDENTICAL to the
ingest worker's, so the drift class is gone, and the rest covers the copy's
own wiring.
"""

import inspect
from unittest.mock import MagicMock, patch

import pytest

from audit.domain.exceptions import FgacDenialError, OpenSearchError
from audit.workers.index_audit_events import search_gateway as ingest_gateway
from audit.workers.retry_index import search_gateway as retry_gateway
from audit.workers.retry_index.models import IntegrationAuditRecord


def _make_record(**overrides) -> IntegrationAuditRecord:
    defaults = {
        "event_id": "evt-001",
        "tenant_id": "tenant-abc",
        "source": "media-lake.assets",
        "detail_type": "AssetDeleted",
        "detail": {
            "asset_id": "a-99",
            "activity": {
                "actor": {"id": "user:u-1", "type": "user", "label": "Jane Doe"},
                "action": "deleted",
                "resource": {"type": "asset", "id": "a-99", "label": "clip.mp4"},
                "severity": "warning",
            },
        },
        "timestamp": "2026-06-01T12:00:00Z",
        "expires_at": 1_800_000_000,
        "source_region": None,
        "source_account_id": None,
    }
    defaults.update(overrides)
    return IntegrationAuditRecord(**defaults)


@pytest.mark.parametrize("function_name", ["_flatten_activity", "_summary"])
def test_the_semantic_functions_are_identical_to_the_ingest_workers(function_name):
    """The two per-Lambda copies must not drift — same source, token for token."""
    ingest = inspect.getsource(getattr(ingest_gateway, function_name))
    retry = inspect.getsource(getattr(retry_gateway, function_name))
    assert ingest == retry


def test_default_write_alias():
    assert retry_gateway.ACTIVITY_EVENTS_WRITE_ALIAS == "activity-events-write"


@patch("audit.workers.retry_index.search_gateway._get_client")
def test_reindexes_the_full_document_shape(mock_get_client):
    client = MagicMock()
    mock_get_client.return_value = client

    retry_gateway.index_activity_event(_make_record())

    kwargs = client.index.call_args[1]
    assert kwargs["index"] == "activity-events-write"
    assert kwargs["id"] == "evt-001"
    body = kwargs["body"]
    assert body["actor_label"] == "Jane Doe"
    assert body["action_type"] == "deleted"
    assert body["severity"] == "warning"
    assert body["summary"].startswith("Jane Doe deleted asset clip.mp4")
    assert body["detail"]["asset_id"] == "a-99"


@patch("audit.workers.retry_index.search_gateway._get_client")
def test_fgac_denial_maps(mock_get_client):
    from opensearchpy.exceptions import AuthorizationException

    client = MagicMock()
    client.index.side_effect = AuthorizationException(403, "denied")
    mock_get_client.return_value = client
    with pytest.raises(FgacDenialError):
        retry_gateway.index_activity_event(_make_record())


@patch("audit.workers.retry_index.search_gateway._get_client")
def test_opensearch_error_maps(mock_get_client):
    from opensearchpy.exceptions import OpenSearchException

    client = MagicMock()
    client.index.side_effect = OpenSearchException("boom")
    mock_get_client.return_value = client
    with pytest.raises(OpenSearchError):
        retry_gateway.index_activity_event(_make_record())
