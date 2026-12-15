"""API Gateway WebSocket route handlers ($connect / $disconnect / $default).

Domain-agnostic. Identity comes only from the $connect Lambda authorizer
context (verified Cognito claims); we never trust a client-supplied user id.

``$default`` dispatches by message ``type``/``action``:
- ``heartbeat``    → bump last-heartbeat (keep-alive under the 10-min idle timeout)
- ``subscribe``    → authorize + record a channel subscription
- ``unsubscribe``  → remove a channel subscription
- anything else    → a per-action hook registered via :func:`register_action`,
  else 400.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from authz import register_all
from transport.registry import ChannelRegistry
from ws.connections import ConnectionRepository
from ws.subscribe import handle_subscribe, handle_unsubscribe

# Register every per-domain subscribe-authorizer hook at import time so the
# $default subscribe route can authorize their channels (fail-closed otherwise).
register_all()

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# Per-action hooks for $default messages beyond the built-in set. A hook is
# ``(event, connection_id, body) -> dict`` (an API Gateway response). Domains
# register here so the transport stays domain-agnostic.
ActionHook = Callable[[dict[str, Any], str, dict[str, Any]], dict[str, Any]]
_ACTION_HOOKS: dict[str, ActionHook] = {}


def register_action(action: str, hook: ActionHook) -> None:
    """Register a $default action hook (idempotent per action name)."""
    _ACTION_HOOKS[action] = hook


_connection_repo: ConnectionRepository | None = None
_registry: ChannelRegistry | None = None


def _repo() -> ConnectionRepository:
    global _connection_repo  # noqa: PLW0603
    if _connection_repo is None:
        _connection_repo = ConnectionRepository()
    return _connection_repo


def _get_registry() -> ChannelRegistry:
    global _registry  # noqa: PLW0603
    if _registry is None:
        _registry = ChannelRegistry()
    return _registry


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def connect(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """$connect — store the authenticated connection."""
    connection_id = event["requestContext"]["connectionId"]
    authorizer = event.get("requestContext", {}).get("authorizer", {})
    user_id = authorizer.get("userId") or authorizer.get("principalId")
    tenant_id = authorizer.get("tenantId") or authorizer.get("tenant_id") or ""

    if not user_id:
        logger.warning("No user ID in authorizer context", connection_id=connection_id)
        return {"statusCode": 401, "body": "Unauthorized"}

    logger.info("WebSocket connect", connection_id=connection_id, user_id=user_id)
    metrics.add_metric(name="WebSocketConnections", unit=MetricUnit.Count, value=1)
    _repo().store_connection(
        connection_id=connection_id,
        user_id=user_id,
        tenant_id=tenant_id,
        teams=str(authorizer.get("teams") or ""),
    )
    return {"statusCode": 200}


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def disconnect(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """$disconnect — remove the connection AND its channel subscriptions."""
    connection_id = event["requestContext"]["connectionId"]
    logger.info("WebSocket disconnect", connection_id=connection_id)
    metrics.add_metric(name="WebSocketDisconnections", unit=MetricUnit.Count, value=1)

    # Clean up channel subscriptions first so a dropped socket never leaves
    # dangling reverse-index rows that would keep receiving fan-out.
    try:
        removed = _get_registry().cleanup_connection(connection_id)
        if removed:
            metrics.add_metric(
                name="ChannelSubscriptionsCleaned", unit=MetricUnit.Count, value=removed
            )
    except Exception:  # noqa: BLE001 — cleanup is best-effort, never block disconnect
        logger.exception("Channel-subscription cleanup failed", connection_id=connection_id)

    _repo().remove_connection(connection_id)
    return {"statusCode": 200}


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def default_handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """$default — heartbeat / subscribe / unsubscribe / registered actions."""
    connection_id = event["requestContext"]["connectionId"]

    try:
        body = json.loads(event.get("body", "{}"))
    except json.JSONDecodeError:
        logger.warning("Invalid JSON in WebSocket message", connection_id=connection_id)
        return {"statusCode": 400, "body": "Invalid JSON"}

    # Reject non-object JSON (arrays, null, strings, numbers): the action/channel
    # lookups below assume a dict, and ``body.get`` would raise on those.
    if not isinstance(body, dict):
        logger.warning("Non-object WebSocket message body", connection_id=connection_id)
        return {"statusCode": 400, "body": "Invalid message"}

    action = body.get("type") or body.get("action")

    if action == "heartbeat":
        _repo().update_heartbeat(connection_id)
        metrics.add_metric(name="WebSocketHeartbeats", unit=MetricUnit.Count, value=1)
        return {"statusCode": 200}

    if action == "subscribe":
        return handle_subscribe(event, connection_id, body)

    if action == "unsubscribe":
        return handle_unsubscribe(event, connection_id, body)

    hook = _ACTION_HOOKS.get(action or "")
    if hook is not None:
        return hook(event, connection_id, body)

    logger.warning("Unknown message type", connection_id=connection_id, message_type=action)
    return {"statusCode": 400, "body": "Unknown message type"}
