"""The LangGraph adapter against the canonical contract.

The same checks the Strands adapter passes in
``interface-agent/1.0.0/tests/test_adapter_conformance.py``: the C2 context fetch,
ordered idempotent ingest that validates against the shared schema, the pause flush
with exactly one interrupt event, and stopping at a cancellation.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from adapter import RunAdapter, conformance_failures
from conftest import BATCH, CONTEXT, FakeTransport
from lg_adapter import LangGraphRunAdapter

SHARED = ("adapter.py", "c2_client.py", "run_redactor.py", "model_pin.py", "c3_profile.py")
_HERE = Path(__file__).resolve().parents[1] / "src"
_STRANDS = Path(__file__).resolve().parents[3] / "interface-agent" / "1.0.0" / "src"


def _make(transport: FakeTransport) -> RunAdapter:
    return LangGraphRunAdapter(transport, "run-1", clock=lambda: "2026-11-11T00:00:00Z")


@pytest.mark.parametrize("name", SHARED)
def test_the_contract_modules_are_the_interface_agents(name):
    # One contract, two runtimes: a change to one copy must reach the other.
    assert (_HERE / name).read_text() == (_STRANDS / name).read_text(), name


def test_the_adapter_implements_the_contract():
    adapter = _make(FakeTransport())
    assert isinstance(adapter, RunAdapter)
    assert conformance_failures(adapter) == []


def test_context_fetch_conforms():
    transport = FakeTransport()
    adapter = _make(transport)
    context = adapter.fetch_context("token-value")
    assert context["runId"] == CONTEXT["runId"]
    path, _, headers = transport.calls[0]
    assert path == "/agents/runs/run-1/context"
    assert headers == {"X-ML-Forwarded-Token": "token-value"}


def test_ingest_conforms():
    transport = FakeTransport()
    adapter = _make(transport)
    adapter.fetch_context("token-value")
    adapter.add_event("RunStarted")
    adapter.add_message(
        "assistant",
        [{"id": "p1", "type": "text", "version": "1.0.0", "payload": {"text": "hi"}}],
        model_profile_id="mp-1",
    )
    adapter.add_usage("anthropic.claude", 10, 2)
    adapter.flush(terminal={"status": "completed", "reason": None})
    batches = transport.batches()
    assert batches and batches[-1][0]["terminal"]["status"] == "completed"
    sequences = [e["sequence"] for body, _ in batches for e in body["events"]]
    assert sequences == sorted(sequences)
    assert sequences[0] == CONTEXT["ingest"]["nextEventSequence"]
    for body, headers in batches:
        BATCH.validate(body)
        assert headers["Idempotency-Key"] == f"run-1:{body['batchSequence']}"


def test_pause_resume_conforms():
    transport = FakeTransport()
    adapter = _make(transport)
    adapter.fetch_context("token-value")
    adapter.pause_flush("InputRequired", {"message": "Which one?"}, interrupt_id="int-1")
    ((body, _),) = transport.batches()
    interrupts = [
        e
        for e in body["events"]
        if e["type"] in ("ApprovalRequested", "AuthorizationRequired", "InputRequired")
    ]
    assert [e["interruptId"] for e in interrupts] == ["int-1"]
    BATCH.validate(body)
    resumed = _make(FakeTransport())
    resumed.fetch_context("token-value")
    assert resumed.next_event_sequence == CONTEXT["ingest"]["nextEventSequence"]


def test_cancellation_conforms():
    transport = FakeTransport(
        [
            (200, {"data": CONTEXT}),
            (202, {"data": {"acceptedThroughSequence": 7, "runStatus": "cancelled"}}),
        ]
    )
    adapter = _make(transport)
    adapter.fetch_context("token-value")
    adapter.add_event("RunStarted")
    adapter.flush()
    assert adapter.cancelled is True


def test_the_adapter_names_its_framework():
    # Recorded on the runtime side only; the Router never reads it.
    assert LangGraphRunAdapter.FRAMEWORK == "langgraph"
