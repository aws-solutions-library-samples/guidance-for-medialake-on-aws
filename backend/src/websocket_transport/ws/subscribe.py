"""WebSocket subscribe/unsubscribe handling for the ``$default`` route.

Pure of any Lambda runtime/config so it is unit-testable; the live
``ws.handlers.default_handler`` delegates here. ``registry`` is injectable.

Identity (tenant/user) always comes from the AUTHENTICATED connection's
authorizer context ($connect authorizer), never a client-supplied channel
string.
"""

from __future__ import annotations

from typing import Any

from transport.registry import ChannelRegistry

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


def handle_subscribe(
    event: dict[str, Any], connection_id: str, body: dict[str, Any], *, registry: Any = None
) -> dict[str, Any]:
    """Authorize + record a channel subscription."""
    channel = body.get("channel", "")
    if not channel or not isinstance(channel, str):
        return {"statusCode": 400, "body": "Missing channel"}

    # Lazy import so a test patching ``transport.authorizer.authorize_subscription``
    # rebinds the name this call actually uses.
    from transport.authorizer import authorize_subscription

    tenant_id, user_id = connection_identity(event)
    if not authorize_subscription(channel, connection_tenant=tenant_id, connection_user=user_id):
        return {"statusCode": 403, "body": "Forbidden"}

    (registry or ChannelRegistry()).subscribe(tenant_id, channel, connection_id)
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
