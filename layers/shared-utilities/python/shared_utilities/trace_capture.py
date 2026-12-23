"""Redacted, size-capped request and response summaries for X-Ray metadata.

Powertools ``capture_lambda_handler`` and ``capture_method`` put the handler's
whole return value into the trace by default. For an API handler that value is
the API Gateway proxy response, so the trace held every response body verbatim:
presigned media URLs (bearer credentials until they expire), tokens, and lists
large enough (a 600-segment TAMS list is about 1 MB) that the X-Ray daemon
rejected the segment with "Message too long" and the trace was lost.

The middlewares now pass ``capture_response=False`` and put these summaries
instead (``handler_request`` / ``handler_response``). Every value goes through
the same :func:`shared_utilities.log_redaction.redact` the log path uses, so a
credential masked in CloudWatch is masked in X-Ray. A body whose redacted JSON
exceeds :data:`TRACE_BODY_MAX_BYTES` is replaced by its shape: list counts,
dict keys, and a short sample, never the full content. A handler that answers a
value shown once (a new key) calls :func:`omit_response_body`; its response is
then never summarised at all: redaction goes by key name and cannot know it.

Both functions never raise: a trace is never worth a failed request.
"""

from __future__ import annotations

import json
from contextvars import ContextVar
from typing import Any

from shared_utilities.log_redaction import REDACTED, redact

#: A redacted body larger than this (compact JSON, UTF-8) is summarised by shape.
TRACE_BODY_MAX_BYTES = 4096

#: Upper bound on one serialized metadata value. Far under the 64 KB X-Ray
#: segment document limit, so a summary can never be the reason a segment fails.
TRACE_METADATA_MAX_BYTES = 8192

#: Longest string kept in a shape summary.
_STRING_MAX_CHARS = 256

#: Items of a list kept as a sample in a shape summary.
_SAMPLE_ITEMS = 2


def _json_size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":"), default=str).encode("utf-8"))


