"""Tenant seed registry — the scale-ready seam for seeding a tenant's resources.

This module is the ONE place that knows *how to seed a tenant across all resource
types*. It mirrors the "adopt without engine rework" pattern already used by
``shared_utilities.resource_registry``: a new resource type becomes
seedable by registering ONE :class:`SeedProvider` — the deploy-time custom
resource and the runtime provisioning worker both drive the SAME registry, so
the two paths can never drift on *which* resources a tenant gets.

Why this exists
---------------
Before this module there were three unrelated seeding mechanisms that had already
drifted (permissions had a mature single-source-of-truth + reconcile path; the
tenant CONFIG record + collection types were hand-written inline in the CDK stack
AND duplicated in the config repository; other resource types were seeded lazily,
per-domain, or not at all for new tenants). New tenants therefore did NOT reliably
receive the same data as the ``default`` tenant, and definition changes had no
propagation path. This registry unifies all of that behind one contract.

Two seed strategies
--------------------
Resources persist their "system" defaults in one of two shapes, and the registry
models both so a provider only declares which one it uses:

* :attr:`SeedStrategy.PER_TENANT` — the seed writes rows under the tenant's own
  partition (``TENANT#{tenant_id}#…``). Each tenant gets its OWN materialized copy
  (permission sets, collection types, the tenant CONFIG record). These support
  cross-tenant reconciliation: a definition change is re-applied to every existing
  tenant.
* :attr:`SeedStrategy.SHARED_SYSTEM` — the platform's system catalog already lives
  ONCE in a shared, cross-tenant-readable partition (``SYSTEM#SCHEMAS``,
  ``SYSTEM#NODES`` presets, system prompts owned by ``system``, system templates).
  A new tenant *inherits* these through each domain's read fallback, so there is
  nothing to copy per tenant. What a new tenant needs here is its **delegation
  posture** (what the platform admin lets this tenant override) written from day
  one. The shared catalog itself is (re)seeded by its owning domain's own deploy
  seeder — this registry does NOT duplicate that write; it records the per-tenant
  governance the platform admin controls.

Delegation integration
-------------------------------
The platform admin defines what each new tenant may or may not change. Every
provider may declare a ``delegation_capability`` (the identifier from
``tenants.domain.delegation``). On seed, the registry writes that capability's
default posture for the new tenant via the injected ``delegation_writer`` so the
tenant comes up already governed — reserved capabilities are locked, delegated
ones are tenant-changeable — rather than relying on a lazy fallback.

Purity
------
This module is pure Python — no ``boto3`` / no AWS SDK import — so it is unit
testable and safe to import from both a Lambda layer and the CDK synth process.
Providers receive an injected DynamoDB ``table`` resource (and an optional
``delegation_writer`` callable) and own their own item shapes.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "SeedContext",
    "SeedProvider",
    "SeedStrategy",
    "clear_registry",
    "get_seed_provider",
    "iter_seed_providers",
    "reconcile_tenant",
    "register_seed_provider",
    "registered_seed_resources",
    "registry_definitions_hash",
    "seed_tenant",
]


class SeedStrategy(StrEnum):
    """How a resource type's system defaults are materialized for a tenant."""

    #: Rows written under the tenant's own partition; each tenant gets a copy and
    #: the seed can be reconciled (re-applied) to existing tenants on change.
    PER_TENANT = "per_tenant"
    #: The system catalog lives once in a shared cross-tenant partition; the tenant
    #: inherits it via read-fallback. Only the tenant's delegation posture is
    #: written per tenant.
    SHARED_SYSTEM = "shared_system"


# A callable the registry hands each provider so it can persist the platform-
# controlled delegation posture for the tenant. Kept as a plain callable (not a
# repository import) so this pure module never depends on the tenants domain.
#   (tenant_id, capability, posture, forced_value) -> None
DelegationWriter = Any


@dataclass(frozen=True)
class SeedContext:
    """Everything a provider needs to seed one tenant, injected by the registry.

    Attributes:
        tenant_id: The tenant being seeded.
        is_default: Whether this is the bootstrap ``default`` tenant (deploy-time).
            Providers use it for any default-only carve-out (mirrors the
            permissions ``platform.*:*`` carve-out).
        force: When True, unconditionally overwrite existing rows (deploy-time
            upsert / reconcile). When False, create-only (safe for a brand-new
            tenant and idempotent event redelivery).
        tables: Map of ``table_env_var`` -> boto3 DynamoDB Table resource, so one
            provider can address its own table without importing infra. The
            registry driver resolves these once and shares them across providers.
        delegation_writer: Optional callable to persist a delegation posture, or
            None when the caller has no tenants-table access (e.g. a deploy seed
            that only owns the resource table). Signature:
            ``(tenant_id, capability, posture, forced_value=None) -> None``.
        actor: The system actor string recorded on writes ("system").
    """

    tenant_id: str
    is_default: bool
    force: bool
    tables: dict[str, Any] = field(default_factory=dict)
    delegation_writer: DelegationWriter | None = None
    actor: str = "system"


