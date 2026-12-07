"""Fabric runs feed the invocation tiers.

One run is one invocation, keyed by the run id. The projector (to the cold
export) and the indexer (to the OpenSearch fast tier) read the run row from the
agents table stream; legacy ``INV#`` rows are no longer written by anything.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from boto3.dynamodb.types import TypeSerializer

_WORKERS = Path(__file__).resolve().parents[3] / "src" / "agents" / "workers"


@pytest.fixture(scope="module")
def projector():
    spec = importlib.util.spec_from_file_location(
        "invocations_projector.handler", _WORKERS / "invocations_projector" / "handler.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _run_row(**kw):
    row = {
        "PK": "TENANT#t-1#RUN#run-1",
        "SK": "META",
        "record_type": "fabric_run",
        "run_id": "run-1",
        "tenant_id": "t-1",
        "kind": "chat",
        "status": "completed",
        "agent_id": "m2_dev_interface_agent",
        "agent_version": "3",
        "model_profile_id": "claude-sonnet",
        "deployment_id": "dep-1",
        "session_id": "sess-1",
        "correlation_id": "corr-1",
        "actor": {"type": "user", "id": "u-1"},
        "started_at": "2026-11-07T10:00:00.000Z",
        "ended_at": "2026-11-07T10:00:12.500Z",
        "usage_summary": {
            "input_tokens": 120,
            "output_tokens": 40,
            "cost": "0.0042",
            "currency": "USD",
            "price_pending": False,
        },
    }
    row.update(kw)
    return row


def _stream(row, event="MODIFY"):
    image = {k: TypeSerializer().serialize(v) for k, v in row.items()}
    return {
        "eventName": event,
        "dynamodb": {
            "Keys": {"PK": image["PK"], "SK": image["SK"]},
            "NewImage": image,
            "SequenceNumber": "1",
        },
    }


def test_a_completed_run_is_one_succeeded_invocation(projector):
    fact = projector.to_fact(_run_row()).as_row()
    assert fact["invocation_id"] == "run-1"
    assert fact["domain"] == "agents" and fact["scope_id"] == "m2_dev_interface_agent"
    assert fact["status"] == "SUCCEEDED"
    assert fact["completed_at"].startswith("2026-11-07T10:00:12.5")
    assert fact["usage"] == {"input_tokens": 120, "output_tokens": 40}
    assert fact["cost"]["total_cost"] == "0.0042" and fact["cost"]["currency"] == "USD"
    assert fact["attributes"]["kind"] == "chat"
    assert fact["attributes"]["run_status"] == "completed"
    assert fact["caller_context"] == {"agent_id": "m2_dev_interface_agent", "session_id": "sess-1"}


@pytest.mark.parametrize(
    ("status", "conformed"),
    [
        ("running", "IN_PROGRESS"),
        ("awaiting-approval", "IN_PROGRESS"),
        ("failed", "FAILED"),
        ("cancelled", "CANCELLED"),
        ("outcome-unknown", "FAILED"),
        ("partial", "FAILED"),
    ],
)
def test_run_statuses_conform(projector, status, conformed):
    row = _run_row(status=status, terminal_reason="x")
    if conformed == "IN_PROGRESS":
        row.pop("ended_at")
    assert projector.to_fact(row).as_row()["status"] == conformed


def test_an_unpriced_run_is_marked_partially_priced(projector):
    row = _run_row()
    row["usage_summary"] = dict(row["usage_summary"], price_pending=True)
    assert projector.to_fact(row).as_row()["cost"]["status"] == "PARTIALLY_PRICED"


def test_only_run_rows_reach_the_buffer(projector):
    entries, failures = projector._entries(
        [
            _stream(_run_row()),
            _stream(_run_row(SK="EVENT#000000000001", record_type="fabric_run_event")),
            _stream({**_run_row(), "PK": "TENANT#t-1#SESSION#s", "record_type": "fabric_session"}),
        ]
    )
    assert len(entries) == 1 and failures == []


def test_a_run_without_an_agent_is_skipped(projector):
    entries, failures = projector._entries([_stream(_run_row(agent_id=None))])
    assert entries == [] and failures == []


def test_an_unprojectable_run_is_isolated(projector):
    bad = _run_row()
    bad.pop("started_at")
    entries, failures = projector._entries([_stream(_run_row()), _stream(bad)])
    assert len(entries) == 1 and failures == [{"itemIdentifier": "1"}]


def test_a_removed_run_row_is_not_projected(projector):
    entries, failures = projector._entries([_stream(_run_row(), event="REMOVE")])
    assert entries == [] and failures == []


def test_the_projector_reads_the_dispatchers_sqs_messages(projector, monkeypatch):
    """The stream keeps two readers; the dispatcher forwards run writes over SQS.
    A bad message fails by its messageId."""
    import json as _json
    from unittest.mock import MagicMock

    sent = MagicMock()
    sent.send_message_batch.return_value = {}
    monkeypatch.setattr(projector, "sqs_client", lambda: sent)
    monkeypatch.setenv("INVOCATIONS_QUEUE_URL", "https://sqs/q")
    bad = _run_row()
    bad.pop("started_at")
    event = {
        "Records": [
            {"messageId": "m-1", "body": _json.dumps(_stream(_run_row()))},
            {"messageId": "m-2", "body": _json.dumps(_stream(bad))},
        ]
    }
    result = projector.handler(event, MagicMock())
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-2"}]}
    (call,) = sent.send_message_batch.call_args_list
    assert len(call.kwargs["Entries"]) == 1
