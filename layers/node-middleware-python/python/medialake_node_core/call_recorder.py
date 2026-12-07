"""Record every outbound call a node makes while its handler runs.

A step's documents said what went in and what came out, but not what the node
DID in between: the model it invoked and what the Models Service answered, the
MediaConvert job it submitted, the HTTP call that failed. This module records
those calls — request and response — and the middleware persists them next to
the step's other documents as ``calls.json`` (document role ``calls``), so the
step inspector can show them.

Three capture points, all funnelled into :func:`record`:

* ``ModelsClient._request`` — every model invocation and job poll;
* ``HttpClient._request`` — every call a node makes through ``ctx.http``;
* ``ExternalHttp._one`` — every hop ``ctx.external_http`` sends, recorded before its
  ``auth=`` credential is applied;
* ``botocore``'s ``BaseClient._make_api_call`` — every AWS SDK call, whichever
  session or client made it (one wrapper, installed once, see
  :func:`install_boto_hook`).

Recording is ACTIVE only between :func:`start` and :func:`stop`, which the
middleware wraps around the user handler — so its own reads and writes
(input.json, output.json, events, metrics) are never recorded. The recorder is
process-global rather than a context variable ON PURPOSE: nodes fan work out to
thread pools, and a context variable does not follow a task into a worker
thread, so those calls would silently go unrecorded. One node invocation runs
per process (Lambda / the ECS entrypoint), so a global is exact.

Safety, applied to every recorded value before it is kept:

* no headers are recorded except an allowlist (content type, request ids) —
  authorization and signing headers never are;
* presigned URLs anywhere in a request or response lose their signature
  (``X-Amz-Signature``, ``X-Amz-Credential``, ``X-Amz-Security-Token`` and
  similar query parameters are replaced), since a live presigned URL is a
  credential;
* resolved secret values are replaced by their ``secret://`` reference, the
  same redaction ``resolved-config.json`` uses;
* bytes and streams are summarised (``<1234 bytes>``), long strings truncated,
  and a document keeps at most :data:`MAX_CALLS` calls and
  :data:`MAX_DOCUMENT_BYTES` bytes — the rest are counted, not kept;
* a node can register a filter (:func:`add_filter`) that rewrites its own calls,
  for content it may use but must not store.

Kill switch: ``MEDIALAKE_RECORD_CALLS=off`` disables recording entirely.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

#: Keep at most this many calls per step; later ones are counted.
MAX_CALLS = 200
#: Truncate any single string value to this many characters.
MAX_STRING_CHARS = 16 * 1024
#: Stop adding calls once the serialized document would exceed this.
MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
#: Depth beyond which nested structures are summarised.
MAX_DEPTH = 12

SCHEMA = "medialake.calls/1"

#: What a call's request and response become when a node's filter fails on it.
_FILTER_FAILED = "<omitted: call filter failed>"

_HEADER_ALLOWLIST = frozenset(
    {
        "content-type",
        "content-length",
        "x-amzn-requestid",
        "x-amz-request-id",
        "x-request-id",
        "x-correlation-id",
        "x-idempotency-key",
        "idempotency-key",
        "retry-after",
    }
)

#: Query parameters that make a URL a credential.
_SIGNING_PARAMS = re.compile(
    r"(?i)([?&](?:x-amz-signature|x-amz-credential|x-amz-security-token|signature|sig|"
    r"x-goog-signature|x-goog-credential|token|access_token|api_key|apikey|key-pair-id|policy)=)"
    r"[^&#\s\"']*"
)

#: Keys whose values are credentials whatever they contain. ``SecretString`` /
#: ``SecretBinary`` are Secrets Manager's payload fields: ``ctx.credentials`` reads its
#: secret inside the recording window, so ``GetSecretValue`` is recorded like any call.
#: A Step Functions task token (``taskToken`` on SendTask*, ``task_token`` on the
#: pending-jobs row an async node writes) completes the waiting step for whoever holds
#: it, so it is a credential too.
_SECRET_KEYS = re.compile(
    r"(?i)^(authorization|x-amz-security-token|password|secret|secret_access_key|"
    r"secretaccesskey|session_token|sessiontoken|api_key|apikey|access_token|client_secret|"
    r"private_key|credentials|secretstring|secretbinary|task_token|tasktoken)$"
)

_lock = threading.Lock()
_active: _Recording | None = None
_boto_hook_installed = False


def enabled() -> bool:
    """Whether recording is switched on (default on)."""
    return os.environ.get("MEDIALAKE_RECORD_CALLS", "on").strip().lower() not in {
        "off",
        "0",
        "false",
        "no",
    }


class _Recording:
    def __init__(self, redactions: Mapping[str, str] | None) -> None:
        self.redactions = dict(redactions or {})
        self.filters: list[Callable[[dict[str, Any]], dict[str, Any]]] = []
        self.calls: list[dict[str, Any]] = []
        self.omitted = 0
        self.size = 0
        self.started_at = _now()


def start(redactions: Mapping[str, str] | None = None) -> None:
    """Begin recording for this node invocation. Idempotent per invocation."""
    global _active
    if not enabled():
        return
    install_boto_hook()
    with _lock:
        _active = _Recording(redactions)


def stop() -> dict[str, Any] | None:
    """Stop recording and return the document, or ``None`` if nothing ran.

    Returns ``None`` when recording was off. A run that made no calls returns a
    document with an empty ``calls`` list only if it was started — callers
    decide whether an empty document is worth writing (the middleware does not
    write one).
    """
    global _active
    with _lock:
        rec, _active = _active, None
    if rec is None:
        return None
    return {
        "schema": SCHEMA,
        "started_at": rec.started_at,
        "ended_at": _now(),
        "count": len(rec.calls) + rec.omitted,
        "omitted": rec.omitted,
        "calls": rec.calls,
    }


def redact(value: str, replacement: str) -> None:
    """Treat ``value`` as a secret for the rest of this invocation, retroactively.

    For a secret the node only learns while it runs — a single-use callback URL
    minted by a platform call, which that call's own recorded response already
    contains. Calls already recorded are scrubbed again, and later ones are scrubbed
    as they are recorded. A no-op when recording is not active, or for an empty
    ``value``. Never raises.
    """
    rec = _active
    if rec is None or not value:
        return
    try:
        with _lock:
            if rec is not _active:
                return
            rec.redactions[value] = replacement
            rec.calls = [_replace_in(entry, value, replacement) for entry in rec.calls]
    except Exception:
        return


def add_filter(fn: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
    """Pass every call recorded for the rest of this invocation through ``fn``.

    For content a node may use but must not store, such as third-party text whose terms
    forbid keeping it, in a shape :func:`redact` cannot match. ``fn`` gets each
    sanitized entry and returns the entry to keep. Calls already recorded are filtered
    too. If ``fn`` raises or returns something other than a dict, the call keeps its
    target, operation, status and timing but loses its request and response. A no-op
    when recording is not active. Never raises.
    """
    rec = _active
    if rec is None:
        return
    try:
        with _lock:
            if rec is not _active:
                return
            rec.filters.append(fn)
            rec.calls = [_filtered(entry, [fn]) for entry in rec.calls]
    except Exception:
        return


def _filtered(entry: dict[str, Any], filters: list[Callable[..., Any]]) -> dict[str, Any]:
    for fn in filters:
        try:
            kept = fn(entry)
        except Exception:
            kept = None
        if not isinstance(kept, dict):
            entry = {**entry, "request": _FILTER_FAILED, "response": _FILTER_FAILED}
            continue
        entry = kept
    return entry


def _replace_in(value: Any, secret: str, replacement: str) -> Any:
    """``value`` (already sanitized) with every occurrence of ``secret`` replaced."""
    if isinstance(value, str):
        return value.replace(secret, replacement) if secret in value else value
    if isinstance(value, dict):
        return {k: _replace_in(v, secret, replacement) for k, v in value.items()}
    if isinstance(value, list):
        return [_replace_in(v, secret, replacement) for v in value]
    return value


def is_recording() -> bool:
    return _active is not None


def record(
    *,
    kind: str,
    target: str,
    operation: str,
    request: Any = None,
    response: Any = None,
    status: int | str | None = None,
    duration_ms: float | None = None,
    error: str | None = None,
) -> None:
    """Record one call. A no-op when recording is not active. Never raises."""
    rec = _active
    if rec is None:
        return
    try:
        entry = {
            "at": _now(),
            "kind": kind,
            "target": _scrub_string(target, rec.redactions),
            "operation": operation,
            "status": status,
            "duration_ms": round(duration_ms, 1) if duration_ms is not None else None,
            "request": sanitize(request, rec.redactions),
            "response": sanitize(response, rec.redactions),
        }
        if error:
            entry["error"] = _scrub_string(error, rec.redactions)[:MAX_STRING_CHARS]
        if rec.filters:
            entry = _filtered(entry, list(rec.filters))
        size = len(json.dumps(entry, default=str))
        with _lock:
            if rec is not _active:
                return
            if len(rec.calls) >= MAX_CALLS or rec.size + size > MAX_DOCUMENT_BYTES:
                rec.omitted += 1
                return
            rec.calls.append(entry)
            rec.size += size
    except Exception:
        return


# ---------------------------------------------------------------------------
# Sanitising
# ---------------------------------------------------------------------------


def headers(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """The recordable subset of a header mapping (allowlist only)."""
    if not raw:
        return {}
    return {k: v for k, v in dict(raw).items() if str(k).lower() in _HEADER_ALLOWLIST}


def _scrub_string(value: str, redactions: Mapping[str, str]) -> str:
    out = _SIGNING_PARAMS.sub(r"\1REDACTED", value)
    for secret in sorted(redactions, key=len, reverse=True):
        if secret and secret in out:
            out = out.replace(secret, redactions[secret])
    return out


def sanitize(value: Any, redactions: Mapping[str, str] | None = None, _depth: int = 0) -> Any:
    """A JSON-safe, redacted, bounded copy of ``value``."""
    red = redactions or {}
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        s = _scrub_string(value, red)
        if len(s) > MAX_STRING_CHARS:
            return f"{s[:MAX_STRING_CHARS]}… <truncated, {len(s)} chars>"
        return s
    if isinstance(value, bytes | bytearray | memoryview):
        return f"<{len(value)} bytes>"
    if _depth >= MAX_DEPTH:
        return "<nested too deep>"
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if _SECRET_KEYS.match(key):
                out[key] = "REDACTED"
            else:
                out[key] = sanitize(v, red, _depth + 1)
        return out
    if isinstance(value, list | tuple | set | frozenset):
        return [sanitize(v, red, _depth + 1) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    # Streams (botocore StreamingBody, file objects) are never read. An
    # in-memory buffer (botocore wraps an upload's bytes in one) reports its size.
    if hasattr(value, "getbuffer"):
        try:
            return f"<{len(value.getbuffer())} bytes>"
        except Exception:
            pass
    if hasattr(value, "read"):
        return f"<stream {type(value).__name__}>"
    return _scrub_string(str(value), red)[:MAX_STRING_CHARS]


def parse_body(body: Any) -> Any:
    """A request/response body as a value: parsed JSON when it is JSON."""
    if body is None or body == "":
        return None
    if isinstance(body, bytes | bytearray):
        try:
            body = bytes(body).decode("utf-8")
        except UnicodeDecodeError:
            return f"<{len(body)} bytes>"
    if isinstance(body, str):
        try:
            return json.loads(body)
        except ValueError:
            return body
    return body


# ---------------------------------------------------------------------------
# AWS SDK capture
# ---------------------------------------------------------------------------


def install_boto_hook() -> None:
    """Wrap ``botocore.client.BaseClient._make_api_call`` once, process-wide.

    One wrapper covers every client, whichever session created it and whenever —
    including clients built at import time, before recording started. Outside a
    recording the wrapper is a straight pass-through.
    """
    global _boto_hook_installed
    if _boto_hook_installed:
        return
    try:
        from botocore.client import BaseClient
    except ImportError:  # pragma: no cover — botocore is always in the runtime
        return
    original = BaseClient._make_api_call
    if getattr(original, "_medialake_recorded", False):
        _boto_hook_installed = True
        return

    def _make_api_call(self: Any, operation_name: str, api_params: dict[str, Any]) -> Any:
        if _active is None:
            return original(self, operation_name, api_params)
        service = getattr(getattr(self, "meta", None), "service_model", None)
        service_name = getattr(service, "service_name", "aws")
        region = getattr(getattr(self, "meta", None), "region_name", None)
        started = time.perf_counter()
        try:
            result = original(self, operation_name, api_params)
        except Exception as exc:
            err = getattr(exc, "response", None) or {}
            record(
                kind="aws",
                target=f"{service_name}{f' ({region})' if region else ''}",
                operation=operation_name,
                request=api_params,
                response=_boto_response(err) if err else None,
                status=(err.get("ResponseMetadata") or {}).get("HTTPStatusCode") if err else None,
                duration_ms=(time.perf_counter() - started) * 1000,
                error=f"{type(exc).__name__}: {exc}",
            )
            raise
        record(
            kind="aws",
            target=f"{service_name}{f' ({region})' if region else ''}",
            operation=operation_name,
            request=api_params,
            response=_boto_response(result),
            status=((result or {}).get("ResponseMetadata") or {}).get("HTTPStatusCode")
            if isinstance(result, dict)
            else None,
            duration_ms=(time.perf_counter() - started) * 1000,
        )
        return result

    _make_api_call._medialake_recorded = True  # type: ignore[attr-defined]
    BaseClient._make_api_call = _make_api_call  # type: ignore[method-assign]
    _boto_hook_installed = True


def _boto_response(result: Any) -> Any:
    """A boto response without transport noise; the request id is kept."""
    if not isinstance(result, dict):
        return result
    meta = result.get("ResponseMetadata") or {}
    out = {k: v for k, v in result.items() if k != "ResponseMetadata"}
    if meta.get("RequestId"):
        out["_request_id"] = meta["RequestId"]
    return out


def _now() -> str:
    return datetime.now(UTC).isoformat()
