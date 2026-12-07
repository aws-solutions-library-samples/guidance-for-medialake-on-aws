"""Least-privilege channel fan-out.

A domain-agnostic fan-out delivers ONE payload to all subscribers of a channel,
so the payload itself must already be scoped to what that channel's lens permits
— otherwise an asset-lens subscriber on ``executions:asset:{id}`` could receive
full-graph data. This module shapes the payload per channel scope BEFORE fan-out:

- ``asset`` channels → asset-lens-safe fields only (that asset's status/timings/
  own I/O), never the full node graph;
- ``execution`` / ``pipeline`` / ``tenant`` / ``rungroup`` channels →
  full-lens payload. Subscribe is NOT pipeline-read-gated: the executions hook
  (``authz/executions.py``) lets any authenticated member of the tenant
  subscribe, so every tenant member can receive these payloads.

The actual socket send (post_to_connection) is injected so this is testable
without API Gateway.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from aws_lambda_powertools import Logger

from .channels import parse_channel

logger = Logger(child=True)

# Fields an asset-lens realtime payload may carry (mirrors the REST asset lens).
_ASSET_LENS_FIELDS = frozenset(
    {
        "type",
        "execution_id",
        "pipeline_id",
        "pipeline_name",
        "status",
        "current_node",
        "progress",
        "start_time",
        "end_time",
        "duration_seconds",
    }
)


def shape_payload_for_channel(channel: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Scope a payload to what the channel's lens permits (least privilege).

    Asset-scope channels are stripped to the asset-lens field set; execution/
    pipeline channels pass through full. Unknown/malformed → stripped to the
    safe asset-lens set (fail-safe).
    """
    parsed = parse_channel(channel)
    scope = parsed.scope if parsed else "asset"
    # dashboard:user carries only {type, dashboard_id, action} — no cross-user
    # data by construction, and subscribe is gated to the channel's own user
    # — so it is full-lens.
    if parsed and parsed.domain == "dashboard" and scope == "user":
        return payload
    # execution/pipeline/tenant/rungroup are full-lens. Subscribe is
    # tenant-scoped, not pipeline-read-gated (see authz/executions.py), so any
    # tenant member receives this payload. rungroup is the Asset Bin
    # live-counts channel.
    if scope in ("execution", "pipeline", "tenant", "rungroup"):
        return payload
    # asset (or unknown) → least-privilege projection
    return {k: v for k, v in payload.items() if k in _ASSET_LENS_FIELDS}


def fan_out(
    channel: str,
    payload: dict[str, Any],
    connection_ids: list[str],
    *,
    send: Callable[[str, dict[str, Any]], None],
    on_stale: Callable[[str], None] | None = None,
    shape: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    on_failure: Callable[[str, Exception], None] | None = None,
) -> int:
    """Send a lens-shaped payload to every connection on a channel.

    ``send(connection_id, shaped_payload)`` performs the socket write; a
    ``GoneException``-style failure (stale connection) is swallowed and reported
    to ``on_stale`` for cleanup, so one dead connection never blocks the rest.
    Returns the number of successful deliveries.

    Any other failure (throttling, timeouts, 5xx) keeps the subscription and is
    reported to ``on_failure(connection_id, exc)`` so the caller can retry the
    message rather than drop it.

    ``shape`` defaults to the executions lens projection
    (:func:`shape_payload_for_channel`). The generic envelope path passes an
    identity shape instead: envelope producers scope their own payload per
    channel (the contract of ``publish_realtime``), so re-shaping here would
    silently strip fields for scopes the executions lens doesn't know.
    """
    shaped = (shape or shape_payload_for_channel)(channel, payload)
    # Every mounted client hook receives every inbound frame and filters by
    # ``type`` only; without the channel on the wire a comment for subject A was
    # appended to subject B's cache. Added after shaping so no lens can strip it.
    shaped = {**shaped, "channel": channel}
    delivered = 0
    for conn_id in connection_ids:
        try:
            send(conn_id, shaped)
            delivered += 1
        except Exception as exc:  # noqa: BLE001 — one bad conn must not block others
            # Only a GONE connection (410) is stale and should be unsubscribed.
            # Transient failures (throttling, timeouts, 5xx) must NOT unsubscribe
            # a live connection — that would permanently drop a healthy client
            # from the channel until it reconnects. Log-and-continue instead.
            if _is_gone(exc):
                if on_stale is not None:
                    on_stale(conn_id)
            else:
                logger.warning(
                    "Non-stale realtime send failure; keeping subscription",
                    extra={"connection_id": conn_id, "error": type(exc).__name__},
                )
                if on_failure is not None:
                    on_failure(conn_id, exc)
    return delivered


def _is_gone(exc: Exception) -> bool:
    """True when the exception is an API Gateway GoneException (stale connection).

    Detected without importing botocore into this transport-agnostic module: the
    boto3 ``ClientError`` carries the AWS error code under
    ``response["Error"]["Code"]`` and stringifies with ``GoneException`` /
    ``410``. Both are checked so the caller need not pass a predicate.
    """
    code = ""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        code = str(response.get("Error", {}).get("Code", ""))
    return code == "GoneException" or "GoneException" in str(exc)
