"""Agents stream-dispatcher worker — the one fan-out point off the table stream.

The dispatcher is the single reader that turns table-stream records into queue
messages (ISPEC "Stream readers"): an outbox INSERT goes to the relay queue, and
a TTL REMOVE goes to the cost-fact, run-archiver and deprovision final-pass
queues. What matters: the two coarse routing rules are exactly right (a bug here
loses audit events, archive rows or the erasure final pass), each record is
forwarded UNCHANGED, and the dispatcher reads no table.

"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_WORKER = Path(__file__).resolve().parents[3] / "src" / "agents" / "workers" / "stream_dispatcher"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"agents_stream_dispatcher_{name}", _WORKER / f"{name}.py"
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
        sys.modules.pop("agents_stream_dispatcher_logic", None)


def _outbox_insert():
    return {
        "eventName": "INSERT",
        "dynamodb": {
            "SequenceNumber": "seq-1",
            "Keys": {"PK": {"S": "TENANT#t-1"}, "SK": {"S": "OUTBOX#evt-1"}},
            "NewImage": {
                "record_type": {"S": "fabric_outbox"},
                "PK": {"S": "TENANT#t-1"},
                "SK": {"S": "OUTBOX#evt-1"},
            },
        },
    }


def _ttl_remove():
    return {
        "eventName": "REMOVE",
        "userIdentity": {"type": "Service", "principalId": "dynamodb.amazonaws.com"},
        "dynamodb": {
            "SequenceNumber": "seq-2",
            "Keys": {"PK": {"S": "TENANT#t-1"}, "SK": {"S": "COSTFACT#f-1"}},
            "OldImage": {"entityType": {"S": "CostFact"}},
        },
    }


def _user_insert():
    """A normal (non-outbox) INSERT — not routed anywhere."""
    return {
        "eventName": "INSERT",
        "dynamodb": {
            "SequenceNumber": "seq-3",
            "Keys": {"PK": {"S": "TENANT#t-1"}, "SK": {"S": "META"}},
            "NewImage": {"record_type": {"S": "fabric_run"}},
        },
    }


def _user_remove():
    """A REMOVE caused by a user DeleteItem, not a TTL expiry — not routed."""
    return {
        "eventName": "REMOVE",
        "userIdentity": {"type": "AssumedRole", "principalId": "AKIA:some-user"},
        "dynamodb": {"SequenceNumber": "seq-4", "OldImage": {"entityType": {"S": "CostFact"}}},
    }


class TestRouting:
    def test_routes_insert_to_relay(self, logic) -> None:
        routes = logic.route_record(_outbox_insert())
        assert routes == [logic.RELAY]

    def test_routes_ttl_remove_to_three_queues(self, logic) -> None:
        routes = logic.route_record(_ttl_remove())
        assert set(routes) == {logic.COST_FACT, logic.RUN_ARCHIVER, logic.DEPROVISION}
        assert len(routes) == 3

    def test_a_non_outbox_insert_is_not_routed(self, logic) -> None:
        assert logic.route_record(_user_insert()) == []

    def test_a_user_remove_is_not_routed(self, logic) -> None:
        """Only a TTL expiry (dynamodb.amazonaws.com) is a REMOVE we fan out."""
        assert logic.route_record(_user_remove()) == []

    def test_reads_no_table(self, logic) -> None:
        """The decision takes only the record — it never looks anything up."""
        import inspect

        sig = inspect.signature(logic.route_record)
        assert list(sig.parameters) == ["record"]
        # The source forwards the record unchanged: the dispatcher transforms
        # nothing, so the message body is the record itself.
        record = _outbox_insert()
        body = logic.message_body(record)
        assert body is record or body == record


class TestRecordTenant:
    def test_the_tenant_is_read_from_the_partition_key(self, logic) -> None:
        assert logic.record_tenant(_outbox_insert()) == "t-1"

    def test_a_key_in_a_longer_partition_still_names_its_tenant(self, logic) -> None:
        record = _outbox_insert()
        record["dynamodb"]["Keys"]["PK"] = {"S": "TENANT#t-7#SESSION#s"}
        assert logic.record_tenant(record) == "t-7"

    @pytest.mark.parametrize("keys", [{}, {"PK": {"S": "FABRIC#DUE#UNPRICED"}}, {"PK": {"S": ""}}])
    def test_a_record_with_no_tenant_partition_is_platform_scoped(self, logic, keys) -> None:
        assert logic.record_tenant({"dynamodb": {"Keys": keys}}) == logic.PLATFORM_TENANT


class TestForwardUnchanged:
    def test_the_record_is_forwarded_unchanged(self, logic) -> None:
        record = _ttl_remove()
        body = logic.message_body(record)
        assert body == record


class TestHandler:
    @pytest.fixture
    def handler_module(self):
        logic_module = _load("logic")
        saved = sys.modules.get("logic")
        sys.modules["logic"] = logic_module
        try:
            module = _load("handler")
            yield module
        finally:
            sys.modules.pop("agents_stream_dispatcher_handler", None)
            sys.modules.pop("agents_stream_dispatcher_logic", None)
            if saved is not None:
                sys.modules["logic"] = saved
            else:
                sys.modules.pop("logic", None)

    def test_handler_sends_to_the_routed_queues(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        sent: list = []
        monkeypatch.setattr(
            handler_module, "_send", lambda queue, record: sent.append((queue, record))
        )
        event = {"Records": [_outbox_insert(), _ttl_remove(), _user_insert()]}
        result = handler_module.handler(event, lambda_context)
        assert result == {"batchItemFailures": []}
        # one relay send + three TTL sends = four; the user insert routes nowhere.
        assert len(sent) == 4

    def test_send_stamps_the_records_tenant_and_forwards_the_record(
        self, handler_module, monkeypatch
    ) -> None:
        import json
        from unittest.mock import MagicMock

        client = MagicMock()
        monkeypatch.setattr(handler_module, "_sqs_client", lambda: client)
        monkeypatch.setenv("OUTBOX_RELAY_QUEUE_URL", "https://sqs/relay")
        record = _outbox_insert()
        handler_module._send("relay", record)
        kwargs = client.send_message.call_args.kwargs
        assert kwargs["QueueUrl"] == "https://sqs/relay"
        assert json.loads(kwargs["MessageBody"]) == record
        assert kwargs["MessageAttributes"]["tenant_id"]["StringValue"] == "t-1"

    def test_a_failed_send_reports_the_record_for_redelivery(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        def _boom(queue, record):
            raise RuntimeError("sqs send failed")

        monkeypatch.setattr(handler_module, "_send", _boom)
        event = {"Records": [_outbox_insert()]}
        result = handler_module.handler(event, lambda_context)
        assert result == {"batchItemFailures": [{"itemIdentifier": "seq-1"}]}


class TestRunRowsReachTheInvocationTiers:
    """Decided 2026-11-07 (A): one run is one invocation. The dispatcher stays the one
    fan-out reader of the stream (two readers per shard at most), so a written run row
    goes to the invocation projector's and indexer's queues."""

    def _run_write(self, event="MODIFY", **image):
        new = {
            "record_type": {"S": "fabric_run"},
            "run_id": {"S": "run-1"},
            "agent_id": {"S": "agent-1"},
            **image,
        }
        return {"eventName": event, "dynamodb": {"Keys": {"SK": {"S": "META"}}, "NewImage": new}}

    @pytest.mark.parametrize("event", ["INSERT", "MODIFY"])
    def test_a_written_run_row_goes_to_both_invocation_queues(self, logic, event) -> None:
        assert logic.route_record(self._run_write(event)) == [
            logic.INVOCATIONS_PROJECTOR,
            logic.INVOCATIONS_INDEXER,
        ]

    def test_a_run_without_an_agent_goes_nowhere(self, logic) -> None:
        record = self._run_write()
        del record["dynamodb"]["NewImage"]["agent_id"]
        assert logic.route_record(record) == []

    def test_other_run_partition_writes_go_nowhere(self, logic) -> None:
        record = self._run_write()
        record["dynamodb"]["Keys"]["SK"] = {"S": "EVENT#000000000001"}
        record["dynamodb"]["NewImage"]["record_type"] = {"S": "fabric_run_event"}
        assert logic.route_record(record) == []
