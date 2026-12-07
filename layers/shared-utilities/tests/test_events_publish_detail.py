"""Tests for shared_utilities.events.publish_detail.

``publish_detail`` is the dict-shaped twin of ``publish_event``: the same
envelope and the same rejected-entry check, for call sites whose payload is
assembled inline. These tests pin the two behaviours that differ from the
dataclass path — caller-supplied envelope values are kept, and an explicit
``tenant_id`` is stamped unconditionally.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from shared_utilities.events import publish_detail
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)


@pytest.fixture(autouse=True)
def _clean_context():
    clear_request_context()
    yield
    clear_request_context()


@pytest.fixture(autouse=True)
def _reset_client():
    import shared_utilities.events as events_mod

    original = events_mod._events_client
    events_mod._events_client = None
    yield
    events_mod._events_client = original


def _entry(mock_client: MagicMock) -> dict:
    call = mock_client.put_events.call_args
    entries = call.kwargs["Entries"] if "Entries" in call.kwargs else call.args[0]
    return entries[0]


def _detail(mock_client: MagicMock) -> dict:
    return json.loads(_entry(mock_client)["Detail"])


class TestEnvelope:
    @patch("shared_utilities.events._get_client")
    def test_stamps_full_envelope_from_context(self, mock_get_client):
        mock_get_client.return_value = MagicMock()
        set_request_context(RequestContext(tenant_id="t-1", correlation_id="corr-1", user_id="u-1"))

        event_id = publish_detail(
            "media-lake.test", "Thing", {"thing_id": "x"}, event_bus_name="bus"
        )

        detail = _detail(mock_get_client.return_value)
        assert detail["event_id"] == event_id
        assert len(event_id) == 36
        assert "timestamp" in detail
        assert detail["tenant_id"] == "t-1"
        assert detail["correlation_id"] == "corr-1"
        assert detail["performed_by"] == "u-1"
        assert detail["thing_id"] == "x"

    @patch("shared_utilities.events._get_client")
    def test_routing_fields_in_entry_not_detail(self, mock_get_client):
        mock_get_client.return_value = MagicMock()

        publish_detail("media-lake.test", "Thing", {"a": 1}, event_bus_name="bus")

        entry = _entry(mock_get_client.return_value)
        assert entry["Source"] == "media-lake.test"
        assert entry["DetailType"] == "Thing"
        assert entry["EventBusName"] == "bus"
        assert "source" not in json.loads(entry["Detail"])

    @patch("shared_utilities.events._get_client")
    def test_does_not_mutate_callers_dict(self, mock_get_client):
        mock_get_client.return_value = MagicMock()
        original = {"a": 1}

        publish_detail("media-lake.test", "Thing", original, event_bus_name="bus")

        assert original == {"a": 1}


class TestCallerValuesWin:
    """Unlike the dataclass path, an inline payload's envelope values are kept."""

    @patch("shared_utilities.events._get_client")
    def test_keeps_forwarded_correlation_id_and_event_id(self, mock_get_client):
        mock_get_client.return_value = MagicMock()
        set_request_context(RequestContext(tenant_id="t-1", correlation_id="http-corr"))

        event_id = publish_detail(
            "media-lake.agents",
            "AgentTaskProgress",
            {"correlation_id": "upstream-corr", "event_id": "evt-stored", "timestamp": "T0"},
            event_bus_name="bus",
        )

        detail = _detail(mock_get_client.return_value)
        assert event_id == "evt-stored"
        assert detail["correlation_id"] == "upstream-corr"
        assert detail["timestamp"] == "T0"

    @patch("shared_utilities.events._get_client")
    def test_keeps_explicit_performed_by(self, mock_get_client):
        mock_get_client.return_value = MagicMock()
        set_request_context(RequestContext(tenant_id="t-1", user_id="u-1"))

        publish_detail(
            "media-lake.test",
            "Thing",
            {"performed_by": "system:worker"},
            event_bus_name="bus",
        )

        assert _detail(mock_get_client.return_value)["performed_by"] == "system:worker"

    @patch("shared_utilities.events._get_client")
    def test_empty_correlation_id_is_filled(self, mock_get_client):
        """An empty-string placeholder counts as absent."""
        mock_get_client.return_value = MagicMock()
        set_request_context(RequestContext(tenant_id="t-1", correlation_id="corr-1"))

        publish_detail("media-lake.test", "Thing", {"correlation_id": ""}, event_bus_name="bus")

        assert _detail(mock_get_client.return_value)["correlation_id"] == "corr-1"


class TestTenantStamping:
    @patch("shared_utilities.events._get_client")
    def test_explicit_tenant_overrides_payload_and_context(self, mock_get_client):
        """The authenticated caller's tenant wins over anything in the body."""
        mock_get_client.return_value = MagicMock()
        set_request_context(RequestContext(tenant_id="ctx-tenant"))

        publish_detail(
            "media-lake.agents",
            "AgentTaskProgress",
            {"tenant_id": "spoofed"},
            tenant_id="caller-tenant",
            event_bus_name="bus",
        )

        assert _detail(mock_get_client.return_value)["tenant_id"] == "caller-tenant"

    @patch("shared_utilities.events._get_client")
    def test_payload_tenant_kept_when_not_forced(self, mock_get_client):
        mock_get_client.return_value = MagicMock()
        set_request_context(RequestContext(tenant_id="ctx-tenant"))

        publish_detail(
            "media-lake.test", "Thing", {"tenant_id": "body-tenant"}, event_bus_name="bus"
        )

        assert _detail(mock_get_client.return_value)["tenant_id"] == "body-tenant"

    @patch("shared_utilities.events._get_client")
    def test_no_tenant_anywhere_leaves_field_absent(self, mock_get_client):
        mock_get_client.return_value = MagicMock()

        publish_detail("media-lake.test", "Thing", {}, event_bus_name="bus")

        assert "tenant_id" not in _detail(mock_get_client.return_value)


class TestFailurePath:
    def test_no_bus_returns_none_without_calling(self, monkeypatch):
        monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
        with patch("shared_utilities.events._get_client") as mock_get_client:
            assert publish_detail("media-lake.test", "Thing", {}) is None
            mock_get_client.assert_not_called()

    @patch("shared_utilities.events._get_client")
    def test_rejected_entry_returns_none(self, mock_get_client):
        client = MagicMock()
        client.put_events.return_value = {
            "FailedEntryCount": 1,
            "Entries": [{"ErrorCode": "InternalFailure", "ErrorMessage": "boom"}],
        }
        mock_get_client.return_value = client

        assert publish_detail("media-lake.test", "Thing", {}, event_bus_name="bus") is None

    @patch("shared_utilities.events._get_client")
    def test_transport_error_returns_none_and_does_not_raise(self, mock_get_client):
        client = MagicMock()
        client.put_events.side_effect = RuntimeError("down")
        mock_get_client.return_value = client

        assert publish_detail("media-lake.test", "Thing", {}, event_bus_name="bus") is None


class TestInjectedClient:
    def test_uses_injected_client_instead_of_module_client(self):
        injected = MagicMock()
        injected.put_events.return_value = {"FailedEntryCount": 0, "Entries": []}
        with patch("shared_utilities.events._get_client") as mock_get_client:
            event_id = publish_detail(
                "media-lake.pipelines",
                "PipelineDeployed",
                {"pipeline_id": "p-1"},
                event_bus_name="bus",
                client=injected,
            )
        mock_get_client.assert_not_called()
        assert event_id is not None
        assert _detail(injected)["pipeline_id"] == "p-1"
