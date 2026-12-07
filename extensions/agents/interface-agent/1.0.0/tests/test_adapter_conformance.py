"""The canonical runtime adapter contract, and the Strands runtime's conformance.

any framework's runtime joins the Fabric by implementing ``adapter.RunAdapter``:
the C2 context fetch, ordered ingest with the C3 parts it records, the pause flush
(exactly one interrupt event), and stopping at a cancellation. Each check here is a
plain function over an adapter factory, so a second framework's adapter
runs the same suite by adding its factory to ``ADAPTERS``.

Every ingest body is validated against the shared contract schema
(contracts/agent-runtime/ingest-batch.schema.json).
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from adapter import RunAdapter, conformance_failures
from c2_client import C2Client
from run_redactor import RunRedactor
from test_c2_client import _BATCH, _CONTEXT, FakeTransport


def _strands(transport: FakeTransport) -> RunAdapter:
    return C2Client(
        transport, "run-1", redactor=RunRedactor(), clock=lambda: "2026-10-28T00:00:00Z"
    )


ADAPTERS: dict[str, Callable[[FakeTransport], RunAdapter]] = {"strands": _strands}


@pytest.fixture(params=sorted(ADAPTERS))
def make(request):
    return ADAPTERS[request.param]


def test_the_adapter_implements_the_contract(make):
    adapter = make(FakeTransport())
    assert isinstance(adapter, RunAdapter)
    assert conformance_failures(adapter) == []


def test_context_fetch_conforms(make):
    transport = FakeTransport()
    adapter = make(transport)
    context = adapter.fetch_context("token-value")
    assert context["runId"] == _CONTEXT["runId"]
    path, _, headers = transport.calls[0]
    assert path == "/agents/runs/run-1/context"
    assert headers == {"X-ML-Forwarded-Token": "token-value"}


def test_ingest_conforms(make):
    transport = FakeTransport()
    adapter = make(transport)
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
    assert (
        sequences == sorted(sequences) and sequences[0] == _CONTEXT["ingest"]["nextEventSequence"]
    )
    for body, headers in batches:
        _BATCH.validate(body)
        assert headers["Idempotency-Key"] == f"run-1:{body['batchSequence']}"


def test_pause_resume_conforms(make):
    transport = FakeTransport()
    adapter = make(transport)
    adapter.fetch_context("token-value")
    adapter.pause_flush("InputRequired", {"message": "Which one?"}, interrupt_id="int-1")
    ((body, _),) = transport.batches()
    interrupts = [
        e
        for e in body["events"]
        if e["type"] in ("ApprovalRequested", "AuthorizationRequired", "InputRequired")
    ]
    assert [e["interruptId"] for e in interrupts] == ["int-1"]
    _BATCH.validate(body)
    # A resume is a fresh session: the cursors continue where the context says.
    resumed = make(FakeTransport())
    resumed.fetch_context("token-value")
    assert resumed.next_event_sequence == _CONTEXT["ingest"]["nextEventSequence"]


def test_cancellation_conforms(make):
    transport = FakeTransport(
        [
            (200, {"data": _CONTEXT}),
            (202, {"data": {"acceptedThroughSequence": 7, "runStatus": "cancelled"}}),
        ]
    )
    adapter = make(transport)
    adapter.fetch_context("token-value")
    adapter.add_event("RunStarted")
    adapter.flush()
    assert adapter.cancelled is True
