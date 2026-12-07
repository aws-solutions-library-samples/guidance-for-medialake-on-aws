"""wait-for-callback (1.1.1) — send a callback URL out, then park until it is called.

The step runs under ``.waitForTaskToken`` (``execution_pattern: task_token``), so the
Step Functions task is already parked when this Lambda starts. Order matters:

1. **Register** — ``submit_async_job(callback=True)`` mints a single-use callback URL
   and writes the pending-job record bound to THIS task token. Only then does the URL
   exist anywhere outside the platform, so a callback can never arrive for a wait
   that is not registered.
2. **Deliver** — POST the URL to the configured HTTPS endpoint through
   ``ctx.external_http`` (SSRF-guarded), with a ``webhook-id`` / ``Idempotency-Key``
   stable for this attempt and an optional Standard Webhooks signature. Delivery is
   retried here, in this invocation, a bounded number of times, reusing the same URL
   and key; the compiled state has no Retry (``infra.sfn_generator``), because a
   retried task gets a new task token the registered record does not hold.
3. **Cancel on failure** — when delivery still fails, the pending record is marked
   ``cancelled`` (the completion router accepts only ``pending``, so the URL is inert)
   before the step fails permanently. No wait is left parked with nobody told.

The receiver resumes the run by POSTing ``{"status": "completed", "output": {...}}``
to the URL (``"failed"`` with ``"error"`` fails the step). The router validates
``output`` at the boundary and writes it as ``external_result``.

The URL is a bearer credential. It is never logged, never in this step's output or
the pending record's metadata (both reach ``output.json``), and
``call_recorder.redact`` scrubs it from the step's recorded calls.
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.parse
from datetime import UTC, datetime
from typing import Any

from medialake_node_core.async_jobs import (
    CallbackUnavailableError,
    DuplicateAsyncJobError,
    cancel_async_job,
    submit_async_job,
)
from medialake_node_core.external_http import FetchRefusedError, TransientFetchError
from shared_utilities.webhooks.signing import sign_standard_webhook

try:
    from node_middleware import (
        NodeContext,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        node_handler,
    )
except ImportError:  # pragma: no cover - only outside Lambda
    import sys
    from pathlib import Path

    sys.path.insert(
        0, str(Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python")
    )
    from node_middleware import (  # noqa: E402
        NodeContext,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        node_handler,
    )

JOB_TYPE = "media-lake.nodes"
DEFAULT_EVENT_TYPE = "medialake.callback.requested"
DEFAULT_TIMEOUT_S = 86400
MIN_TIMEOUT_S = 300
#: The webhooks service caps a callback URL's lifetime at seven days.
MAX_TIMEOUT_S = 7 * 86400
DELIVERY_ATTEMPTS = 3
_BACKOFF_S = (1.0, 3.0)
_SIGNING_FIELD = "signing"
_MAX_RESPONSE_BYTES = 64 * 1024
_RESERVED_HEADERS = frozenset(
    {"content-type", "webhook-id", "webhook-timestamp", "webhook-signature", "idempotency-key"}
)


def callback_job_id(ctx: Any) -> str:
    """Stable per (execution, node, map item, redrive, retry): one URL per task token."""
    basis = ":".join(
        str(getattr(ctx, name, "") or "")
        for name in ("execution_id", "instance_id", "chunk_index", "redrive_epoch", "retry_attempt")
    )
    return "cb_" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]


def timeout_seconds(config: dict[str, Any]) -> int:
    raw = config.get("timeout_seconds")
    try:
        value = DEFAULT_TIMEOUT_S if raw in (None, "") else int(raw)
    except (TypeError, ValueError) as exc:
        raise NodePermanentError(
            "wait-for-callback: timeout_seconds must be a whole number"
        ) from exc
    if not MIN_TIMEOUT_S <= value <= MAX_TIMEOUT_S:
        raise NodePermanentError(
            f"wait-for-callback: timeout_seconds must be {MIN_TIMEOUT_S}–{MAX_TIMEOUT_S} "
            "(a callback URL lasts at most seven days)"
        )
    return value


def build_delivery(
    *,
    event_type: str,
    callback_url: str,
    expires_at: int,
    context: dict[str, Any],
    payload: Any,
    msg_id: str,
    now: int,
    secret: str | None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[bytes, dict[str, str]]:
    """The exact bytes and headers delivered. Pure: the signature covers these bytes."""
    body = json.dumps(
        {
            "type": event_type,
            "timestamp": datetime.fromtimestamp(now, UTC).isoformat().replace("+00:00", "Z"),
            "data": {
                "callback": {
                    "url": callback_url,
                    "method": "POST",
                    "expires_at": datetime.fromtimestamp(expires_at, UTC)
                    .isoformat()
                    .replace("+00:00", "Z"),
                    "body": {"status": "completed", "output": {}},
                },
                **context,
                "payload": payload,
            },
        },
        separators=(",", ":"),
        sort_keys=True,
        default=str,
    ).encode("utf-8")
    headers = {
        k: str(v) for k, v in (extra_headers or {}).items() if k.lower() not in _RESERVED_HEADERS
    }
    headers.update(
        {
            "Content-Type": "application/json",
            "webhook-id": msg_id,
            "webhook-timestamp": str(now),
            "Idempotency-Key": msg_id,
        }
    )
    if secret:
        if not secret.startswith("whsec_"):
            raise NodePermanentError(
                "wait-for-callback: the signing secret must be a Standard Webhooks secret (whsec_…)"
            )
        headers["webhook-signature"] = sign_standard_webhook(secret, msg_id, now, body)
    return body, headers


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or ""


#: Indirection so tests do not wait.
_sleep = time.sleep


def deliver(ctx: Any, url: str, body: bytes, headers: dict[str, str]) -> int:
    """POST the delivery, retrying transport failures, 429 and 5xx. Returns the 2xx status.

    Raises:
        NodePermanentError: a refused URL, a 4xx, or every attempt failed.
    """
    host = _host(url)
    last = ""
    for attempt in range(DELIVERY_ATTEMPTS):
        try:
            response = ctx.external_http.request(
                "POST", url, headers=headers, body=body, accept="*/*", max_bytes=_MAX_RESPONSE_BYTES
            )
        except FetchRefusedError as exc:
            raise NodePermanentError(
                f"wait-for-callback: delivery to {host} refused: {exc}"
            ) from None
        except TransientFetchError as exc:
            last = str(exc)
        else:
            status = int(response.status)
            if 200 <= status < 300:
                return status
            if status != 429 and status < 500:
                raise NodePermanentError(
                    f"wait-for-callback: {host} refused the callback delivery (HTTP {status})"
                )
            last = f"HTTP {status}"
        remaining = ctx.external_http.remaining()
        if attempt + 1 < DELIVERY_ATTEMPTS:
            pause = _BACKOFF_S[min(attempt, len(_BACKOFF_S) - 1)]
            if remaining is not None and remaining <= pause:
                break
            _sleep(pause)
    raise NodePermanentError(
        f"wait-for-callback: could not deliver the callback to {host} after "
        f"{DELIVERY_ATTEMPTS} attempts ({last})"
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = dict(ctx.config)
    url = str(config.get("url") or "").strip()
    if not url.startswith("https://"):
        raise NodePermanentError("wait-for-callback: url must be an https:// URL")
    extra = config.get("headers") or {}
    if not isinstance(extra, dict):
        raise NodePermanentError("wait-for-callback: headers must be key/value pairs")
    timeout_s = timeout_seconds(config)
    event_type = str(config.get("event_type") or DEFAULT_EVENT_TYPE)
    payload = config.get("payload")
    data = payload if payload not in (None, {}, "") else (inputs.data or {})
    credential = ctx.credentials.optional(_SIGNING_FIELD) if ctx.credentials else None
    secret = credential.secret if credential is not None else None
    job_id = callback_job_id(ctx)

    # 1. Register before the URL leaves the platform.
    try:
        registration = submit_async_job(
            ctx,
            job_type=JOB_TYPE,
            external_ref=job_id,
            timeout_s=timeout_s,
            # Copied into output.json on resume: nothing secret goes here.
            metadata={"node": "wait-for-callback", "validate_output": True, "host": _host(url)},
            callback=True,
        )
    except DuplicateAsyncJobError as exc:
        # The id is unique per attempt, so this is a replayed invocation whose URL
        # cannot be recovered (it is never stored). Fail rather than wait unseen.
        raise NodePermanentError(
            "wait-for-callback: this attempt is already registered and its callback URL "
            "cannot be re-sent"
        ) from exc
    except CallbackUnavailableError as exc:
        # Minted before the record is written: nothing is parked.
        raise NodeTransientError(f"wait-for-callback: {exc}") from None

    # 2. Deliver, with bounded retries inside this invocation.
    host = _host(url)
    try:
        body, headers = build_delivery(
            event_type=event_type,
            callback_url=str(registration.callback_url),
            expires_at=registration.timeout_at,
            context={
                "execution_id": ctx.execution_id,
                "pipeline_id": ctx.pipeline_id,
                "step": getattr(ctx, "instance_id", ""),
            },
            payload=data,
            msg_id=job_id,
            now=int(time.time()),
            secret=secret,
            extra_headers=extra,
        )
        status = deliver(ctx, url, body, headers)
    except Exception as exc:
        # 3. Nobody was told: make the URL inert before failing.
        try:
            cancel_async_job(ctx, registration, reason=f"delivery to {host} failed")
        except Exception:  # noqa: BLE001 — the sweeper still expires it at timeout_at
            ctx.logger.exception(
                "wait-for-callback: could not cancel the pending wait", extra={"host": host}
            )
        if isinstance(exc, NodePermanentError):
            raise
        raise NodePermanentError(f"wait-for-callback: delivery to {host} failed") from exc

    ctx.logger.info(
        "wait-for-callback: callback delivered; step parked",
        extra={"host": host, "webhook_id": job_id, "status": status, "signed": bool(secret)},
    )
    return NodeOutput(
        data={
            "status": "waiting",
            "host": host,
            "webhook_id": job_id,
            "delivery_status": status,
            "expires_at": registration.timeout_at,
        }
    )
