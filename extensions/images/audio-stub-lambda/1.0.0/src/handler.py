"""Lambda entry point for the echo stub (lambda-runtime-v1).

The event is the ``audio.model-request.v1`` contract JSON. The echo itself is
``audio-stub-serving``'s ``handle_invocation``, so the SageMaker and Lambda stubs write
the same result for the same request.
"""

from __future__ import annotations

import json
from typing import Any

from serve import ContractError, handle_invocation


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    try:
        return handle_invocation(json.dumps(event).encode("utf-8"))
    except ContractError as exc:
        # A contract violation is the caller's error; the ack says so instead of raising,
        # which Lambda would report as a function error and retry.
        return {"status": "rejected", "error": str(exc)}
