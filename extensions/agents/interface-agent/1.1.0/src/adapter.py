"""The canonical runtime adapter contract.

A runtime on any agent framework joins the Fabric by giving the run loop one
object with this surface, bound to one run:

- ``fetch_context(forwarded_token)``: ``POST /agents/runs/{runId}/context`` (C2);
  the answer sets the ingest cursors, so a resumed run continues its sequences.
- ``add_event`` / ``add_message`` / ``add_usage``: buffer events, the C3 parts of
  assistant and tool messages, and token usage, in order.
- ``flush(terminal=None)``: post what is buffered as ordered, idempotent batches
  (``Idempotency-Key: {runId}:{batchSequence}``); ``terminal`` ends the run.
- ``pause_flush(event_type, payload, interrupt_id=..., ...)``: flush before a
  pause with exactly one interrupt event. The resume is a new session
  that fetches the context again.
- ``cancelled``: true once the API answered the run cancelled; the run loop stops.

The framework (Strands, LangGraph, ...) is behind this surface only: the Router
never takes it as an input and the browser never sees it. The Strands
runtime's implementation is ``c2_client.C2Client``;
``tests/test_adapter_conformance.py`` holds the suite every implementation passes.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

#: The members a conforming adapter has, with whether each is called.
REQUIRED: dict[str, bool] = {
    "fetch_context": True,
    "add_event": True,
    "add_message": True,
    "add_usage": True,
    "flush": True,
    "pause_flush": True,
    "cancelled": False,
    "next_event_sequence": False,
    "next_batch_sequence": False,
}


@runtime_checkable
class RunAdapter(Protocol):
    next_event_sequence: int
    next_batch_sequence: int

    def fetch_context(self, forwarded_token: str) -> dict[str, Any]: ...

    def add_event(
        self, event_type: str, payload: dict[str, Any] | None = None, **fields: Any
    ) -> Any: ...

    def add_message(self, role: str, parts: list[dict[str, Any]], **fields: Any) -> Any: ...

    def add_usage(self, provider_model_id: str, input_tokens: int, output_tokens: int) -> None: ...

    def flush(self, *, terminal: dict[str, Any] | None = None) -> dict[str, Any] | None: ...

    def pause_flush(
        self, event_type: str, payload: dict[str, Any], **fields: Any
    ) -> dict[str, Any]: ...

    @property
    def cancelled(self) -> bool: ...


def conformance_failures(adapter: object) -> list[str]:
    """What the object lacks of the contract surface (an empty list conforms)."""
    failures: list[str] = []
    for name, is_call in REQUIRED.items():
        if not hasattr(adapter, name):
            failures.append(f"missing {name}")
        elif is_call and not callable(getattr(adapter, name)):
            failures.append(f"{name} is not callable")
    return failures
