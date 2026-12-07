"""Entity-view bridge — supersede → the replaced author's bell.

The claims here are all about WHO gets told and WHEN NOBODY DOES, because every
suppression in this bridge is a decision someone will be tempted to re-derive:

* a supersede with a human author → exactly one notification, to that author;
* ``superseded_author`` ABSENT → nothing (a first publish supersedes no one, and
  the entities domain omits the key entirely for SYSTEM-partition publishes —
  pinned producer-side in
  ``backend/tests/entities/domain/test_view_lifecycle.py::test_system_partition_suppresses_superseded_author``,
  so this bridge holds no second copy of that rule);
* a service principal → nothing (no inbox);
* self-supersede → nothing (you are looking at the result of your own publish);
* rollback supersedes too, with its own copy;
* a delivery failure raises so the record is retried.

"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock

import pytest

from conftest import capture_deliveries

os.environ.setdefault("EVENT_BUS_NAME", "test-bus")

from .. import entity_views_bridge_handler as bridge


@pytest.fixture(autouse=True)
def _reset_client():
    bridge._events_client = None
    yield
    bridge._events_client = None


def _detail(**overrides):
    detail = {
        "tenant_id": "tenant-a",
        "entity_type_id": "person",
        "scope": "tenant",
        "version": 3,
        "performed_by": "user-admin",
        "superseded_version": 2,
        "superseded_author": "user-author",
        # Absent by default, exactly as the producer drops it when it would only
        # restate `performed_by`.
        "acting_user": _OMIT,
    }
    detail.update(overrides)
    return {k: v for k, v in detail.items() if v is not _OMIT}


_OMIT = object()


def _run(detail_type="EntityViewPublished", **overrides):
    with capture_deliveries() as client:
        result = bridge.handler(
            {
                "id": "evt-1",
                "time": "2026-01-01T00:00:00Z",
                "detail-type": detail_type,
                "detail": _detail(**overrides),
            },
            MagicMock(),
        )
        return result, client


def _published(client):
    entries = client.put_events.call_args.kwargs["Entries"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["Source"] == "media-lake.notifications"
    assert entry["DetailType"] == "NotificationRequested"
    return json.loads(entry["Detail"])


class TestTheOneRecipient:
    def test_a_supersede_notifies_the_replaced_author(self):
        result, client = _run()
        assert result["published"] == 1
        detail = _published(client)
        assert detail["recipient_user_id"] == "user-author"
        assert detail["notification_type"] == "entity_view_superseded"
        assert detail["priority"] == "normal"
        assert detail["tenant_id"] == "tenant-a"  # single top-level field; no metadata copy
        assert detail["metadata"]["entity_type_id"] == "person"

    def test_the_copy_names_both_versions(self):
        """ "v3 replaced your v2" is actionable — the history panel offers v2 back."""
        _result, client = _run()
        detail = _published(client)
        assert "person" in detail["title"]
        assert "v3" in detail["body"]
        assert "v2" in detail["body"]

    def test_the_action_url_lands_on_the_row_that_can_act(self):
        _result, client = _run()
        assert _published(client)["action_url"] == "/settings/entity-views?type=person"

    def test_repeat_supersedes_of_one_type_share_a_group_key(self):
        """A re-adopt that publishes twice in a minute is one piece of news."""
        _result, client = _run()
        assert _published(client)["group_key"] == "entity-view-superseded:person"


class TestWhoIsNeverTold:
    def test_no_superseded_author_publishes_nothing(self):
        """Covers BOTH silent cases at once, and deliberately so.

        A first publish has no prior ACTIVE, and a SYSTEM-partition publish has the
        field stripped by the producer (``domain/events.py``). Testing the absent
        key rather than the tenant id is what keeps this bridge from owning a second
        copy of the installer-suppression rule.
        """
        result, client = _run(superseded_author=_OMIT)
        assert result["published"] == 0
        client.put_events.assert_not_called()

    def test_a_service_principal_has_no_inbox(self):
        result, client = _run(superseded_author="service:templates-import")
        assert result["published"] == 0
        client.put_events.assert_not_called()

    def test_self_supersede_is_not_news(self):
        result, client = _run(superseded_author="user-admin", performed_by="user-admin")
        assert result["published"] == 0
        client.put_events.assert_not_called()

    def test_a_re_adopt_does_not_notify_the_admin_who_started_it(self):
        """The flow this bridge exists for, and the one the naive check missed.

        A Templates import publishes over SigV4, and the event helper overwrites
        ``performed_by`` with the TRANSPORT principal — so every import-driven publish
        reads ``service:templates-service`` and could never equal a human
        ``superseded_author``. The admin who pressed Re-adopt was therefore told their
        own view had been superseded. The producer now rides the on-behalf-of human as
        ``acting_user``, and that is what this suppression reads first.
        """
        result, client = _run(
            superseded_author="user-author",
            performed_by="service:templates-service",
            acting_user="user-author",
        )
        assert result["published"] == 0
        client.put_events.assert_not_called()

    def test_a_re_adopt_STILL_notifies_a_different_author(self):
        """The other half: an import started by one admin over another's published view
        is exactly what the notification is for."""
        result, client = _run(
            superseded_author="user-author",
            performed_by="service:templates-service",
            acting_user="user-admin",
        )
        assert result["published"] == 1
        assert _published(client)["recipient_user_id"] == "user-author"

    def test_a_bare_service_id_has_no_inbox_either(self):
        """``superseded_author`` comes from a stored ``created_by``, which carries the
        BARE id — a prefix-only test would address a notification to a machine."""
        for machine in ("templates-service", "system-installer", "pipeline-hydration"):
            result, client = _run(superseded_author=machine)
            assert result["published"] == 0, machine
            client.put_events.assert_not_called()

    def test_an_unrelated_detail_type_is_ignored(self):
        result, client = _run(detail_type="EntityViewArchived")
        assert result["published"] == 0
        client.put_events.assert_not_called()

    def test_a_missing_tenant_id_is_skipped(self):
        result, client = _run(tenant_id=_OMIT)
        assert result["published"] == 0
        client.put_events.assert_not_called()


class TestRollback:
    def test_a_rollback_supersedes_with_its_own_copy(self):
        result, client = _run(detail_type="EntityViewRolledBack", version=1, superseded_version=3)
        assert result["published"] == 1
        detail = _published(client)
        assert detail["recipient_user_id"] == "user-author"
        assert "rolled back" in detail["title"].lower()
        assert detail["metadata"]["detail_type"] == "EntityViewRolledBack"


class TestFailureContract:
    """A failure must be VISIBLE to the delivery layer, never reported as success.

    Catching the exception and returning 200 would hide it from every retry and
    dead-letter layer. A delivery failure raises and a missing bus raises at the first call.
    """

    def test_a_delivery_failure_raises_so_the_record_is_retried(self):
        import pytest

        with capture_deliveries(fail_on_call=1):
            with pytest.raises(RuntimeError):
                bridge.handler(
                    {
                        "id": "evt-1",
                        "time": "2026-01-01T00:00:00Z",
                        "detail-type": "EntityViewPublished",
                        "detail": _detail(),
                    },
                    MagicMock(),
                )

    def test_a_transient_persist_failure_raises_on_a_direct_invocation(self):
        """A DynamoDB throttle inside delivery must fail the invocation (retry)."""
        import pytest

        with capture_deliveries(fail_on_call=1, fail_with=RuntimeError("throttled")):
            with pytest.raises(RuntimeError):
                bridge.handler(
                    {
                        "id": "evt-1",
                        "time": "2026-01-01T00:00:00Z",
                        "detail-type": "EntityViewPublished",
                        "detail": _detail(),
                    },
                    MagicMock(),
                )

    def test_an_unconfigured_bus_raises_not_a_successful_500(self, monkeypatch):
        import pytest

        monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
        with pytest.raises(RuntimeError):
            bridge.handler(
                {
                    "id": "evt-1",
                    "time": "2026-01-01T00:00:00Z",
                    "detail-type": "EntityViewPublished",
                    "detail": _detail(),
                },
                MagicMock(),
            )

    def test_a_record_without_an_envelope_id_is_refused_not_guessed(self):
        with capture_deliveries() as client:
            result = bridge.handler(
                {"detail-type": "EntityViewPublished", "detail": _detail()}, MagicMock()
            )
        assert result["refused"] == 1
        assert result["published"] == 0
        client.put_events.assert_not_called()


class TestTransportShapes:
    def test_an_sqs_wrapped_record_is_unwrapped(self):
        """The other bridges accept both an EventBridge invoke and an SQS envelope;
        this one shares the loop, so the shape is pinned rather than assumed."""
        body = json.dumps(
            {
                "id": "evt-1",
                "time": "2026-01-01T00:00:00Z",
                "detail-type": "EntityViewPublished",
                "detail": _detail(),
            }
        )
        with capture_deliveries():
            result = bridge.handler({"Records": [{"body": body}]}, MagicMock())
        assert result["published"] == 1

    def test_camel_case_detail_keys_are_accepted(self):
        """``to_snake_case_dict`` is what makes this true — an event serialised with
        camelCase keys must not silently become "nobody to notify"."""
        camel = {
            "tenantId": "tenant-a",
            "entityTypeId": "person",
            "version": 3,
            "supersededVersion": 2,
            "supersededAuthor": "user-author",
            "performedBy": "user-admin",
        }
        with capture_deliveries() as client:
            result = bridge.handler(
                {
                    "id": "evt-1",
                    "time": "2026-01-01T00:00:00Z",
                    "detail-type": "EntityViewPublished",
                    "detail": camel,
                },
                MagicMock(),
            )
        assert result["published"] == 1
        assert _published(client)["recipient_user_id"] == "user-author"
