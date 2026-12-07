"""send-webhook (1.0.0) — POST a JSON event to an external HTTPS URL.

* Delivery goes through ``ctx.external_http``: https only, public addresses only
  (checked on every redirect hop, connection pinned to the checked address), bounded
  response read.
* The optional signature is Standard Webhooks (``shared_utilities.webhooks.signing``,
  the same code Media Lake's inbound webhooks verify with). The secret is read through
  ``ctx.credentials`` and never leaves the node — only the signature does.
* ``webhook-id`` is derived from (execution, node instance), so a retried step sends
  the same id and the receiver can deduplicate. It doubles as ``Idempotency-Key``.

Error classes (by name, per the error-classes contract): 429 → ``NodeThrottledError``;
5xx and transport failures → ``ConnectionError`` (retryable); 4xx → ``ValueError``
(permanent) unless Fail on Error is off, in which case it routes to ``rejected``.
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.parse
from datetime import UTC, datetime
from typing import Any

from medialake_node_core.external_http import TransientFetchError
from shared_utilities.webhooks.signing import sign_standard_webhook

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, NodeThrottledError, node_handler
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
        NodeThrottledError,
        node_handler,
    )

_SIGNING_FIELD = "signing"
#: Headers the node owns; user-supplied extras may not override them.
_RESERVED_HEADERS = frozenset(
    {"content-type", "webhook-id", "webhook-timestamp", "webhook-signature", "idempotency-key"}
)
_MAX_RESPONSE_BYTES = 64 * 1024


def webhook_id(ctx: Any) -> str:
    """Stable per (execution, node instance, map item) — the same on every retry."""
    basis = ":".join(
        str(getattr(ctx, name, "") or "") for name in ("execution_id", "instance_id", "chunk_index")
    )
    return "msg_" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]


def build_request(
    *,
    event_type: str,
    data: Any,
    msg_id: str,
    now: int,
    secret: str | None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[bytes, dict[str, str]]:
    """The exact bytes and headers sent. Pure: the signature covers these bytes."""
    body = json.dumps(
        {
            "type": event_type,
            "timestamp": datetime.fromtimestamp(now, UTC).isoformat().replace("+00:00", "Z"),
            "data": data,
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
            raise ValueError(
                "send-webhook: the signing secret must be a Standard Webhooks secret (whsec_…)"
            )
        headers["webhook-signature"] = sign_standard_webhook(secret, msg_id, now, body)
    return body, headers


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or ""


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = dict(ctx.config)
    url = str(config.get("url") or "").strip()
    if not url.startswith("https://"):
        raise ValueError("send-webhook: url must be an https:// URL")
    event_type = str(config.get("event_type") or "medialake.pipeline.event")
    payload = config.get("payload")
    data = payload if payload not in (None, {}, "") else (inputs.data or {})
    extra = config.get("headers") or {}
    if not isinstance(extra, dict):
        raise ValueError("send-webhook: headers must be key/value pairs")

    credential = ctx.credentials.optional(_SIGNING_FIELD) if ctx.credentials else None
    secret = credential.secret if credential is not None else None

    msg_id = webhook_id(ctx)
    body, headers = build_request(
        event_type=event_type,
        data=data,
        msg_id=msg_id,
        now=int(time.time()),
        secret=secret,
        extra_headers=extra,
    )
    host = _host(url)
    ctx.logger.info(
        "send-webhook: delivering",
        extra={"host": host, "webhook_id": msg_id, "signed": bool(secret)},
    )
    try:
        response = ctx.external_http.request(
            "POST", url, headers=headers, body=body, accept="*/*", max_bytes=_MAX_RESPONSE_BYTES
        )
    except TransientFetchError as exc:
        # The client already retried a 429 honouring Retry-After; one that outlasted
        # that is throttling (its own retry policy), not an outage.
        if getattr(exc, "status", None) == 429:
            raise NodeThrottledError(
                f"send-webhook: {_host(url)} rate-limited the delivery (HTTP 429)"
            ) from None
        raise
    status = int(response.status)
    result = {"status_code": status, "webhook_id": msg_id, "host": host}

    if 200 <= status < 300:
        return NodeOutput(
            data={"outcome": "delivered", **result, "signed": bool(secret)},
            routing_key="delivered",
        )
    if status == 429:
        raise NodeThrottledError(f"send-webhook: {host} rate-limited the delivery (HTTP 429)")
    if status >= 500:
        raise ConnectionError(f"send-webhook: {host} failed (HTTP {status})")
    if config.get("fail_on_error", True):
        raise ValueError(f"send-webhook: {host} refused the event (HTTP {status})")
    return NodeOutput(data={"outcome": "rejected", **result}, routing_key="rejected")
