"""C2: the runtime's context fetch and ingest (contract C2).

The runtime is invoked with ``{ runId }`` only. It asks Media Lake for the run's
context (``POST /agents/runs/{runId}/context``), and records what happens as
ordered batches of events, messages and model usage
(``POST /agents/runs/{runId}/events``).

Rules kept here:

* Event ``sequence`` is contiguous across batches and ``batchSequence`` counts
  0, 1, 2 ... per run, both starting where the context's ``ingest`` says.
* A batch is at most 1 MB and an inline payload at most 64 KB:
  a larger payload goes to the run store and the event carries its reference
  and SHA-256 digest; a run-store body that still carries a registered value is
  refused.
* Each batch is posted with ``Idempotency-Key: {runId}:{batchSequence}`` and
  retried with the same key on 429, 503 and timeouts; ``409 SEQUENCE_GAP``
  resends from ``expectedSequence``; ``413`` splits the batch.
* Before a pause the runtime flushes everything and exactly one
  ApprovalRequested, AuthorizationRequired or InputRequired event, and waits
  for the batch to be accepted (``pause_flush``).
* ``runStatus`` cancelled in an answer stops the run (``cancelled``).

Every string in an event or message is scrubbed of the run's registered values
before it leaves the container.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from run_redactor import RunRedactor

INLINE_PAYLOAD_MAX_BYTES = 64 * 1024
BATCH_MAX_BYTES = 1024 * 1024
RETRYABLE_STATUSES = frozenset({429, 503})
MAX_ATTEMPTS = 4

INTERRUPT_EVENTS = frozenset({"ApprovalRequested", "AuthorizationRequired", "InputRequired"})
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "partial", "outcome-unknown"})


class Transport(Protocol):
    """A SigV4-signed POST to the agents API; answers ``(status, json body)``.

    Raises ``TimeoutError`` on a timeout, which the client retries like a 503.
    """

    def post(
        self, path: str, body: dict[str, Any], headers: dict[str, str]
    ) -> tuple[int, dict[str, Any]]: ...


class C2Error(Exception):
    """A C2 call failed in a way the runtime cannot recover from by retrying."""

    def __init__(self, status: int, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.status = status
        self.code = code


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":"), default=str).encode("utf-8"))


def _error(status: int, body: dict[str, Any]) -> C2Error:
    err = (body or {}).get("error") or {}
    return C2Error(status, str(err.get("code") or status), "C2 call refused")


@dataclass
class _Pending:
    events: list[dict[str, Any]] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)
    usage: list[dict[str, Any]] = field(default_factory=list)


class C2Client:
    """One run's C2 session: the context, then ordered ingest."""

    def __init__(
        self,
        transport: Transport,
        run_id: str,
        *,
        redactor: RunRedactor,
        offload: Callable[[bytes], str] | None = None,
        clock: Callable[[], str] = _now,
    ) -> None:
        self._transport = transport
        self.run_id = run_id
        self._redactor = redactor
        self._offload = offload
        self._clock = clock
        self._pending = _Pending()
        self.next_event_sequence = 0
        self.next_batch_sequence = 0
        self.accepted_through = -1
        self.run_status: str | None = None

    # ------------------------------------------------------------- context

    def fetch_context(self, forwarded_token: str) -> dict[str, Any]:
        """``POST /agents/runs/{runId}/context`` with the run's token.

        The token is registered with the redactor before the call, so no later
        log line or event can carry it. The ingest cursors start where the
        context says, which is how a resumed run continues its sequences.
        """
        self._redactor.register(forwarded_token)
        status, body = self._call(
            f"/agents/runs/{self.run_id}/context", {}, {"X-ML-Forwarded-Token": forwarded_token}
        )
        if status != 200:
            raise _error(status, body)
        context = body.get("data", body)
        cursors = context.get("ingest") or {}
        self.next_event_sequence = int(cursors.get("nextEventSequence", 0))
        self.next_batch_sequence = int(cursors.get("nextBatchSequence", 0))
        self.accepted_through = self.next_event_sequence - 1
        return context

    # ------------------------------------------------------------- recording

    @property
    def cancelled(self) -> bool:
        """The run was cancelled: the adapter stops at the first such answer."""
        return self.run_status == "cancelled"

    def add_event(
        self,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        trace_id: str = "",
        span_id: str = "",
        action_id: str | None = None,
        interrupt_id: str | None = None,
        relayed_from: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        event: dict[str, Any] = {
            "sequence": self.next_event_sequence,
            "type": event_type,
            "occurredAt": self._clock(),
            "traceId": trace_id,
            "spanId": span_id,
            "actionId": action_id,
            "interruptId": interrupt_id,
            "relayedFrom": relayed_from,
        }
        event.update(self._payload_fields(self._redactor.scrub_json(payload or {})))
        self.next_event_sequence += 1
        self._pending.events.append(event)
        return event

    def add_message(
        self, role: str, parts: list[dict[str, Any]], *, model_profile_id: str | None = None
    ) -> None:
        if role not in ("assistant", "tool"):
            raise ValueError("the runtime records assistant and tool messages only")
        self._pending.messages.append(
            {
                "role": role,
                "parts": self._redactor.scrub_json(parts),
                "modelProfileId": model_profile_id,
            }
        )

    def add_usage(self, provider_model_id: str, input_tokens: int, output_tokens: int) -> None:
        self._pending.usage.append(
            {
                "providerModelId": provider_model_id,
                "inputTokens": int(input_tokens),
                "outputTokens": int(output_tokens),
                "occurredAt": self._clock(),
            }
        )

    def _payload_fields(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Inline up to 64 KB; larger goes to the run store by reference."""
        if _size(payload) <= INLINE_PAYLOAD_MAX_BYTES:
            return {"payload": payload, "payloadRef": None, "payloadDigest": None}
        if self._offload is None:
            raise C2Error(
                413, "PAYLOAD_TOO_LARGE", "an event payload over 64 KB needs the run store"
            )
        body = json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")
        self._redactor.assert_safe_to_store(body)
        ref = self._offload(body)
        return {
            "payload": {},
            "payloadRef": ref,
            "payloadDigest": "sha256:" + hashlib.sha256(body).hexdigest(),
        }

    # ------------------------------------------------------------- flushing

    def flush(self, *, terminal: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Post everything pending, in batches of at most 1 MB.

        ``terminal`` (status and reason) rides on the last batch only. Answers
        the last IngestAccepted, or None when nothing was pending.
        """
        if terminal is not None and terminal.get("status") not in TERMINAL_STATUSES:
            raise ValueError(f"not a terminal status: {terminal.get('status')}")
        pending, self._pending = self._pending, _Pending()
        if not (pending.events or pending.messages or pending.usage or terminal):
            return None
        answer = None
        for batch in self._split(pending, terminal):
            answer = self._post_batch(batch)
            if self.cancelled:
                break
        return answer

    def pause_flush(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        interrupt_id: str,
        action_id: str | None = None,
        relayed_from: dict[str, Any] | None = None,
        trace_id: str = "",
        span_id: str = "",
    ) -> dict[str, Any]:
        """Flush before a pause, with exactly one interrupt event.

        The caller has already added the assistant message carrying the pending
        tool.call part. The batch must be accepted before RUN_FINISHED is sent,
        so this raises rather than returning when it is not.
        """
        if event_type not in INTERRUPT_EVENTS:
            raise ValueError(f"{event_type} is not an interrupt event")
        if any(e["type"] in INTERRUPT_EVENTS for e in self._pending.events):
            raise ValueError("a pause flush carries exactly one interrupt event")
        self.add_event(
            event_type,
            payload,
            interrupt_id=interrupt_id,
            action_id=action_id,
            relayed_from=relayed_from,
            trace_id=trace_id,
            span_id=span_id,
        )
        answer = self.flush()
        if answer is None:
            raise C2Error(500, "INGEST_NOT_ACCEPTED", "the pause flush was not accepted")
        return answer

    def _split(self, pending: _Pending, terminal: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Pack events, then messages, then usage into batches under 1 MB."""
        items: list[tuple[str, dict[str, Any]]] = (
            [("events", e) for e in pending.events]
            + [("messages", m) for m in pending.messages]
            + [("usage", u) for u in pending.usage]
        )
        batches: list[dict[str, Any]] = []
        current: dict[str, Any] = {"events": []}
        overhead = _size({"batchSequence": 0, "events": [], "terminal": terminal or {}})
        size = overhead
        for kind, item in items:
            item_size = _size(item) + 1
            if item_size + overhead > BATCH_MAX_BYTES:
                raise C2Error(413, "PAYLOAD_TOO_LARGE", "one item is larger than an ingest batch")
            if size + item_size > BATCH_MAX_BYTES and any(current.values()):
                batches.append(current)
                current, size = {"events": []}, overhead
            current.setdefault(kind, []).append(item)
            size += item_size
        batches.append(current)
        if terminal is not None:
            batches[-1]["terminal"] = terminal
        return batches

    def _post_batch(self, batch: dict[str, Any]) -> dict[str, Any]:
        body = {"batchSequence": self.next_batch_sequence, **batch}
        key = f"{self.run_id}:{self.next_batch_sequence}"
        status, answer = self._call(
            f"/agents/runs/{self.run_id}/events", body, {"Idempotency-Key": key}
        )
        if status == 409 and ((answer.get("error") or {}).get("code") == "SEQUENCE_GAP"):
            # Media Lake already has everything below expectedSequence: resend the
            # rest. A gap that removes nothing would loop, so it is an error.
            expected = int(
                ((answer.get("error") or {}).get("details") or {}).get("expectedSequence", -1)
            )
            events = batch.get("events", [])
            resend = [e for e in events if e["sequence"] >= expected]
            if expected < 0 or len(resend) == len(events):
                raise _error(status, answer)
            self.accepted_through = expected - 1
            return self._post_batch({**batch, "events": resend})
        if status == 413:
            return self._post_split(batch)
        if status != 202 and status != 200:
            raise _error(status, answer)
        accepted = answer.get("data", answer)
        self.next_batch_sequence += 1
        self.accepted_through = int(accepted.get("acceptedThroughSequence", self.accepted_through))
        self.run_status = accepted.get("runStatus", self.run_status)
        return accepted

    def _post_split(self, batch: dict[str, Any]) -> dict[str, Any]:
        events = batch.get("events", [])
        if len(events) < 2 and not (batch.get("messages") or batch.get("usage")):
            raise C2Error(413, "PAYLOAD_TOO_LARGE", "the batch cannot be split further")
        half = max(1, len(events) // 2)
        first = {"events": events[:half]}
        rest = {k: v for k, v in batch.items() if k != "events"}
        rest["events"] = events[half:]
        self._post_batch(first)
        return self._post_batch(rest)

    def _call(
        self, path: str, body: dict[str, Any], headers: dict[str, str]
    ) -> tuple[int, dict[str, Any]]:
        """POST with the same body and key on 429, 503 and timeouts."""
        last: tuple[int, dict[str, Any]] = (503, {})
        for _ in range(MAX_ATTEMPTS):
            try:
                status, answer = self._transport.post(path, body, headers)
            except TimeoutError:
                last = (503, {})
                continue
            if status in RETRYABLE_STATUSES:
                last = (status, answer)
                continue
            return status, answer or {}
        return last
