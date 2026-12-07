"""Agents outbox-relay worker — publish the stream-dispatched outbox rows.

The relay is the single publish point for every agents event: the
stream dispatcher forwards each outbox INSERT here, and this worker publishes it
to the deployment bus and stamps ``publishedAt`` on the source row. What matters:
the published event keeps the stored detail unchanged and is signed
``media-lake.agents``, the ``publishedAt`` stamp names the exact source row, and
the handler reads its SQS queue with a partial-batch response.

"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_WORKER = Path(__file__).resolve().parents[3] / "src" / "agents" / "workers" / "outbox_relay"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"agents_outbox_relay_{name}", _WORKER / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def logic():
    module = _load("logic")
    try:
        yield module
    finally:
        sys.modules.pop("agents_outbox_relay_logic", None)


def _outbox_row(**overrides):
    row = {
        "PK": "TENANT#t-1",
        "SK": "OUTBOX#evt-1",
        "record_type": "fabric_outbox",
        "tenant_id": "t-1",
        "event_id": "evt-1",
        "detail_type": "AgentTaskCompleted",
        "detail": {
            "tenant_id": "t-1",
            "event_id": "evt-1",
            "correlation_id": "corr-1",
            "performed_by": "pipeline:p-1",
            "schema_version": "2",
            "occurred_at": "2026-10-25T00:00:00Z",
            "run_id": "run-1",
            "status": "completed",
        },
    }
    row.update(overrides)
    return row


class TestBuildEvent:
    def test_event_is_signed_media_lake_agents(self, logic) -> None:
        event = logic.build_event(_outbox_row())
        assert event["source"] == "media-lake.agents"
        assert event["detail-type"] == "AgentTaskCompleted"

    def test_stored_detail_is_copied_unchanged(self, logic) -> None:
        row = _outbox_row()
        event = logic.build_event(row)
        assert event["detail"] == row["detail"]
        # A copy, not the same object — the relay never mutates the stored row.
        event["detail"]["status"] = "failed"
        assert row["detail"]["status"] == "completed"

    def test_a_row_without_detail_type_is_refused(self, logic) -> None:
        row = _outbox_row()
        del row["detail_type"]
        with pytest.raises(ValueError):
            logic.build_event(row)


class TestPublishedAtStamp:
    def test_publish_sets_published_at(self, logic) -> None:
        """The stamp names the exact source row and carries publishedAt."""
        stamp = logic.stamp_published(_outbox_row(), published_at="2026-10-25T01:00:00Z")
        assert stamp["PK"] == "TENANT#t-1"
        assert stamp["SK"] == "OUTBOX#evt-1"
        assert stamp["published_at"] == "2026-10-25T01:00:00Z"

    def test_a_row_without_keys_cannot_be_stamped(self, logic) -> None:
        row = _outbox_row()
        del row["SK"]
        with pytest.raises(ValueError):
            logic.stamp_published(row, published_at="2026-10-25T01:00:00Z")


class TestParse:
    def test_a_json_string_body_is_parsed(self, logic) -> None:
        parsed = logic.parse_outbox_body(json.dumps(_outbox_row()))
        assert parsed["event_id"] == "evt-1"

    def test_a_dict_body_is_returned_as_is(self, logic) -> None:
        row = _outbox_row()
        assert logic.parse_outbox_body(row) is row


class TestHandler:
    @pytest.fixture
    def handler_module(self):
        # handler.py loads as a flat Lambda module: ``from logic import ...``.
        # Register the worker's own logic under the bare name ``logic`` for the
        # duration of the load, then drop it so no sibling worker's logic leaks.
        logic_module = _load("logic")
        saved = sys.modules.get("logic")
        sys.modules["logic"] = logic_module
        try:
            module = _load("handler")
            yield module
        finally:
            sys.modules.pop("agents_outbox_relay_handler", None)
            sys.modules.pop("agents_outbox_relay_logic", None)
            if saved is not None:
                sys.modules["logic"] = saved
            else:
                sys.modules.pop("logic", None)

    def test_handler_reads_queue(self, handler_module, monkeypatch, lambda_context) -> None:
        """One SQS record is published and its source row stamped; the batch is clean."""
        published: list = []
        stamped: list = []
        monkeypatch.setattr(handler_module, "_publish", lambda event: published.append(event))
        monkeypatch.setattr(handler_module, "_stamp", lambda stamp: stamped.append(stamp))

        event = {
            "Records": [
                {"messageId": "m-1", "body": json.dumps(_outbox_row())},
            ]
        }
        result = handler_module.handler(event, lambda_context)
        assert result == {"batchItemFailures": []}
        assert len(published) == 1
        assert published[0]["detail-type"] == "AgentTaskCompleted"
        assert stamped and stamped[0]["SK"] == "OUTBOX#evt-1"

    def test_a_failed_publish_is_reported_for_redelivery(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        def _boom(event):
            raise RuntimeError("put_events failed")

        monkeypatch.setattr(handler_module, "_publish", _boom)
        monkeypatch.setattr(handler_module, "_stamp", lambda stamp: None)
        event = {"Records": [{"messageId": "m-1", "body": json.dumps(_outbox_row())}]}
        result = handler_module.handler(event, lambda_context)
        assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}

    class _Events:
        """An EventBridge client stub; ``failed`` makes it reject the entry."""

        def __init__(self, failed: bool = False) -> None:
            self.failed = failed
            self.entries: list = []

        def put_events(self, Entries):  # noqa: N803 — the SDK's spelling
            self.entries.extend(Entries)
            if self.failed:
                return {
                    "FailedEntryCount": 1,
                    "Entries": [{"ErrorCode": "InternalFailure", "ErrorMessage": "x"}],
                }
            return {"FailedEntryCount": 0, "Entries": [{"EventId": "eb-1"}]}

    def test_a_rejected_entry_is_retried_and_not_stamped(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        """put_events answers 200 with FailedEntryCount 1 for a rejected entry.
        A relay that stamped such a row published would lose it."""
        events = self._Events(failed=True)
        stamped: list = []
        monkeypatch.setenv("EVENT_BUS_NAME", "bus")
        monkeypatch.setattr(handler_module, "_events", lambda: events)
        monkeypatch.setattr(handler_module, "_stamp", lambda stamp: stamped.append(stamp))
        event = {"Records": [{"messageId": "m-1", "body": json.dumps(_outbox_row())}]}
        result = handler_module.handler(event, lambda_context)
        assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
        assert stamped == []

    def test_the_stored_envelope_goes_out_through_publish_detail(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        """The shared publisher keeps every value the row set (event_id,
        correlation_id, performed_by) and stamps the row's own tenant."""
        events = self._Events()
        monkeypatch.setenv("EVENT_BUS_NAME", "bus")
        monkeypatch.setattr(handler_module, "_events", lambda: events)
        monkeypatch.setattr(handler_module, "_stamp", lambda stamp: None)
        event = {"Records": [{"messageId": "m-1", "body": json.dumps(_outbox_row())}]}
        assert handler_module.handler(event, lambda_context) == {"batchItemFailures": []}
        (entry,) = events.entries
        detail = json.loads(entry["Detail"])
        assert (entry["Source"], entry["DetailType"]) == ("media-lake.agents", "AgentTaskCompleted")
        assert (detail["event_id"], detail["correlation_id"], detail["performed_by"]) == (
            "evt-1",
            "corr-1",
            "pipeline:p-1",
        )
        assert detail["tenant_id"] == "t-1"
        import inspect

        assert "publish_detail" in inspect.getsource(handler_module._publish)

    def test_with_an_eventsv2_bus_the_relay_publishes_there(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        """The task callback is an EventsV2 subscriber and the bridge only carries V2
        to classic, so a relay that published classic would leave every pipeline
        agent-task step waiting until its timeout."""
        from shared_utilities import events as shared_events

        sent: list = []

        class V2:
            def put_events(self, **kw):
                sent.extend(kw.get("Entries") or kw.get("entries") or [kw])
                return {"Entries": [{"EventId": "e-1"}], "FailedEntryCount": 0}

        bus = "arn:aws:events:us-east-1:123456789012:event-busv2/b/abc"
        monkeypatch.setenv("EVENT_BUS_NAME", "bus")
        monkeypatch.setenv("EVENT_BUS_ARN", bus)
        monkeypatch.setattr(shared_events, "_get_v2_client", lambda: V2())
        monkeypatch.setattr(handler_module, "_events", lambda: self._Events(failed=True))
        monkeypatch.setattr(handler_module, "_stamp", lambda stamp: None)
        event = {"Records": [{"messageId": "m-1", "body": json.dumps(_outbox_row())}]}
        assert handler_module.handler(event, lambda_context) == {"batchItemFailures": []}
        assert len(sent) == 1


class TestTheDispatcherShape:
    """The dispatcher forwards the raw stream record (found on an early deploy:
    every relay message failed with "outbox row has no detail_type")."""

    def test_a_stream_record_body_is_unwrapped_to_the_outbox_row(self, logic) -> None:
        from boto3.dynamodb.types import TypeSerializer

        ser = TypeSerializer()
        row = _outbox_row()
        record = {
            "eventName": "INSERT",
            "dynamodb": {"NewImage": {k: ser.serialize(v) for k, v in row.items()}},
        }
        parsed = logic.parse_outbox_body(json.dumps(record))
        assert parsed["detail_type"] == row["detail_type"]
        assert parsed["detail"] == row["detail"]
        assert logic.build_event(parsed)["detail-type"] == row["detail_type"]
