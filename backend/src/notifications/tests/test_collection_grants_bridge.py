"""Collection grants bridge — CollectionGranted → collection_granted bell.

Claims about WHO gets told and WHEN NOBODY DOES:
* a user grantee gets one notification linking to the collection;
* a team grantee's members each get one (sorted, capped at 200, deduplicated);
* the actor who granted is never told, as user or as team member;
* the tenant kind (or any other kind) notifies nobody;
* CollectionGrantRevoked is not notified;
* a duplicate event id maps to the same idempotency key;
* a delivery failure fails the source record (retried).
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

from conftest import capture_deliveries

os.environ.setdefault("EVENT_BUS_NAME", "test-bus")

from .. import collection_grants_bridge_handler as bridge


def _detail(**overrides):
    detail = {
        "event_id": "ev-1",
        "tenant_id": "tenant-a",
        "collection_id": "col-1",
        "collection_name": "Example News",
        "grantee": {"kind": "user", "id": "user-b"},
        "level": "viewer",
        "granted_by": "user-a",
    }
    detail.update(overrides)
    return detail


def _envelope(detail_type="CollectionGranted", **overrides):
    return {
        "id": "bus-evt-1",
        "time": "2026-01-01T00:00:00Z",
        "source": "media-lake.collections",
        "detail-type": detail_type,
        "detail": _detail(**overrides),
    }


def _run(detail_type="CollectionGranted", **overrides):
    with capture_deliveries() as client:
        result = bridge.handler(_envelope(detail_type, **overrides), MagicMock())
        return result, client


def _sent(client) -> list[dict]:
    return [
        json.loads(call.kwargs["Entries"][0]["Detail"]) for call in client.put_events.call_args_list
    ]


def test_user_grantee_is_notified_with_a_link():
    result, client = _run()
    assert result["published"] == 1
    (sent,) = _sent(client)
    assert sent["recipient_user_id"] == "user-b"
    assert sent["notification_type"] == "collection_granted"
    assert sent["action_url"] == "/collections/col-1"
    assert "Example News" in sent["body"] and "viewer" in sent["body"]
    assert sent["tenant_id"] == "tenant-a"
    assert sent["metadata"]["collection_id"] == "col-1"


def test_the_actor_is_never_notified():
    result, client = _run(grantee={"kind": "user", "id": "user-a"})
    assert result["published"] == 0
    assert client.put_events.call_count == 0


def test_team_members_are_notified_without_the_actor():
    with patch.object(
        bridge, "list_team_member_ids", return_value=["m2", "m1", "user-a", "m1"]
    ) as members:
        result, client = _run(grantee={"kind": "team", "id": "team-1"})
    members.assert_called_once()
    assert [s["recipient_user_id"] for s in _sent(client)] == ["m1", "m2"]
    assert result["published"] == 2
    assert "team" in _sent(client)[0]["body"]


def test_team_recipients_are_capped_at_200_deterministically():
    ids = [f"m{i:04d}" for i in range(500)][::-1]
    with patch.object(bridge, "list_team_member_ids", return_value=ids):
        result, client = _run(grantee={"kind": "team", "id": "team-1"})
    assert result["published"] == 200
    assert _sent(client)[0]["recipient_user_id"] == "m0000"
    assert _sent(client)[-1]["recipient_user_id"] == "m0199"


def test_an_unresolvable_team_notifies_nobody():
    with patch.object(bridge, "list_team_member_ids", return_value=[]):
        result, client = _run(grantee={"kind": "team", "id": "team-1"})
    assert result["published"] == 0 and client.put_events.call_count == 0


def test_tenant_grantee_notifies_nobody():
    with patch.object(bridge, "list_team_member_ids") as members:
        result, client = _run(grantee={"kind": "tenant", "id": "tenant-a"})
    assert result["published"] == 0 and client.put_events.call_count == 0
    members.assert_not_called()


def test_revocation_is_not_notified():
    result, client = _run("CollectionGrantRevoked")
    assert result["published"] == 0 and client.put_events.call_count == 0


def test_a_malformed_detail_is_skipped_not_failed():
    result, client = _run(collection_id="")
    assert result["published"] == 0 and result["batchItemFailures"] == []


def test_idempotency_key_is_stable_across_bus_envelope_ids():
    from bridge_common import unwrap_records

    a = unwrap_records(_envelope())[0]
    other = _envelope()
    other["id"] = "another-bus-id"
    b = unwrap_records(other)[0]
    c = unwrap_records({**_envelope(), "detail": _detail(event_id="ev-2")})[0]
    assert a.source_event_id == b.source_event_id != c.source_event_id


def test_delivery_failure_fails_only_that_sqs_record():
    event = {
        "Records": [
            {"messageId": "m-1", "body": json.dumps(_envelope())},
            {"messageId": "m-2", "body": json.dumps(_envelope(event_id="ev-2"))},
        ]
    }
    with capture_deliveries(fail_on_call=1):
        result = bridge.handler(event, MagicMock())
    assert result["batchItemFailures"] == [{"itemIdentifier": "m-1"}]
    assert result["published"] == 1


def test_the_golden_contract_fixture_is_consumed():
    """The conformance command's contract check: the registry's golden event notifies its grantee."""
    from pathlib import Path

    root = next(p for p in Path(__file__).resolve().parents if (p / "contracts").is_dir())
    golden = json.loads(
        (root / "contracts/events/fixtures/collection-granted.valid.json").read_text()
    )
    golden["time"] = "2026-12-08T10:00:00Z"
    with capture_deliveries() as client:
        result = bridge.handler(golden, MagicMock())
    assert result["published"] == 1
    (sent,) = _sent(client)
    assert sent["recipient_user_id"] == "user-456"
    assert sent["action_url"] == "/collections/col-01J9A0B1C2"
