"""Notifications subscribe-authorizer hook.

The per-user notifications channel ``notifications:user:{userId}`` is how the
notifications service delivers a user's personal notifications over the shared
transport (WST-4). It is a personal channel: like the dashboard hook, it may be
subscribed to ONLY by the connection whose authenticated user equals the
channel's ``{userId}`` segment. Tenant isolation remains structural (the registry
keys every subscription by the authenticated connection's tenant); the hook adds
the per-user check so one user can never watch another user's notifications.
"""

from __future__ import annotations

from transport.authorizer import register_subscribe_authorizer
from transport.channels import parse_channel

_NOTIFICATIONS_DOMAIN = "notifications"
_ALLOWED_SCOPES = frozenset({"user"})


def _authorize_notifications(channel: str, connection_tenant: str, connection_user: str) -> bool:
    """Authorize a per-user notifications channel only for its own user."""
    if not connection_tenant or not connection_user:
        return False
    parsed = parse_channel(channel)
    if parsed is None or parsed.domain != _NOTIFICATIONS_DOMAIN:
        return False
    if parsed.scope not in _ALLOWED_SCOPES:
        return False
    return parsed.id == connection_user


def register() -> None:
    """Register the notifications subscribe-authorizer hook (idempotent)."""
    register_subscribe_authorizer(_NOTIFICATIONS_DOMAIN, _authorize_notifications)
