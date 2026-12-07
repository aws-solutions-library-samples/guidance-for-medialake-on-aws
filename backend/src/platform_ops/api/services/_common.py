"""Small shared helpers for the console service layer (timing, redaction, caps)."""

from __future__ import annotations

import json
import time
from typing import Any

# Upper bound on serialized result size returned to the UI. Protects the
# browser, API Gateway payload limits, and avoids leaking huge dumps.
MAX_RESULT_CHARS = 200_000


def elapsed_ms(start: float) -> int:
    """Milliseconds since ``start`` (a ``time.perf_counter()`` value)."""
    return int((time.perf_counter() - start) * 1000)


def safe_error(error: Exception) -> str:
    """A short, secret-free description of an exception for client display."""
    return f"{type(error).__name__}: {str(error)[:300]}"


def cap_result(obj: Any) -> Any:
    """Return ``obj`` unless its serialized form exceeds ``MAX_RESULT_CHARS``.

    Oversized results are replaced with a truncation notice + a string preview
    so the UI can still show something without overwhelming the response.
    """
    try:
        serialized = json.dumps(obj, default=str)
    except (TypeError, ValueError):
        return obj
    if len(serialized) > MAX_RESULT_CHARS:
        return {
            "truncated": True,
            "sizeChars": len(serialized),
            "preview": serialized[:MAX_RESULT_CHARS],
        }
    return obj
