"""Per-capability platform delegation model + enforcement.

Each tenant-configurable capability carries a **delegation posture** that a
platform admin controls:

  * ``delegated`` — the tenant admin may change it (default for most tenant knobs);
  * ``reserved``  — platform-controlled; a tenant admin change is DENIED at the gate;
  * ``forced``    — (feature toggles only) the platform admin pins the toggle to a
    value; a tenant admin override is DENIED.

A small set of capabilities is **never delegatable** (hard platform-only) — the
tenant lifecycle (create/suspend/delete) and the delegation control itself — so a
delegate/force posture on them is rejected at author time.

**Pure domain module: no AWS imports.** The posture records persist in the config
table (``PK=TENANT#{tenantId}``, ``SK=DELEGATION#{capability}``) via the tenants
repository adapter; this module owns the vocabulary, the per-capability defaults,
the author-time validation, and the enforcement decision — all unit-testable
without DynamoDB.

Enforcement (AC #2/#4) is REAL, not cosmetic: the tenant-config routes call
:func:`enforce_tenant_change` before writing, and a reserved/forced capability
raises so the write is denied at the platform gate (not merely hidden in the UI).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class DelegationPosture(StrEnum):
    """The platform-controlled posture for a tenant-configurable capability."""

    DELEGATED = "delegated"  # tenant admin may change
    RESERVED = "reserved"  # platform-controlled; tenant change denied
    FORCED = "forced"  # feature toggle pinned to forced_value; override denied


# ---------------------------------------------------------------------------
# The tenant-configurable capability catalog + per-capability defaults.
#
# Keys are stable capability identifiers used both in the posture record SK and
# by the route gate. Values are the DEFAULT posture applied "from day one" when
# no explicit override exists.
# ---------------------------------------------------------------------------

# Delegated by default — the tenant admin controls unless the platform reserves/forces.
_DELEGATED_BY_DEFAULT: frozenset[str] = frozenset(
    {
        "branding",  # logo, primary color, app name
        "features",  # per-toggle feature flags (semantic search, AI tagging, …)
        "onboarding_experience",  # the tenant onboarding-experience toggle
        "limits",  # tenant limits (as a whole)
        "collection_types",
        "connectors",
    }
)

# Reserved by default, but a platform admin MAY delegate them.
_RESERVED_BY_DEFAULT: frozenset[str] = frozenset(
    {
        "bucket_infrastructure",  # S3 / bucket infra config
        "default_tenant_setting",
        "system_setup_walkthrough",
        "regions_satellites",  # regions / satellites / cross-account onboarding
        "capability_registry",
        # Shared-system catalogs seeded once under a SYSTEM#… partition and
        # inherited by every tenant via read-fallback.
        # Platform-owned by default: the shipped catalog is the platform's, and a
        # tenant admin gets its own overrides only where the platform delegates.
        # The tenant seed registry writes each tenant's default posture from day
        # one so the governance gate is always evaluable.
        "schemas",  # SYSTEM#SCHEMAS field/asset schema catalog
        "prompts",  # system-owned (read-only) prompt catalog
        "templates",  # system template catalog
        "node_presets",  # SYSTEM#NODES preset catalog
    }
)

# Never delegatable — hard platform-only (a delegate/force posture is rejected).
# Tenant lifecycle (create/suspend/delete) and the delegation control itself.
_NEVER_DELEGATABLE: frozenset[str] = frozenset(
    {
        "tenant_lifecycle",
        "delegation_control",
    }
)

# Feature toggles are the only capability family that supports ``forced`` (pinning
# an individual toggle on/off). Everything else supports only delegate/reserve.
_FORCEABLE: frozenset[str] = frozenset({"features"})


class DelegationError(Exception):
    """Base class for delegation model/enforcement violations."""


class InvalidDelegationPosture(DelegationError):
    """An author-time violation: a posture that is not allowed for a capability."""


class DelegationDenied(DelegationError):
    """An enforcement-time denial: a tenant admin change to a reserved/forced capability.

    Carries the offending ``capability`` and the ``posture`` that denied it so the
    route can surface a clear ``403`` (never a raw error).
    """

    def __init__(self, capability: str, posture: DelegationPosture) -> None:
        self.capability = capability
        self.posture = posture
        super().__init__(
            f"Capability '{capability}' is {posture.value} by the platform "
            f"and cannot be changed by a tenant admin."
        )


def known_capabilities() -> frozenset[str]:
    """Every capability this model knows a default posture for."""
    return _DELEGATED_BY_DEFAULT | _RESERVED_BY_DEFAULT | _NEVER_DELEGATABLE


def default_posture(capability: str) -> DelegationPosture:
    """The default posture for a capability when no explicit override exists.

    Never-delegatable capabilities default to ``reserved`` (platform-only); the
    reserved-by-default set defaults to ``reserved``; everything else (incl.
    unknown capabilities, conservatively) is ``delegated`` only if explicitly in
    the delegated set — an unknown capability defaults to ``reserved`` (fail-safe:
    a knob the model does not recognize is not silently tenant-changeable).
    """
    if capability in _DELEGATED_BY_DEFAULT:
        return DelegationPosture.DELEGATED
    # never-delegatable, reserved-by-default, and anything unknown → reserved.
    return DelegationPosture.RESERVED


def is_never_delegatable(capability: str) -> bool:
    return capability in _NEVER_DELEGATABLE


def supports_forced(capability: str) -> bool:
    return capability in _FORCEABLE


@dataclass(frozen=True)
class DelegationControl:
    """A resolved delegation posture for one capability in one tenant.

    ``forced_value`` is meaningful only when ``posture == FORCED`` (feature
    toggles): the value the toggle is pinned to.
    """

    capability: str
    posture: DelegationPosture
    forced_value: bool | None = None


def validate_control(
    capability: str, posture: DelegationPosture, forced_value: bool | None = None
) -> DelegationControl:
    """Author-time validation for setting a capability's posture (AC #1).

    Rejects (``InvalidDelegationPosture``):
      * any non-``reserved`` posture on a never-delegatable capability;
      * ``forced`` on a capability that is not a feature toggle;
      * ``forced`` without a ``forced_value``.
    Returns the validated :class:`DelegationControl` on success.
    """
    if capability not in known_capabilities():
        raise InvalidDelegationPosture(f"Unknown tenant-configurable capability: '{capability}'")

    if is_never_delegatable(capability) and posture is not DelegationPosture.RESERVED:
        raise InvalidDelegationPosture(
            f"Capability '{capability}' is hard platform-only and can only be 'reserved' "
            f"(got '{posture.value}')."
        )

    if posture is DelegationPosture.FORCED:
        if not supports_forced(capability):
            raise InvalidDelegationPosture(
                f"Capability '{capability}' does not support 'forced' (only feature toggles do)."
            )
        if forced_value is None:
            raise InvalidDelegationPosture("A 'forced' posture requires a forced_value.")

    return DelegationControl(capability=capability, posture=posture, forced_value=forced_value)


def enforce_tenant_change(control: DelegationControl) -> None:
    """Enforcement gate (AC #2/#4): may a tenant admin change this capability?

    Called by the tenant-config routes BEFORE persisting a tenant-admin change.
    Raises :class:`DelegationDenied` when the posture is ``reserved`` or
    ``forced`` (the change is denied at the platform gate — real, not cosmetic).
    A ``delegated`` posture returns normally (change permitted, AC #3).
    """
    if control.posture in (DelegationPosture.RESERVED, DelegationPosture.FORCED):
        raise DelegationDenied(control.capability, control.posture)
