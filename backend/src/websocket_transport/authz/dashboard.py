"""Dashboard subscribe-authorizer hook (Dashboard V1.0, T7 / PRD F8).

Registers the ``dashboard`` domain hook with the shared realtime authorizer so
the WS ``$default`` subscribe route authorizes ``dashboard:user:{userId}``
channels (it fails closed for any domain without a registered hook).

STRICTER than the executions hook: a dashboard channel is personal, so it
may only be subscribed to by the connection whose AUTHENTICATED user equals the
channel's ``{userId}`` segment — executions ignores the connection user; the
dashboard hook must use it. Tenant isolation remains structural (the channel
registry keys every subscription by the authenticated connection's tenant), but
the hook still fails closed on a missing tenant, malformed channel, wrong
domain, wrong scope, or user mismatch.
"""

from __future__ import annotations

from transport.authorizer import register_subscribe_authorizer
from transport.channels import parse_channel

_DASHBOARD_DOMAIN = "dashboard"
# V1.0 exposes only the personal layout channel. ``me:favorites`` and the
# tenant-scoped governance channels are out of scope (V1.1).
_ALLOWED_SCOPES = frozenset({"user"})


def _authorize_dashboard(channel: str, connection_tenant: str, connection_user: str) -> bool:
    """Authorize a dashboard channel only for its own authenticated user."""
    if not connection_tenant or not connection_user:
        return False
    parsed = parse_channel(channel)
    if parsed is None or parsed.domain != _DASHBOARD_DOMAIN:
        return False
    if parsed.scope not in _ALLOWED_SCOPES:
        return False
    # The channel's {userId} must be the connection's authenticated user.
    return parsed.id == connection_user


def register() -> None:
    """Register the dashboard subscribe-authorizer hook (idempotent)."""
    register_subscribe_authorizer(_DASHBOARD_DOMAIN, _authorize_dashboard)
