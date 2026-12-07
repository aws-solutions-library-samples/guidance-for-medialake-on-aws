"""Concrete tenant seed providers — the single source of truth for what a tenant
is seeded with, registered against :mod:`shared_utilities.system_seed_registry`.

This module replaces the hand-written inline DynamoDB seed in
``infra/stacks/config_service_stack.py::_initialize_defaults`` and the duplicated
``SYSTEM_COLLECTION_TYPES`` constant in ``backend/src/config/api/repository.py``
(which had already drifted from each other). Both the deploy-time custom resource
and the runtime provisioning worker import the providers here, so the ``default``
tenant and every new tenant are seeded from the SAME definitions.

Adding a new seedable resource type
------------------------------------
Add ONE provider class here (or in the owning domain) and call
``register_seed_provider(...)`` — the deploy CR and runtime worker pick it up with
no engine change ("adopt without rework"). Choose the strategy:

* PER_TENANT — you write tenant-partition rows (like collection types). Implement
  ``seed`` with conditional (create-only) writes when ``ctx.force`` is False and
  unconditional overwrites when True.
* SHARED_SYSTEM — the platform catalog already lives once under a ``SYSTEM#…``
  partition (schemas, prompts, node presets, templates). Your ``seed`` writes
  nothing to the catalog; it only lets the registry record the tenant's default
  delegation posture via ``ctx.delegation_writer``. The catalog itself is
  (re)seeded by its own domain deploy seeder.

Delegation postures
---------------------------
Each provider names the ``delegation_capability`` it governs and its default
posture. The platform admin can later reserve/force/delegate per tenant; seeding
the default posture from day one means a new tenant is governed immediately rather
than falling through to the model default lazily.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from shared_utilities.system_seed_registry import (
    SeedContext,
    SeedProvider,
    SeedStrategy,
    register_seed_provider,
)

# ---------------------------------------------------------------------------
# Delegation posture vocabulary (mirrors tenants.domain.delegation, kept as bare
# strings so this shared-layer module never imports the tenants domain package —
# per-domain layers package ``domain`` as a bare name and would collide).
# ---------------------------------------------------------------------------

POSTURE_DELEGATED = "delegated"
POSTURE_RESERVED = "reserved"

# Capability identifiers (must match tenants.domain.delegation.known_capabilities()).
CAP_FEATURES = "features"
CAP_LIMITS = "limits"
CAP_BRANDING = "branding"
CAP_COLLECTION_TYPES = "collection_types"
CAP_TEMPLATES = "templates"
CAP_SCHEMAS = "schemas"
CAP_PROMPTS = "prompts"
CAP_NODE_PRESETS = "node_presets"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _write_delegation(ctx: SeedContext, capability: str, posture: str) -> None:
    """Persist the tenant's default posture for a capability.

    Never seed a posture for the ``default`` tenant — the platform tenant governs
    itself and carries the platform plane.

    Postures are platform-admin-authored GOVERNANCE state, not platform
    definitions, and the writer is an unconditional upsert. So:

    * On **create** (``force=False``) of a non-default tenant a writer is
      REQUIRED: the runtime provisioning worker supplies it, and a missing writer
      would leave a brand-new tenant with no postures. Raise rather than silently
      skip, matching the worker's fail-loud contract (retry -> DLQ), so an
      incompletely seeded tenant can never be marked provisioned.
    * On **reconcile** (``force=True``) postures are deliberately NOT rewritten:
      re-applying defaults would clobber any posture a platform admin has since
      set (e.g. a capability they reserved). The deploy seed therefore passes
      ``delegation_writer=None`` and this is an intentional no-op there.
    """
    if ctx.is_default:
        return
    if ctx.delegation_writer is None:
        if ctx.force:
            return  # reconcile: never clobber admin-authored governance
        raise RuntimeError(
            f"delegation_writer is required to seed posture '{capability}' for new "
            f"tenant {ctx.tenant_id}; refusing to leave the tenant ungoverned"
        )
    ctx.delegation_writer(ctx.tenant_id, capability, posture, None)


# ---------------------------------------------------------------------------
# Tenant CONFIG record (PER_TENANT) — the always-a-tenant contract row.
# ---------------------------------------------------------------------------

#: Feature-flag catalog new tenants inherit. This is the platform-plane "tenant
#: defaults" (see config repository ``update_system_settings`` docstring). The
#: ``default`` tenant is seeded with the same catalog by the deploy CR.
#:
#: Kept in lock-step with the authoritative domain model
#: ``tenants.domain.models.TenantFeatures`` (four tenant capabilities; guarded by
#: ``backend/tests/tenants/test_seed_provider_hydration.py``). ``ai_tagging`` /
#: ``video_transcription`` were removed from that model (they are *workflows*,
#: not tenant features — see ``tenants.api.models.TenantFeatureFlags``) and must
#: NOT be seeded here: a force reconcile would otherwise push dead flags onto
#: every tenant.
DEFAULT_FEATURE_FLAGS: dict[str, bool] = {
    "semantic_search": True,
    "workflow_canvas": True,
    "api_keys": True,
    "onboarding_enabled": True,
}

#: Default tenant resource limits.
DEFAULT_LIMITS: dict[str, int] = {
    "max_users": 100,
    "max_storage_gb": 100,
    "max_assets": 10000,
    "max_collections": 1000,
}

#: Display name seeded for the bootstrap ``default`` tenant. ``Tenant.name`` is a
#: REQUIRED model field, and the default tenant is created ONLY by the deploy
#: seed (never through the tenants-service create path, which supplies its own
#: name), so the seed must carry it or ``get_tenant("default")`` fails validation.
DEFAULT_TENANT_NAME = "Default Organization"


@dataclass(frozen=True)
class TenantConfigSeedProvider:
    """Seeds the tenant CONFIG row (feature flags + limits + branding scaffold).

    PER_TENANT: writes ``TENANT#{tenant_id} / CONFIG``. For a brand-new tenant the
    tenants service already writes the CONFIG row from the create request; this
    provider BACKFILLS the platform-default feature flags and limits when absent
    (create-only) so a tenant that was created without them still inherits the
    platform catalog, and force-upserts the status on reconcile — never clobbering
    a tenant admin's own flag edits (each flag is set with ``if_not_exists`` when
    not forcing).
    """

    resource: str = "tenant-config"
    strategy: SeedStrategy = SeedStrategy.PER_TENANT
    table_env_vars: tuple[str, ...] = ("CONFIG_TABLE_NAME",)
    delegation_capability: str | None = None  # governs several caps, seeded below

    def definition_fingerprint(self) -> Any:
        # Deliberately covers ONLY what a force reconcile re-applies (flags +
        # limits). Delegation postures are excluded on purpose: they are
        # platform-admin-authored governance that reconcile never rewrites (see
        # ``_write_delegation``), so a posture-default change cannot affect an
        # existing tenant and folding it in would only trigger no-op reconciles.
        return {
            "feature_flags": DEFAULT_FEATURE_FLAGS,
            "limits": DEFAULT_LIMITS,
        }

    def seed(self, ctx: SeedContext) -> list[str]:
        table = ctx.tables.get("CONFIG_TABLE_NAME")
        if table is None:
            return []
        key = {"PK": f"TENANT#{ctx.tenant_id}", "SK": "CONFIG"}
        now = _now()
        # ``Tenant.name`` is required. The default tenant is seeded only here, so
        # it must carry a name; a non-default tenant's row is authored by the
        # tenants service (which supplies the name), so the provider only ever
        # backfills a name when the row is somehow absent — using a safe fallback
        # and never overwriting an existing one.
        name = DEFAULT_TENANT_NAME if ctx.is_default else ctx.tenant_id

        if ctx.force:
            # Reconcile step 1: ensure the row and its map attributes EXIST
            # (create-if-absent), never clobbering tenant edits. A nested member
            # SET fails if the parent map is missing, so the maps must be seeded
            # before step 2 can backfill members (mirrors update_system_settings).
            table.update_item(
                Key=key,
                UpdateExpression=(
                    "SET entity_type = if_not_exists(entity_type, :et), "
                    "tenant_id = if_not_exists(tenant_id, :tid), "
                    "#n = if_not_exists(#n, :name), "
                    "#s = if_not_exists(#s, :active), "
                    "is_default = if_not_exists(is_default, :isdef), "
                    "feature_flags = if_not_exists(feature_flags, :empty), "
                    "limits = if_not_exists(limits, :empty), "
                    "branding = if_not_exists(branding, :br), "
                    "created_at = if_not_exists(created_at, :now), "
                    "updated_at = :now"
                ),
                ExpressionAttributeNames={"#s": "status", "#n": "name"},
                ExpressionAttributeValues={
                    ":et": "TENANT",
                    ":tid": ctx.tenant_id,
                    ":name": name,
                    ":active": "active",
                    ":isdef": ctx.is_default,
                    ":empty": {},
                    ":br": {},
                    ":now": now,
                },
            )
            # Reconcile step 2: backfill each default flag/limit MEMBER only when
            # absent, so a newly shipped default lands on already-provisioned
            # tenants while any tenant-set value is preserved. This is the whole
            # point of a force reconcile — a change to DEFAULT_FEATURE_FLAGS /
            # DEFAULT_LIMITS must reach existing tenants.
            self._backfill_map_members(table, key, "feature_flags", DEFAULT_FEATURE_FLAGS)
            self._backfill_map_members(table, key, "limits", DEFAULT_LIMITS)
        else:
            item = {
                **key,
                "entity_type": "TENANT",
                "tenant_id": ctx.tenant_id,
                "name": name,
                "status": "active",
                "is_default": ctx.is_default,
                "feature_flags": dict(DEFAULT_FEATURE_FLAGS),
                "limits": dict(DEFAULT_LIMITS),
                "branding": {},
                "created_at": now,
                "updated_at": now,
            }
            try:
                table.put_item(Item=item, ConditionExpression="attribute_not_exists(PK)")
            except _cc_failed(table):
                # Row already written by the tenants service create — backfill
                # without clobbering existing values (name included: the tenants
                # service is authoritative for it). Ensure the maps exist, then
                # backfill each default MEMBER only when absent — the same
                # per-member semantics as the force-reconcile path, so a default
                # flag/limit the create request did not carry still lands on the
                # new tenant (a whole-map if_not_exists would be a no-op whenever
                # the tenants service wrote the map, which it always does).
                table.update_item(
                    Key=key,
                    UpdateExpression=(
                        "SET feature_flags = if_not_exists(feature_flags, :empty), "
                        "limits = if_not_exists(limits, :empty), "
                        "branding = if_not_exists(branding, :br)"
                    ),
                    ExpressionAttributeValues={":empty": {}, ":br": {}},
                )
                self._backfill_map_members(table, key, "feature_flags", DEFAULT_FEATURE_FLAGS)
                self._backfill_map_members(table, key, "limits", DEFAULT_LIMITS)

        # Platform-controlled postures for the tenant-config capabilities. These
        # are delegated by default (the tenant admin may edit their own flags,
        # limits, branding) — the platform admin can later reserve/force them.
        _write_delegation(ctx, CAP_FEATURES, POSTURE_DELEGATED)
        _write_delegation(ctx, CAP_LIMITS, POSTURE_DELEGATED)
        _write_delegation(ctx, CAP_BRANDING, POSTURE_DELEGATED)
        return [f"TENANT#{ctx.tenant_id}/CONFIG"]

    @staticmethod
    def _backfill_map_members(
        table: Any, key: dict[str, str], attr: str, defaults: dict[str, Any]
    ) -> None:
        """Set each ``defaults`` member of a map attribute only when absent.

        Used by both the create-path fallback and the force-reconcile path so a
        newly shipped default flag/limit is added to already-provisioned tenants
        while any tenant-set member value is preserved (``if_not_exists`` per
        member). The parent map must already exist (the caller seeds it first).

        All members are set in ONE ``update_item`` (one ``SET`` clause per
        member) rather than one call per member: this halves the write fan-out
        of the deploy-time cross-tenant reconcile sweep, which runs the backfill
        for every provisioned tenant. Attribute and member names are aliased to
        avoid DynamoDB reserved-word collisions (``limits``, member names).
        """
        if not defaults:
            return
        names: dict[str, str] = {"#m": attr}
        values: dict[str, Any] = {}
        clauses: list[str] = []
        for i, (member, value) in enumerate(defaults.items()):
            names[f"#k{i}"] = member
            values[f":v{i}"] = value
            clauses.append(f"#m.#k{i} = if_not_exists(#m.#k{i}, :v{i})")
        table.update_item(
            Key=key,
            UpdateExpression="SET " + ", ".join(clauses),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )


# ---------------------------------------------------------------------------
# System collection types (PER_TENANT).
# ---------------------------------------------------------------------------

#: The system collection types every tenant is seeded with. This is now the ONLY
#: definition of this data (previously duplicated in the CDK stack and the config
#: repository, which had drifted on ``allowed_item_types``/``description``).
SYSTEM_COLLECTION_TYPES: tuple[dict[str, Any], ...] = (
    {
        "id": "ct-system-general",
        "name": "General",
        "description": "General purpose collection",
        "color": "#6B7280",
        "icon": "Folder",
        "allowed_item_types": ["image", "video", "audio", "document", "other"],
    },
    {
        "id": "ct-system-project",
        "name": "Project",
        "description": "Project-related assets",
        "color": "#3B82F6",
        "icon": "Work",
        "allowed_item_types": ["image", "video", "audio", "document"],
    },
    {
        "id": "ct-system-archive",
        "name": "Archive",
        "description": "Archived assets",
        "color": "#9CA3AF",
        "icon": "Archive",
        "allowed_item_types": ["image", "video", "audio", "document", "other"],
    },
)


@dataclass(frozen=True)
class CollectionTypesSeedProvider:
    """Seeds the system collection types under the tenant's SYSTEM sub-partition.

    Item shape matches ``config.api.repository.ConfigRepository.initialize_defaults``
    (``PK=TENANT#{tenant}#SYSTEM``, ``SK=COLLTYPE#{id}``) so the config read paths
    hydrate the seeded rows unchanged.
    """

    resource: str = "collection-types"
    strategy: SeedStrategy = SeedStrategy.PER_TENANT
    table_env_vars: tuple[str, ...] = ("CONFIG_TABLE_NAME",)
    delegation_capability: str | None = CAP_COLLECTION_TYPES

    def definition_fingerprint(self) -> Any:
        return list(SYSTEM_COLLECTION_TYPES)

    def seed(self, ctx: SeedContext) -> list[str]:
        table = ctx.tables.get("CONFIG_TABLE_NAME")
        if table is None:
            return []
        now = _now()
        written: list[str] = []
        for ct in SYSTEM_COLLECTION_TYPES:
            item = {
                "PK": f"TENANT#{ctx.tenant_id}#SYSTEM",
                "SK": f"COLLTYPE#{ct['id']}",
                "entity_type": "COLLECTION_TYPE",
                "tenant_id": ctx.tenant_id,
                "is_active": True,
                "is_system": True,
                "created_at": now,
                "updated_at": now,
                **ct,
            }
            if ctx.force:
                table.put_item(Item=item)
                written.append(ct["id"])
            else:
                try:
                    # Composite-key create-only guard: check the FULL key so each
                    # distinct COLLTYPE# sort key under the shared
                    # ``TENANT#{id}#SYSTEM`` partition is created, and only a
                    # re-seed of the SAME type is skipped (matches the
                    # composite-key idiom used elsewhere, e.g. the worker's
                    # membership write and ``seed_role_resolved_permissions``).
                    table.put_item(
                        Item=item,
                        ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
                    )
                    written.append(ct["id"])
                except _cc_failed(table):
                    pass
        _write_delegation(ctx, CAP_COLLECTION_TYPES, POSTURE_DELEGATED)
        return written


# ---------------------------------------------------------------------------
# Shared-system catalogs (SHARED_SYSTEM) — schemas, prompts, node presets,
# templates. The catalog lives ONCE under a SYSTEM#… partition and every tenant
# reads it via fallback, so there is nothing to copy per tenant. We only seed the
# tenant's governance posture. Reserved by default: the shipped catalog is the
# platform's; a tenant admin gets its own overrides only where the platform
# delegates. The platform admin flips these to ``delegated`` per tenant as needed.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _SharedSystemGovernanceProvider:
    """Base for SHARED_SYSTEM providers that only seed a delegation posture."""

    resource: str
    delegation_capability: str
    default_posture: str = POSTURE_RESERVED
    strategy: SeedStrategy = SeedStrategy.SHARED_SYSTEM
    table_env_vars: tuple[str, ...] = field(default_factory=tuple)

    def definition_fingerprint(self) -> Any:
        # Governance-only: the fingerprint is the capability + its default posture.
        # The shared catalog's own contents are fingerprinted by its owning
        # domain's deploy seeder, not here.
        return {"capability": self.delegation_capability, "default_posture": self.default_posture}

    def seed(self, ctx: SeedContext) -> list[str]:
        _write_delegation(ctx, self.delegation_capability, self.default_posture)
        return [f"delegation:{self.delegation_capability}={self.default_posture}"]


# ---------------------------------------------------------------------------
# Registration — the single place the full seed surface is declared.
# ---------------------------------------------------------------------------


def register_all_providers() -> None:
    """Register every built-in seed provider. Idempotent; safe at import time."""
    register_seed_provider(TenantConfigSeedProvider())
    register_seed_provider(CollectionTypesSeedProvider())
    register_seed_provider(
        _SharedSystemGovernanceProvider(resource="schemas", delegation_capability=CAP_SCHEMAS)
    )
    register_seed_provider(
        _SharedSystemGovernanceProvider(resource="prompts", delegation_capability=CAP_PROMPTS)
    )
    register_seed_provider(
        _SharedSystemGovernanceProvider(resource="templates", delegation_capability=CAP_TEMPLATES)
    )
    register_seed_provider(
        _SharedSystemGovernanceProvider(
            resource="node-presets", delegation_capability=CAP_NODE_PRESETS
        )
    )


# ---------------------------------------------------------------------------
# Internal helper
# ---------------------------------------------------------------------------


def _cc_failed(table: Any) -> type[Exception]:
    """Resolve the ConditionalCheckFailedException from the table's own client."""
    return table.meta.client.exceptions.ConditionalCheckFailedException


# Register on import so both the deploy CR and the runtime worker see the full
# surface simply by importing this module.
register_all_providers()


# Static type check: every provider satisfies the SeedProvider protocol.
_PROVIDER_CHECK: SeedProvider = TenantConfigSeedProvider()
