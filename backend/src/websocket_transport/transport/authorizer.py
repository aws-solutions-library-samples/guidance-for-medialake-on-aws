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

import inspect
from collections.abc import Callable
from typing import Any

from .channels import parse_channel

# A subscribe-authorizer hook: (channel, connection_tenant, connection_user) -> bool.
# A hook that decides on team membership also declares a keyword-only
# ``connection_teams`` (a frozenset of the connection's team ids); the transport passes
# it to such hooks only, so every other domain's three-argument hook keeps working.
SubscribeAuthorizer = Callable[..., bool]

_REGISTRY: dict[str, SubscribeAuthorizer] = {}

#: A hook that names the resources ABOVE a channel's resource: ``(channel, tenant) -> ids``.
#: A domain whose access flows down a hierarchy (collections) registers one, so the
#: subscription is recorded under its ancestors and a change on an ancestor can re-check it.
AncestorResolver = Callable[[str, str], list[str]]

_ANCESTORS: dict[str, AncestorResolver] = {}


def _wants_teams(hook: Callable[..., Any]) -> bool:
    """Whether ``hook`` declares ``connection_teams`` (or takes ``**kwargs``)."""
    try:
        params = inspect.signature(hook).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        p.name == "connection_teams" or p.kind is inspect.Parameter.VAR_KEYWORD for p in params
    )


def register_subscribe_authorizer(domain: str, hook: SubscribeAuthorizer) -> None:
    """Register a per-domain subscribe-authorizer hook."""
    _REGISTRY[domain] = hook


def register_ancestor_resolver(domain: str, resolver: AncestorResolver) -> None:
    """Register the hook that lists the ancestors of a domain's channel resource."""
    _ANCESTORS[domain] = resolver


def subscription_ancestors(channel: str, tenant_id: str) -> list[str]:
    """The ancestor ids to record for a subscription (``[]`` for a flat domain).

    Raises when the domain has a resolver and it cannot answer; the caller then refuses
    the subscription, because one that cannot be tracked could never be revoked.
    """
    parsed = parse_channel(channel)
    resolver = _ANCESTORS.get(parsed.domain) if parsed else None
    return resolver(channel, tenant_id) if resolver else []


def clear_registry() -> None:
    """Test helper — drop all registered hooks."""
    _REGISTRY.clear()
    _ANCESTORS.clear()


def authorize_subscription(
    channel: str,
    *,
    connection_tenant: str,
    connection_user: str,
    connection_teams: frozenset[str] = frozenset(),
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

    ``connection_teams`` is the user's team ids from the verified token's
    ``custom:teams`` claim, carried in the ``$connect`` authorizer context. It reaches
    only hooks that declare it; an empty set means "no team access", never "unknown".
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
    if _wants_teams(hook):
        return hook(
            channel,
            connection_tenant,
            connection_user,
            connection_teams=frozenset(connection_teams),
        )
    return hook(channel, connection_tenant, connection_user)
