"""Correlation-id resolution for the node middleware.

The middleware stamps the same ``correlation_id`` onto every log line,
CloudWatch metric, S3 object user-metadata header, and published
EventBridge event for the lifetime of one pipeline execution.

Precedence when resolving an inbound correlation id:

1. ``trigger_payload["correlation_id"]`` — honoured when present and
   non-empty.
2. ``trigger_payload["context"]["correlation_id"]`` — also honoured so
   re-drive payloads that nest the original context work out of the box.
3. A freshly generated UUIDv4 hex string, 32 characters long.

Behaviour:

* Inbound correlation ids propagate unchanged.
* Missing correlation ids are replaced with a fresh UUIDv4.
* The resolved value is stable for downstream use.
* Structured logging / metrics consumers rely on the same header.
"""

from __future__ import annotations

import uuid
from typing import Any

__all__ = ["CORRELATION_HEADER", "resolve_correlation_id"]

#: HTTP header used by :class:`~medialake_node_core.http_client.HttpClient` to
#: forward the correlation id to external services.  Also used as the
#: canonical key name inside S3 user-metadata and EventBridge detail
#: payloads so logs can be joined across systems.
CORRELATION_HEADER = "X-Correlation-Id"


def resolve_correlation_id(trigger_payload: dict[str, Any] | None) -> str:
    """Return the correlation id to use for this execution.

    Args:
        trigger_payload: The inbound event (SFN context block or trigger
            worker payload) the handler was invoked with.  ``None`` is
            accepted so callers can invoke the middleware on cold boot
            before a payload is known.

    Returns:
        A non-empty correlation id.  When the input does not carry one,
        a new UUIDv4 hex string (32 lowercase characters) is generated.
    """
    if isinstance(trigger_payload, dict):
        existing = trigger_payload.get("correlation_id")
        if isinstance(existing, str) and existing:
            return existing
        nested = trigger_payload.get("context")
        if isinstance(nested, dict):
            nested_val = nested.get("correlation_id")
            if isinstance(nested_val, str) and nested_val:
                return nested_val
    return uuid.uuid4().hex
