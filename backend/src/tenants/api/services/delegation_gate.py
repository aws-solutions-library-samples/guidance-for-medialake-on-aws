"""Delegation enforcement gate — the route-facing half of capability delegation.

Resolves a capability's **effective** delegation posture (an explicit override
record from the tenants repository, else the per-capability default) and enforces
it before a tenant-config write. Platform admins are never gated — they own the
posture — so the gate denies ONLY a non-platform (tenant) admin's change to a
``reserved`` / ``forced`` capability (AC #2/#4). A ``delegated`` capability is
permitted for tenant admins (AC #3).

Kept in the API/services layer (not the pure ``domain`` module) because it reads
the request context + repository; the vocabulary, defaults, and decision live in
``domain.delegation`` (AWS-free, unit-tested there).
"""

from __future__ import annotations

from domain.delegation import (
    DelegationControl,
    DelegationPosture,
    default_posture,
    enforce_tenant_change,
)

# Explicit platform-plane scopes that own delegation (mirrors platform_ops/auth).
# A tenant ``*:*`` never satisfies these (platform carve-out via permission_granted).
_PLATFORM_DELEGATION_SCOPES = (
    "platform.tenants:update",
    "platform.*:*",
    "platform:*",
)


def _resolve_control(repo, tenant_id: str, capability: str) -> DelegationControl:
    """Resolve the effective posture: explicit override record, else the default."""
    record = repo.get_delegation(tenant_id, capability)
    if record is None:
        return DelegationControl(capability=capability, posture=default_posture(capability))
    posture = DelegationPosture(record["posture"])
    return DelegationControl(
        capability=capability,
        posture=posture,
        forced_value=record.get("forced_value"),
    )


def is_platform_actor(ctx) -> bool:
    """Whether the caller holds explicit platform authority (never a tenant ``*:*``)."""
    return any(ctx.has_permission(scope) for scope in _PLATFORM_DELEGATION_SCOPES)


def enforce_capability_change(repo, ctx, tenant_id: str, capability: str) -> None:
    """Gate a tenant-config change for one capability (AC #2/#3/#4).

    * Platform actor → allowed (owns the posture; not gated).
    * Tenant admin + ``delegated`` → allowed (AC #3).
    * Tenant admin + ``reserved`` / ``forced`` → ``DelegationDenied`` (AC #2/#4),
      which the route maps to a ``403`` (never a raw error).
    """
    if is_platform_actor(ctx):
        return
    control = _resolve_control(repo, tenant_id, capability)
    enforce_tenant_change(control)  # raises DelegationDenied on reserved/forced
