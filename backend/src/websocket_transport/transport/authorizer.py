"""Per-domain subscribe-authorizer hook.

Subscription is authorized per resource at subscribe time: the shared realtime
service resolves the channel's resource and verifies
``resource.tenant == connection.tenant`` (a prefix/string check is
insufficient), then delegates the domain-specific decision to a registered
per-domain authorizer hook. Tenant is always taken from the AUTHENTICATED
connection — never a client-supplied channel string.

A domain (e.g. ``executions``) registers a hook that resolves its resource and
returns the authorization decision (reusing the two-lens rule of the pipelines subscribe authorizer).
The service stays domain-agnostic; domain logic lives in the hook.
"""

from __future__ import annotations

from collections.abc import Callable

from .channels import parse_channel

# A subscribe-authorizer hook: (channel, connection_tenant, connection_user) -> bool.
SubscribeAuthorizer = Callable[[str, str, str], bool]

_REGISTRY: dict[str, SubscribeAuthorizer] = {}


def register_subscribe_authorizer(domain: str, hook: SubscribeAuthorizer) -> None:
    """Register a per-domain subscribe-authorizer hook."""
    _REGISTRY[domain] = hook


def clear_registry() -> None:
    """Test helper — drop all registered hooks."""
    _REGISTRY.clear()


def authorize_subscription(
    channel: str,
    *,
    connection_tenant: str,
    connection_user: str,
) -> bool:
    """Authorize a subscribe request for an authenticated connection.

    Generic rule (generalized transport): a tenant-broadcast channel
    ``{domain}:tenant:{id}`` is authorized for ANY domain when ``id`` equals the
    AUTHENTICATED connection's tenant — so a domain can open a tenant-wide
    channel without registering notifications-side code. This is strictly safe:
    the registry keys subscriptions by the connection's tenant and the fanout
    resolves connections by the event's tenant, so even a mis-authorized
    subscription could never receive another tenant's traffic; the id check
    here just refuses the request up front.

    Every other scope denies when: the channel is malformed; no per-domain hook
    is registered for the channel's domain (fail-closed); or the hook returns
    False. The hook is responsible for resolving the resource and verifying
    resource-tenant match against ``connection_tenant`` (never a
    client-supplied value).
    """
    parsed = parse_channel(channel)
    if parsed is None:
        return False
    if not connection_tenant:
        return False
    if parsed.scope == "tenant":
        return parsed.id == connection_tenant
    hook = _REGISTRY.get(parsed.domain)
    if hook is None:
        # Fail-closed: an unknown domain cannot be subscribed to.
        return False
    return hook(channel, connection_tenant, connection_user)
