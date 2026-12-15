"""WebSocket subscribe/unsubscribe handling for the ``$default`` route.

Pure of any Lambda runtime/config so it is unit-testable; the live
``ws.handlers.default_handler`` delegates here. ``registry`` is injectable.

Identity (tenant/user) always comes from the AUTHENTICATED connection's
authorizer context ($connect authorizer), never a client-supplied channel
string.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger

from transport.registry import ChannelRegistry

logger = Logger(child=True)

NOTIFICATIONS_DOMAIN = "notifications"


def user_channel(user_id: str) -> str:
    """The canonical channel for a user's personal notifications."""
    return f"{NOTIFICATIONS_DOMAIN}:user:{user_id}"


def is_user_notification_channel(channel: str) -> bool:
    """True for the per-user notifications channel."""
    return channel.startswith(f"{NOTIFICATIONS_DOMAIN}:user:")


def connection_identity(event: dict[str, Any]) -> tuple[str, str]:
    """Resolve (tenant_id, user_id) from the connection's authorizer context."""
    authorizer = event.get("requestContext", {}).get("authorizer", {})
    tenant_id = authorizer.get("tenantId") or authorizer.get("tenant_id") or ""
    user_id = authorizer.get("userId") or authorizer.get("principalId") or ""
    return tenant_id, user_id


def parse_teams(raw: Any) -> frozenset[str]:
    """The team ids in a ``custom:teams`` claim string (comma-separated)."""
    if not isinstance(raw, str):
        return frozenset()
    return frozenset(t.strip() for t in raw.split(",") if t.strip())


def connection_teams(event: dict[str, Any]) -> frozenset[str]:
    """The connection's team ids from the authorizer context (empty when absent)."""
    authorizer = event.get("requestContext", {}).get("authorizer", {})
    return parse_teams(authorizer.get("teams"))


def handle_subscribe(
    event: dict[str, Any], connection_id: str, body: dict[str, Any], *, registry: Any = None
) -> dict[str, Any]:
    """Authorize + record a channel subscription."""
    channel = body.get("channel", "")
    if not channel or not isinstance(channel, str):
        return {"statusCode": 400, "body": "Missing channel"}

    # Lazy import so a test patching ``transport.authorizer.authorize_subscription``
    # rebinds the name this call actually uses.
    from transport.authorizer import authorize_subscription, subscription_ancestors

    tenant_id, user_id = connection_identity(event)
    if not authorize_subscription(
        channel,
        connection_tenant=tenant_id,
        connection_user=user_id,
        connection_teams=connection_teams(event),
    ):
        return {"statusCode": 403, "body": "Forbidden"}

    try:
        ancestors = subscription_ancestors(channel, tenant_id)
    except Exception:  # noqa: BLE001 - a subscription that cannot be tracked is refused
        logger.exception("Could not resolve the ancestors of a subscription; refusing it")
        return {"statusCode": 503, "body": "Unavailable"}

    target = registry or ChannelRegistry()
    if ancestors:
        target.subscribe(tenant_id, channel, connection_id, ancestors=ancestors)
    else:
        target.subscribe(tenant_id, channel, connection_id)
    return {"statusCode": 200}


def handle_unsubscribe(
    event: dict[str, Any], connection_id: str, body: dict[str, Any], *, registry: Any = None
) -> dict[str, Any]:
    """Remove a channel subscription."""
    channel = body.get("channel", "")
    if not channel or not isinstance(channel, str):
        return {"statusCode": 400, "body": "Missing channel"}
    tenant_id, _user = connection_identity(event)
    (registry or ChannelRegistry()).unsubscribe(tenant_id, channel, connection_id)
    return {"statusCode": 200}
