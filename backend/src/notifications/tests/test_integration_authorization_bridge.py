"""Integration authorization bridge: a lost sign-in tells the tenant's administrators.

The claims are about WHO is told, WHAT they read, and HOW OFTEN:

* every active tenant administrator gets one notification, nobody else;
* it names the integration and the connectors that use it, and links to reconnect;
* a failed administrator lookup raises so the record is retried, and is never read as
  "no administrators";
* a redelivery of the same loss is the same notification identity, and a new loss
  (after a sign-in) is a different one.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from conftest import capture_deliveries

os.environ.setdefault("EVENT_BUS_NAME", "test-bus")

from .. import integration_authorization_bridge_handler as bridge

_FIXTURE = (
    Path(__file__).resolve().parents[4]
    / "contracts"
    / "events"
    / "fixtures"
    / "integration-reconnect-required.valid.json"
)

_OMIT = object()


def _detail(**overrides):
    detail = {
        "tenant_id": "tenant-a",
        "event_id": "reconnect:evt-1",
        "integration_id": "int-1",
        "integration_name": "newsroom-box",
        "provider": "box",
        "reason": "invalid_grant",
        "account_login": "editor@example.com",
        "occurred_at": "2026-12-09T10:00:00Z",
        "connector_count": 2,
        "connectors": [
            {"connector_id": "c1", "name": "Footage"},
            {"connector_id": "c2", "name": "Press kit"},
        ],
    }
    detail.update(overrides)
    return {k: v for k, v in detail.items() if v is not _OMIT}


@pytest.fixture
def admins(monkeypatch):
    """The administrator lookup: ``admins.ids`` is what Permissions answers."""
    state = MagicMock()
    state.ids = ["u-b", "u-a"]
    state.calls = []

    def lookup(tenant_id, *, source_service):
        state.calls.append((tenant_id, source_service))
        return state.ids

    monkeypatch.setattr(bridge, "_list_tenant_admin_ids", lookup)
    return state


def _run(detail=None, *, detail_type="IntegrationReconnectRequired", sqs=False, **capture):
    envelope = {
        "id": "env-1",
        "time": "2026-12-09T10:00:01Z",
        "source": "media-lake.connectors",
        "detail-type": detail_type,
        "detail": detail if detail is not None else _detail(),
    }
    event = {"Records": [{"messageId": "m1", "body": json.dumps(envelope)}]} if sqs else envelope
    with capture_deliveries(**capture) as client:
        result = bridge.handler(event, MagicMock())
        return result, client


def _published(client):
    return [
        json.loads(call.kwargs["Entries"][0]["Detail"]) for call in client.put_events.call_args_list
    ]


class TestWhoIsTold:
    def test_every_administrator_gets_one_notification_and_nobody_else(self, admins):
        result, client = _run()
        notices = _published(client)
        assert sorted(n["recipient_user_id"] for n in notices) == ["u-a", "u-b"]
        assert result["published"] == 2 and result["recipients"] == 2

    def test_a_listed_administrator_twice_is_told_once(self, admins):
        admins.ids = ["u-a", "u-a"]
        _, client = _run()
        assert [n["recipient_user_id"] for n in _published(client)] == ["u-a"]

    def test_the_lookup_is_for_the_events_tenant_as_the_notifications_service(self, admins):
        _run()
        assert admins.calls == [("tenant-a", "NotificationsService")]

    def test_a_tenant_with_no_administrator_notifies_nobody_and_is_not_an_error(self, admins):
        admins.ids = []
        result, client = _run()
        assert result["published"] == 0 and result["batchItemFailures"] == []
        client.put_events.assert_not_called()

    def test_the_recipient_list_is_capped(self, admins):
        admins.ids = [f"u{i:03d}" for i in range(bridge.MAX_ADMIN_RECIPIENTS + 5)]
        result, _ = _run()
        assert result["published"] == bridge.MAX_ADMIN_RECIPIENTS


class TestWhatTheyRead:
    def test_it_names_the_integration_the_account_and_the_connectors(self, admins):
        _, client = _run()
        notice = _published(client)[0]
        assert notice["title"] == "Sign-in lost for newsroom-box"
        assert "Box integration newsroom-box" in notice["body"]
        assert "editor@example.com" in notice["body"]
        assert "2 connectors: Footage, Press kit" in notice["body"]

    def test_a_long_connector_list_is_cut_with_the_true_count(self, admins):
        names = [{"connector_id": f"c{i}", "name": f"Conn {i}"} for i in range(8)]
        _, client = _run(_detail(connectors=names, connector_count=12))
        body = _published(client)[0]["body"]
        assert "12 connectors" in body
        assert "Conn 4" in body and "Conn 5" not in body
        assert "and 7 more" in body

    def test_an_integration_nobody_uses_says_so(self, admins):
        _, client = _run(_detail(connectors=[], connector_count=0))
        assert "No connector uses it right now." in _published(client)[0]["body"]

    def test_a_missing_name_falls_back_to_the_id(self, admins):
        _, client = _run(_detail(integration_name=_OMIT, provider=_OMIT, account_login=_OMIT))
        notice = _published(client)[0]
        assert notice["title"] == "Sign-in lost for int-1"
        assert notice["body"].startswith("Integration int-1 can no longer renew")

    def test_it_links_to_where_the_sign_in_is_redone(self, admins):
        _, client = _run()
        notice = _published(client)[0]
        assert notice["action_url"] == "/workflows/integrations?integration=int-1"
        assert [(a["label"], a["kind"], a["url"]) for a in notice["actions"]] == [
            ("Reconnect", "navigate", "/workflows/integrations?integration=int-1")
        ]

    def test_its_type_priority_and_group(self, admins):
        _, client = _run()
        notice = _published(client)[0]
        assert notice["notification_type"] == "integration_authorization_lost"
        assert notice["priority"] == "high"
        assert notice["group_key"] == "integration-authorization-lost:int-1"
        assert notice["metadata"]["integration_id"] == "int-1"
        assert notice["metadata"]["connector_count"] == 2

    def test_the_metadata_holds_ids_and_names_only(self, admins):
        _, client = _run()
        assert set(_published(client)[0]["metadata"]) == {
            "integration_id",
            "integration_name",
            "provider",
            "reason",
            "connector_count",
            "detail_type",
        }


class TestOneNoticePerLoss:
    def _ids(self, **kw):
        seen = []
        with capture_deliveries() as client:
            for detail in kw["details"]:
                bridge.handler(
                    {
                        "id": f"env-{len(seen)}",
                        "time": "2026-12-09T10:00:01Z",
                        "detail-type": "IntegrationReconnectRequired",
                        "detail": detail,
                    },
                    MagicMock(),
                )
                seen.append(_published(client)[-1]["source_event_id"])
        return seen

    def test_a_redelivery_of_the_same_loss_has_the_same_identity(self, admins):
        # Each delivery arrives in its own envelope (a bus mints its own envelope id).
        first, again = self._ids(details=[_detail(), _detail()])
        assert first == again

    def test_a_later_loss_has_its_own_identity(self, admins):
        first, later = self._ids(
            details=[
                _detail(),
                _detail(event_id="reconnect:evt-2", occurred_at="2026-12-10T08:00:00Z"),
            ]
        )
        assert first != later


class TestFailures:
    def test_a_failed_administrator_lookup_fails_the_record_for_retry(self, admins, monkeypatch):
        monkeypatch.setattr(bridge, "_list_tenant_admin_ids", lambda *a, **k: None)
        result, client = _run(sqs=True)
        assert result["batchItemFailures"] == [{"itemIdentifier": "m1"}]
        client.put_events.assert_not_called()

    def test_a_failed_administrator_lookup_on_a_direct_invocation_raises(self, monkeypatch):
        monkeypatch.setattr(bridge, "_list_tenant_admin_ids", lambda *a, **k: None)
        with pytest.raises(bridge.BridgePublishError):
            _run()

    def test_a_failed_delivery_fails_the_record_for_retry(self, admins):
        result, _ = _run(sqs=True, fail_on_call=2)
        assert result["batchItemFailures"] == [{"itemIdentifier": "m1"}]

    @pytest.mark.parametrize("missing", ["tenant_id", "integration_id"])
    def test_an_event_without_a_tenant_or_integration_is_skipped(self, admins, missing):
        result, client = _run(_detail(**{missing: ""}))
        assert result["published"] == 0
        client.put_events.assert_not_called()

    def test_another_detail_type_is_ignored(self, admins):
        result, client = _run(detail_type="ConnectorHealthChanged")
        assert result["published"] == 0
        client.put_events.assert_not_called()


class TestContract:
    def test_the_contracts_valid_fixture_is_read_and_notified(self, admins):
        fixture = json.loads(_FIXTURE.read_text())
        result, client = _run(fixture["detail"])
        notice = _published(client)[0]
        assert result["published"] == 2
        assert notice["tenant_id"] == "tnt_0123456789abcdef"
        assert "Marketing footage, Press kit" in notice["body"]
        assert notice["metadata"]["integration_id"] == "int-0123456789ab"