@runtime_checkable
class SeedProvider(Protocol):
    """The contract a resource type implements to become tenant-seedable.

    A provider is registered ONCE (module import time) and is then driven by both
    the deploy custom resource and the runtime provisioning worker. It must be
    idempotent: honoring ``ctx.force`` for overwrite-vs-create-only, and safe to
    run repeatedly on event redelivery.
    """

    #: Stable resource key (plural route noun where one exists), e.g. "collection-types".
    resource: str

    #: Which materialization strategy this provider uses.
    strategy: SeedStrategy

    #: DynamoDB table env var names this provider reads from ``ctx.tables``.
    #: Empty for SHARED_SYSTEM providers that only write a delegation posture
    #: (the tenants table is reached through ``ctx.delegation_writer``).
    table_env_vars: tuple[str, ...]

    #: The delegation capability (``tenants.domain.delegation``) whose default
    #: posture this provider seeds for the tenant, or None if it governs nothing.
    delegation_capability: str | None

    def definition_fingerprint(self) -> Any:
        """A JSON-serializable snapshot of this provider's seed definitions.

        Folded into :func:`registry_definitions_hash` so a change to any
        provider's shipped data triggers CloudFormation to re-invoke the deploy
        seed (and therefore the cross-tenant reconcile). MUST be deterministic.
        """
        ...

    def seed(self, ctx: SeedContext) -> list[str]:
        """Seed this resource for one tenant. Returns the ids/keys written."""
        ...


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

_REGISTRY: dict[str, SeedProvider] = {}


def register_seed_provider(provider: SeedProvider) -> None:
    """Register (or replace) a seed provider. Idempotent — safe at import time."""
    if not isinstance(provider.strategy, SeedStrategy):
        raise TypeError(
            f"Provider '{provider.resource}' has invalid strategy {provider.strategy!r}"
        )
    _REGISTRY[provider.resource] = provider


def get_seed_provider(resource: str) -> SeedProvider | None:
    """Look up a registered provider by resource key, or None."""
    return _REGISTRY.get(resource)


def iter_seed_providers() -> list[SeedProvider]:
    """All registered providers, ordered deterministically by resource key."""
    return [_REGISTRY[k] for k in sorted(_REGISTRY)]


def registered_seed_resources() -> list[str]:
    """The resource keys currently registered (sorted)."""
    return sorted(_REGISTRY)


def clear_registry() -> None:
    """Remove all providers. Test-only helper for isolation."""
    _REGISTRY.clear()


# ---------------------------------------------------------------------------
# Orchestration — driven by BOTH the deploy CR and the runtime worker
# ---------------------------------------------------------------------------


def seed_tenant(ctx: SeedContext) -> dict[str, list[str]]:
    """Run every registered provider for one tenant.

    Each provider seeds its resource rows (PER_TENANT) or is a no-op on the shared
    catalog (SHARED_SYSTEM), and — if it declares one — writes the tenant's
    default delegation posture through ``ctx.delegation_writer``.

    Returns a per-resource map of the ids/keys each provider wrote (useful for
    logging and the guardrail test). Providers are independent; one provider's
    failure raises (so the caller can retry / DLQ) rather than silently skipping
    the rest — a partially-seeded tenant must be observable, matching the
    permissions worker's fail-loud contract.
    """
    written: dict[str, list[str]] = {}
    for provider in iter_seed_providers():
        written[provider.resource] = provider.seed(ctx)
    return written


def reconcile_tenant(ctx: SeedContext) -> dict[str, list[str]]:
    """Re-apply the seed to an EXISTING tenant (force overwrite of system rows).

    Identical to :func:`seed_tenant` but asserts ``force=True`` — used by the
    deploy-time cross-tenant reconcile sweep when a provider's definitions change.
    Providers are responsible for only overwriting the SYSTEM rows they own and
    never clobbering tenant-authored customizations (the same discipline the
    permissions sweep follows).
    """
    if not ctx.force:
        raise ValueError("reconcile_tenant requires ctx.force=True")
    return seed_tenant(ctx)


def registry_definitions_hash() -> str:
    """Stable SHA-256 hex digest over every provider's definition fingerprint.

    Passed as a CloudFormation CustomResource property (``DefinitionsHash``) so a
    change to ANY registered provider's shipped data forces an Update event and
    therefore the cross-tenant reconcile — closing the silent-no-update gap for
    every resource at once (the permissions module solved this for itself; the
    registry generalizes it). Deterministic: providers and keys are sorted.
    """
    payload = {
        provider.resource: provider.definition_fingerprint() for provider in iter_seed_providers()
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
