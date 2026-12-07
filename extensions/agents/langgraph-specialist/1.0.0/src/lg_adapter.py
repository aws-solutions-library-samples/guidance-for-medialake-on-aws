"""The LangGraph runtime's run adapter.

The canonical contract is ``adapter.RunAdapter``; this runtime implements it with
the same C2 client the Strands runtime uses, so the wire behaviour (context fetch,
ordered idempotent ingest, the pause flush, cancellation) is one implementation
checked by one suite (``tests/test_adapter_conformance.py``). What differs between
the two runtimes is the framework that produces the answer, which stays behind this
object: the Router never takes it as an input.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from c2_client import C2Client, Transport
from run_redactor import RunRedactor


class LangGraphRunAdapter(C2Client):
    """One run's C2 session for the LangGraph runtime."""

    FRAMEWORK = "langgraph"

    def __init__(
        self,
        transport: Transport,
        run_id: str,
        *,
        redactor: RunRedactor | None = None,
        offload: Callable[[bytes], str] | None = None,
        clock: Callable[[], str] | None = None,
    ) -> None:
        kwargs: dict[str, Any] = {"redactor": redactor or RunRedactor(), "offload": offload}
        if clock is not None:
            kwargs["clock"] = clock
        super().__init__(transport, run_id, **kwargs)
