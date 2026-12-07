"""The shared bridge publisher: contract fields, tenant, and failure reporting.

Every bridge delivers through
``bridge_common.publish_notification_request``, so the contract is tested once
here instead of per bridge. Covers:

* the replay-safe contract: ``schema_version``, ``source_event_id`` and
  ``source_event_time`` are carried from the incoming envelope (the idempotent
  write keys on them);
* ``tenant_id`` is the single top-level field (no duplicate under
  ``metadata``);
* a transient delivery failure PROPAGATES (the bridge is the consumer that
  persists; there is no bus publish to reject) — never swallowed as success;
* a record without an EventBridge id is REFUSED by ``unwrap_records`` rather
  than guessed (a republish mints a new envelope id, so guessing would defeat
  dedup).
"""

from __future__ import annotations

import json
import os

os.environ.setdefault("EVENT_BUS_NAME", "test-bus")

import bridge_common
from conftest import capture_deliveries
from models import NotificationPriority, NotificationType
from utils import dynamodb as _ddb  # noqa: F401  (pin config -> notifications/config)

SOURCE = bridge_common.SourceEvent(
    source_event_id="evt-123",
    source_event_time="2026-01-01T00:00:00Z",
    detail_type="PipelineDeployed",
    detail={"tenant_id": "tenant-a"},
)


def _publish():
    return bridge_common.publish_notification_request(
        bus_name="test-bus",
        source=SOURCE,
        tenant_id="tenant-a",
        recipient_user_id="user-1",
        notification_type=NotificationType.JOB_COMPLETED,
        priority=NotificationPriority.NORMAL,
        title="Title",
        body="Body",
        action_url="/somewhere",
        metadata={"subject_id": "s-1"},
        correlation_id="corr-1",
    )


def test_request_carries_contract_and_single_tenant_field():
    with capture_deliveries() as client:
        assert _publish() is True

    (entry,) = client.put_events.call_args.kwargs["Entries"]
    detail = json.loads(entry["Detail"])
    assert detail["schema_version"] == 1
    assert detail["tenant_id"] == "tenant-a"
    assert detail["recipient_user_id"] == "user-1"
    assert detail["source_event_id"] == "evt-123"
    assert detail["source_event_time"] == "2026-01-01T00:00:00Z"
    # Exactly one tenant field; the correlation id rides in metadata, the tenant does not.
    assert "tenant_id" not in detail["metadata"]
    assert detail["metadata"]["correlation_id"] == "corr-1"


def test_a_transient_delivery_failure_propagates_not_swallowed_as_success():
    import pytest

    with capture_deliveries(fail_on_call=1, fail_with=RuntimeError("throttled")):
        with pytest.raises(RuntimeError):
            _publish()


def test_unwrap_direct_eventbridge_envelope():
    (src,) = bridge_common.unwrap_records(
        {
            "id": "abc",
            "time": "2026-02-02T00:00:00Z",
            "detail-type": "PipelineDeployed",
            "detail": {"pipeline_id": "p1"},
        }
    )
    assert src is not None
    assert (src.source_event_id, src.source_event_time, src.detail_type) == (
        "abc",
        "2026-02-02T00:00:00Z",
        "PipelineDeployed",
    )
    assert src.sqs_message_id is None


def test_unwrap_sqs_batch_keeps_message_ids_and_refuses_bad_records():
    good = {"id": "e1", "time": "t", "detail-type": "X", "detail": {}}
    no_id = {"time": "t", "detail-type": "X", "detail": {}}
    out = bridge_common.unwrap_records(
        {
            "Records": [
                {"messageId": "m1", "body": json.dumps(good)},
                {"messageId": "m2", "body": json.dumps(no_id)},
                {"messageId": "m3", "body": "not json"},
            ]
        }
    )
    assert out[0] is not None and out[0].sqs_message_id == "m1"
    assert out[1] is None  # id-less: refused, never guessed
    assert out[2] is None  # unparseable


def test_require_bus_name_raises_instead_of_returning_500():
    import pytest

    with pytest.raises(RuntimeError):
        bridge_common.require_bus_name("")
    assert bridge_common.require_bus_name("b") == "b"


def _sqs(envelope: dict) -> dict:
    return {"Records": [{"messageId": "m1", "body": json.dumps(envelope)}]}


def test_occurrence_id_does_not_depend_on_which_bus_delivered_it():
    """The V2 bus and the classic bus behind the bridge give one event two
    envelope ids. Keyed on detail.event_id, both deliveries dedup to one."""
    detail = {"pipeline_id": "p1", "event_id": "ev-1"}
    on_v2 = {
        "id": "v2-assigned",
        "time": "t",
        "source": "media-lake.pipelines",
        "detail-type": "PipelineDeployed",
        "detail": detail,
    }
    on_classic = {**on_v2, "id": "classic-assigned"}
    (a,) = bridge_common.unwrap_records(_sqs(on_v2))
    (b,) = bridge_common.unwrap_records(_sqs(on_classic))
    assert a is not None and b is not None
    assert a.source_event_id == b.source_event_id
    assert a.source_event_id not in ("v2-assigned", "classic-assigned", "ev-1")


def test_a_forwarded_event_with_its_upstream_event_id_is_a_different_occurrence():
    """A forwarder keeps the upstream event_id on what it re-emits."""
    base = {
        "id": "x",
        "time": "t",
        "source": "media-lake.pipelines",
        "detail": {"event_id": "ev-1"},
    }
    (a,) = bridge_common.unwrap_records(_sqs({**base, "detail-type": "PipelineCreated"}))
    (b,) = bridge_common.unwrap_records(_sqs({**base, "detail-type": "PipelineDeployed"}))
    assert a.source_event_id != b.source_event_id


def test_without_a_platform_event_id_the_envelope_id_is_used():
    (src,) = bridge_common.unwrap_records(
        _sqs({"id": "abc", "time": "t", "source": "s", "detail-type": "X", "detail": {}})
    )
    assert src.source_event_id == "abc"
