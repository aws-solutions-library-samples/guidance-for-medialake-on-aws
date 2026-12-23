"""C2 client: context fetch, ordered ingest, the pause flush and the payload limits.

Every body the client sends is validated against the shared contract schemas
(contracts/agent-runtime), so a drift between the runtime and the API fails here.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from c2_client import BATCH_MAX_BYTES, INLINE_PAYLOAD_MAX_BYTES, C2Client, C2Error
from referencing import Registry
from referencing.jsonschema import DRAFT202012
from run_redactor import RunRedactor

_CONTRACTS = Path(__file__).resolve().parents[5] / "contracts"


def _registry() -> Registry:
    resources = []
    for path in _CONTRACTS.rglob("*.schema.json"):
        if "node_modules" in path.parts:
            continue
        doc = json.loads(path.read_text())
        resources.append((doc["$id"], DRAFT202012.create_resource(doc)))
    return Registry().with_resources(resources)


_BATCH = jsonschema.Draft202012Validator(
    {"$ref": "https://example.com/contracts/agent-runtime/ingest-batch.schema.json"},
    registry=_registry(),
)

_CONTEXT = {
    "runId": "run-1",
    "kind": "chat",
    "sessionId": "s-1",
    "actor": {"type": "user", "id": "u-1", "onBehalfOf": None},
    "agentVersion": {
        "agentId": "a-1",
        "version": "1",
        "digest": "sha256:x",
        "instructions": "Help.",
        "skills": [],
    },
    "model": {
        "modelProfileId": "mp-1",
        "providerModelId": "anthropic.claude",
        "fallbackProviderModelIds": [],
    },
    "tools": {"gatewayUrl": "https://gw", "allowedGatewayToolNames": []},
    "history": {"fromSequence": 0, "messages": []},
    "limits": {"deadline": "2099-01-01T00:00:00Z", "maxInvocations": 10},
    "ingest": {"nextBatchSequence": 2, "nextEventSequence": 7},
}


class FakeTransport:
    """Answers context, then accepts every batch unless told otherwise."""

    def __init__(self, answers=None):
        self.calls: list[tuple[str, dict, dict]] = []
        self._answers = list(answers or [])

    def post(self, path, body, headers):
        self.calls.append((path, json.loads(json.dumps(body)), dict(headers)))
        if self._answers:
            answer = self._answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        if path.endswith("/context"):
            return 200, {"data": _CONTEXT}
        last = body["events"][-1]["sequence"] if body.get("events") else -1
        return 202, {"data": {"acceptedThroughSequence": last, "runStatus": "running"}}

    def batches(self):
        return [(body, headers) for path, body, headers in self.calls if path.endswith("/events")]


def _client(transport=None, **kw):
    transport = transport or FakeTransport()
    return C2Client(
        transport,
        "run-1",
        redactor=kw.pop("redactor", RunRedactor()),
        clock=lambda: "2026-10-28T00:00:00Z",
        **kw,
    ), transport


def test_context_fetch():
    client, transport = _client()
    context = client.fetch_context("user.jwt.token-value")
    assert context["agentVersion"]["instructions"] == "Help."
    path, body, headers = transport.calls[0]
    assert path == "/agents/runs/run-1/context"
    assert headers == {"X-ML-Forwarded-Token": "user.jwt.token-value"}
    # The cursors continue where the context says (a resumed run).
    assert (client.next_event_sequence, client.next_batch_sequence) == (7, 2)


def test_context_fetch_refusal_is_raised():
    client, _ = _client(FakeTransport([(403, {"error": {"code": "ACTOR_MISMATCH"}})]))
    with pytest.raises(C2Error) as exc:
        client.fetch_context("token-value")
    assert (exc.value.status, exc.value.code) == (403, "ACTOR_MISMATCH")


def test_ingest_batches_in_order():
    client, transport = _client()
    client.fetch_context("token-value")
    client.add_event("RunStarted", trace_id="t", span_id="s")
    client.add_message(
        "assistant",
        [{"id": "p1", "type": "text", "version": "1.0.0", "payload": {"text": "hi"}}],
        model_profile_id="mp-1",
    )
    client.add_usage("anthropic.claude", 100, 20)
    client.flush()
    client.add_event("MessageCompleted", trace_id="t", span_id="s")
    client.flush(terminal={"status": "completed", "reason": None})

    batches = transport.batches()
    assert [b["batchSequence"] for b, _ in batches] == [2, 3]
    assert [h["Idempotency-Key"] for _, h in batches] == ["run-1:2", "run-1:3"]
    sequences = [e["sequence"] for b, _ in batches for e in b["events"]]
    assert sequences == [7, 8]
    assert "terminal" not in batches[0][0] and batches[1][0]["terminal"]["status"] == "completed"
    for body, _ in batches:
        _BATCH.validate(body)


def test_retries_keep_the_same_key_and_body():
    answers = [(200, {"data": _CONTEXT}), (503, {}), TimeoutError(), None]
    transport = FakeTransport(answers[:3])
    client, _ = _client(transport)
    client.fetch_context("token-value")
    client.add_event("RunStarted")
    client.flush()
    batches = transport.batches()
    assert len(batches) == 3
    assert len({json.dumps(b, sort_keys=True) for b, _ in batches}) == 1
    assert len({h["Idempotency-Key"] for _, h in batches}) == 1


def test_a_sequence_gap_resends_from_the_expected_sequence():
    gap = (409, {"error": {"code": "SEQUENCE_GAP", "details": {"expectedSequence": 8}}})
    transport = FakeTransport([(200, {"data": _CONTEXT}), gap])
    client, _ = _client(transport)
    client.fetch_context("token-value")
    for _ in range(3):
        client.add_event("MessageCompleted")
    client.flush()
    first, second = transport.batches()
    assert [e["sequence"] for e in first[0]["events"]] == [7, 8, 9]
    assert [e["sequence"] for e in second[0]["events"]] == [8, 9]


def test_a_cancelled_answer_stops_the_run():
    transport = FakeTransport(
        [
            (200, {"data": _CONTEXT}),
            (202, {"data": {"acceptedThroughSequence": 7, "runStatus": "cancelled"}}),
        ]
    )
    client, _ = _client(transport)
    client.fetch_context("token-value")
    client.add_event("RunStarted")
    client.flush()
    assert client.cancelled is True


def test_pause_flush_one_interrupt_BR10_1():
    client, transport = _client()
    client.fetch_context("token-value")
    client.add_message(
        "assistant",
        [{"id": "p1", "type": "tool.call", "version": "1.0.0", "payload": {"toolCallId": "c1"}}],
    )
    client.pause_flush(
        "ApprovalRequested", {"summary": "delete 3 assets"}, interrupt_id="act-1", action_id="act-1"
    )
    ((body, _),) = transport.batches()
    interrupts = [
        e
        for e in body["events"]
        if e["type"] in ("ApprovalRequested", "AuthorizationRequired", "InputRequired")
    ]
    assert len(interrupts) == 1 and interrupts[0]["interruptId"] == "act-1"
    assert body["messages"][0]["parts"][0]["type"] == "tool.call"
    _BATCH.validate(body)

    # Two interrupt events in one pause are refused.
    client.add_event("InputRequired", interrupt_id="int-2")
    with pytest.raises(ValueError):
        client.pause_flush("ApprovalRequested", {}, interrupt_id="act-3")
    with pytest.raises(ValueError):
        client.pause_flush("MessageCompleted", {}, interrupt_id="x")


def test_64kb_and_1mb_limits_BR16():
    stored: list[bytes] = []
    client, transport = _client(
        offload=lambda body: stored.append(body) or "agent-runs/t-1/run-1/events/7.json"
    )
    client.fetch_context("token-value")
    big = {"blob": "x" * (INLINE_PAYLOAD_MAX_BYTES + 10)}
    event = client.add_event("ToolInvocationCompleted", big)
    assert event["payload"] == {} and event["payloadRef"].startswith("agent-runs/t-1/run-1/")
    assert event["payloadDigest"].startswith("sha256:") and len(stored) == 1

    # Many medium payloads split into batches that each stay under 1 MB.
    for _ in range(40):
        client.add_event("MessageCompleted", {"text": "y" * 60_000})
    client.flush()
    sizes = [len(json.dumps(b, separators=(",", ":")).encode()) for b, _ in transport.batches()]
    assert len(sizes) >= 3 and max(sizes) <= BATCH_MAX_BYTES
    sequences = [e["sequence"] for b, _ in transport.batches() for e in b["events"]]
    assert sequences == list(range(7, 7 + 41))

    no_store, _ = _client()
    no_store.fetch_context("token-value")
    with pytest.raises(C2Error):
        no_store.add_event("ToolInvocationCompleted", big)


def test_registered_values_never_leave_the_runtime_T23():
    redactor = RunRedactor()
    client, transport = _client(redactor=redactor, offload=lambda _body: "agent-runs/t/r/x.json")
    client.fetch_context("secret-user-token")
    client.add_event("ToolInvocationCompleted", {"echo": "header was secret-user-token"})
    client.flush()
    ((body, _),) = transport.batches()
    assert "secret-user-token" not in json.dumps(body)
    assert "[REDACTED]" in json.dumps(body)