def _truncate(value: Any, depth: int = 0) -> Any:
    """Long strings cut, lists reduced to a count, nesting bounded."""
    if isinstance(value, str):
        if len(value) > _STRING_MAX_CHARS:
            return f"{value[:_STRING_MAX_CHARS]}...(+{len(value) - _STRING_MAX_CHARS} chars)"
        return value
    if depth >= 3:
        if isinstance(value, dict):
            return {"type": "dict", "keys": len(value)}
        if isinstance(value, (list, tuple)):
            return {"type": "list", "count": len(value)}
        return value
    if isinstance(value, dict):
        return {key: _truncate(item, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return {"type": "list", "count": len(value)}
    return value


def _shape(value: Any) -> Any:
    """The shape of a redacted value too large to keep whole."""
    if isinstance(value, (list, tuple)):
        return {
            "type": "list",
            "count": len(value),
            "sample": [_truncate(item, 1) for item in value[:_SAMPLE_ITEMS]],
        }
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if isinstance(item, (list, tuple)):
                out[str(key)] = {"count": len(item)}
            else:
                out[str(key)] = _truncate(item, 1)
        return out
    return _truncate(value)


def _fit(summary: dict[str, Any]) -> dict[str, Any]:
    """Guarantee the serialized summary is under the metadata cap."""
    if _json_size(summary) <= TRACE_METADATA_MAX_BYTES:
        return summary
    body = summary.get("body")
    if isinstance(body, dict):
        summary = {**summary, "body": {"type": "dict", "keys": sorted(map(str, body))[:50]}}
    elif isinstance(body, list):
        summary = {**summary, "body": {"type": "list", "count": len(body)}}
    if _json_size(summary) <= TRACE_METADATA_MAX_BYTES:
        return summary
    return {"truncated": True, "bytes": _json_size(summary)}


def summarise_value(value: Any) -> Any:
    """``value`` redacted, and replaced by its shape when it is too large."""
    redacted = redact(value)
    if _json_size(redacted) <= TRACE_BODY_MAX_BYTES:
        return redacted
    return _shape(redacted)


def _body_summary(body: Any) -> Any:
    if not isinstance(body, str):
        return summarise_value(body)
    if not body:
        return None
    try:
        parsed = json.loads(body)
    except ValueError:
        return {"type": "text", "bytes": len(body.encode("utf-8"))}
    return summarise_value(parsed)


def _headers(value: Any) -> Any:
    return redact(value) if isinstance(value, dict) else None


#: What stands in for a response whose handler asked for it to stay out of the trace.
BODY_NOT_TRACED = "[not traced: the handler answers a value shown once]"

#: Set by :func:`omit_response_body` for the invocation in progress. The middlewares clear
#: it before each handler call (:func:`reset_omit_response_body`).
_OMIT_BODY: ContextVar[bool] = ContextVar("trace_omit_response_body", default=False)


def omit_response_body() -> None:
    """Keep this invocation's response out of the trace summary altogether.

    For a handler that answers a value shown once (a new key). The redactor masks by key
    name and cannot know such a value, so the handler says so itself and the summary then
    carries the status and sizes only. Call it before anything that can fail, so an error
    path is covered too. Other responses (a ``no-store`` media answer whose presigned URLs
    the redactor does mask) keep their redacted summary.
    """
    _OMIT_BODY.set(True)


def reset_omit_response_body() -> None:
    """Forget :func:`omit_response_body`; the middlewares call this before each handler."""
    _OMIT_BODY.set(False)


def response_summary(response: Any) -> dict[str, Any]:
    """Redacted summary of a handler's return value.

    An API Gateway proxy response (``statusCode`` + ``body``) is summarised as its
    status, redacted headers, body size and redacted (or shape-summarised) body.
    Anything else (an SQS batch response, a worker's result dict) is summarised as
    a value.
    """
    try:
        if isinstance(response, dict) and "statusCode" in response:
            body = response.get("body")
            if _OMIT_BODY.get():
                # Checked first, so nothing below ever reads this body.
                body_summary: Any = BODY_NOT_TRACED if body else None
            elif response.get("isBase64Encoded"):
                body_summary = None
            else:
                body_summary = _body_summary(body)
            summary: dict[str, Any] = {
                "status_code": response.get("statusCode"),
                "headers": _headers(response.get("headers")),
                "multi_value_headers": _headers(response.get("multiValueHeaders")),
                "body_bytes": len(body.encode("utf-8")) if isinstance(body, str) else 0,
                "is_base64_encoded": bool(response.get("isBase64Encoded")),
                "body": body_summary,
            }
            if summary["multi_value_headers"] is None:
                del summary["multi_value_headers"]
            return _fit(summary)
        if _OMIT_BODY.get():
            return {"value": BODY_NOT_TRACED}
        return _fit({"value": summarise_value(response)})
    except Exception as exc:  # a trace is never worth a failed request
        return {"error": type(exc).__name__}


def request_summary(event: Any) -> dict[str, Any]:
    """Redacted summary of an API Gateway proxy event. Never includes the body.

    Headers are left out entirely (``Authorization``, ``Cookie`` and the client's
    forwarded addresses are the bulk of them); path and query values go through
    the redactor, so a presigned URL or token passed as a parameter is masked.
    """
    try:
        if not isinstance(event, dict):
            return {"type": type(event).__name__}
        body = event.get("body")
        return _fit(
            {
                "http_method": event.get("httpMethod", ""),
                "resource": event.get("resource", ""),
                "path_parameters": summarise_value(event.get("pathParameters") or {}),
                "query_parameters": summarise_value(event.get("queryStringParameters") or {}),
                "body_bytes": len(body.encode("utf-8")) if isinstance(body, str) else 0,
            }
        )
    except Exception as exc:  # a trace is never worth a failed request
        return {"error": type(exc).__name__}


__all__ = [
    "BODY_NOT_TRACED",
    "REDACTED",
    "TRACE_BODY_MAX_BYTES",
    "TRACE_METADATA_MAX_BYTES",
    "omit_response_body",
    "request_summary",
    "reset_omit_response_body",
    "response_summary",
    "summarise_value",
]
