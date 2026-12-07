"""Repository layer for Configuration Service data access.

Handles DynamoDB operations for:
- System settings
- System onboarding (platform-level walkthrough)
- Collection types (system defaults)

Tenant CRUD belongs to the tenants service (``backend/src/tenants/``). The
deploy-time default-tenant seed lives in
``infra/stacks/config_service_stack.py::_initialize_defaults`` (every deployment
always has a tenant), not in this repository.

Uses single-table design with PK/SK patterns.
"""

from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from shared_utilities.dynamo_utils import strip_dynamo_keys

from domain.models import (
    CollectionType,
    SystemOnboardingState,
    SystemSettings,
    TenantOnboardingPolicy,
    ThemePolicy,
)

logger = Logger(child=True)

# System onboarding (platform-level) single-record key.
SYSTEM_ONBOARDING_PK = "SYSTEM#ONBOARDING"
SYSTEM_ONBOARDING_SK = "STATE"

# Theme policy (per-tenant) single-record key. Shares the tenant's own
# partition (``TENANT#{id}``) alongside the seeded ``CONFIG`` record.
THEME_POLICY_SK = "THEME_POLICY"
# Per-tenant onboarding policy, in the tenant's own partition (next to THEME_POLICY).
ONBOARDING_POLICY_SK = "ONBOARDING_POLICY"


def theme_policy_key(tenant_id: str) -> dict[str, str]:
    """Primary key for a tenant's theme-policy record."""
    if not tenant_id:
        raise ValueError("tenant_id is required for theme policy keys")
    return {"PK": f"TENANT#{tenant_id}", "SK": THEME_POLICY_SK}


# System collection types — the definition now lives in the shared single source
# of truth ``shared_utilities.system_config_seeds.SYSTEM_COLLECTION_TYPES`` (snake_case
# item shape, shared by the deploy CR + the new-tenant provisioning worker). Re-
# exported here for backward compatibility with any importer of this name; the
# former divergent camelCase copy was removed to end the drift.
from shared_utilities.system_config_seeds import (  # noqa: E402
    SYSTEM_COLLECTION_TYPES as SYSTEM_COLLECTION_TYPES,
)


class ConfigRepository:
    """Repository for Configuration Service data access."""

    def __init__(self, table_name: str):
        self._dynamodb = boto3.resource("dynamodb")
        self._table = self._dynamodb.Table(table_name)

    # =========================================================================
    # System Settings Operations
    # =========================================================================

    def get_system_settings(self, tenant_id: str) -> "SystemSettings | None":
        """Get system settings for a tenant.

        Accepts legacy camelCase keys (``featureFlags``, ``mediaAssets``) as
        well as the new snake_case storage shape produced by the refactor.
        ``InternalModel.extra="ignore"`` discards any non-field keys such as
        ``PK``/``SK``/``tenant_id``/``entity_type``.
        """
        try:
            response = self._table.get_item(
                Key={"PK": f"TENANT#{tenant_id}#SYSTEM_SETTINGS", "SK": "SETTINGS"}
            )
            item = response.get("Item")
            if not item:
                return None
            cleaned = strip_dynamo_keys(
                item, extra_keys=frozenset({"tenantId", "tenant_id", "entity_type"})
            )
            return SystemSettings.model_validate(_normalize_settings_keys(cleaned))
        except Exception as e:
            logger.error("Failed to get system settings", extra={"error": str(e)})
            return None

    def read_system_settings(self, tenant_id: str) -> "SystemSettings":
        """System settings, or the model defaults when no record has been written.

        A fresh install has no SYSTEM_SETTINGS record until an admin first saves the
        tenant-default catalog, and those defaults are what the platform applies in the
        meantime (tenant features default the same way). Returning nothing made the
        Tenant Defaults page report "could not be loaded" on every new deployment, with
        no way to save a first value.
        """
        return self.get_system_settings(tenant_id) or SystemSettings()

    def update_system_settings(
        self, tenant_id: str, changes: dict[str, Any], *, actor: str | None = None
    ) -> "SystemSettings":
        """Apply a partial update to the system settings and return the result.

        Platform-plane "tenant defaults": these feature flags are the catalog new
        tenants inherit.

        WHY AN UpdateExpression AND NOT read-modify-write
        -------------------------------------------------
        The obvious shape — read the record, merge the supplied flags, put the
        whole thing back — loses concurrent edits: two admins toggling two
        DIFFERENT flags at the same time each write their own stale copy of the
        other's flag, and the later put silently reverts it. Nothing errors, so
        the flag simply appears not to have saved.

        Instead each supplied flag is SET individually, so an update only ever
        touches the attributes it was asked to change. ``if_not_exists`` seeds the
        map first (and only if absent) because a nested SET fails when the parent
        map does not exist, which is the state of a deployment that has never
        written settings.
        """
        key = {"PK": f"TENANT#{tenant_id}#SYSTEM_SETTINGS", "SK": "SETTINGS"}
        incoming_flags = changes.get("feature_flags")
        supplied = (
            {k: v for k, v in incoming_flags.items() if v is not None}
            if isinstance(incoming_flags, dict)
            else {}
        )

        # Seed the record and the map. Separate call because DynamoDB cannot
        # create a map and set its members in one expression.
        self._table.update_item(
            Key=key,
            UpdateExpression=(
                "SET entity_type = if_not_exists(entity_type, :et), "
                "tenant_id = if_not_exists(tenant_id, :tid), "
                "feature_flags = if_not_exists(feature_flags, :empty)"
            ),
            ExpressionAttributeValues={
                ":et": "SYSTEM_SETTINGS",
                ":tid": tenant_id,
                ":empty": {},
            },
        )

        if supplied:
            names = {f"#f{i}": name for i, name in enumerate(supplied)}
            values = {f":v{i}": value for i, value in enumerate(supplied.values())}
            sets = [f"feature_flags.{alias} = :v{i}" for i, alias in enumerate(names)]
            sets.append("updated_at = :now")
            values[":now"] = datetime.now(UTC).isoformat()
            if actor:
                sets.append("updated_by = :actor")
                values[":actor"] = actor
            self._table.update_item(
                Key=key,
                UpdateExpression="SET " + ", ".join(sets),
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )

        # Read back so the caller returns server state rather than its own guess.
        return self.read_system_settings(tenant_id)

    # =========================================================================
    # System Onboarding Operations (platform-level, single record)
    # =========================================================================

    def get_system_onboarding(self) -> "SystemOnboardingState":
        """Get the platform system-setup onboarding state (defaults if absent)."""
        try:
            response = self._table.get_item(
                Key={"PK": SYSTEM_ONBOARDING_PK, "SK": SYSTEM_ONBOARDING_SK}
            )
            item = response.get("Item")
            if not item:
                return SystemOnboardingState()
            return SystemOnboardingState.model_validate(item)
        except Exception as e:
            logger.error("Failed to get system onboarding", extra={"error": str(e)})
            return SystemOnboardingState()

    def update_system_onboarding(
        self, changes: dict[str, Any], *, actor: str | None = None
    ) -> "SystemOnboardingState":
        """Apply a partial update to the system-setup onboarding state and persist it."""
        current = self.get_system_onboarding()
        data = current.model_dump()
        for key in ("status", "completed_steps", "version", "enabled"):
            if changes.get(key) is not None:
                data[key] = changes[key]
        if data["status"] in ("completed", "dismissed"):
            data["completed_by"] = actor or data.get("completed_by")
            data["completed_at"] = data.get("completed_at") or datetime.now(UTC).isoformat()
        data["updated_at"] = datetime.now(UTC).isoformat()
        merged = SystemOnboardingState.model_validate(data)
        item = {
            "PK": SYSTEM_ONBOARDING_PK,
            "SK": SYSTEM_ONBOARDING_SK,
            "entity_type": "SYSTEM_ONBOARDING",
            **merged.model_dump(mode="json"),
        }
        self._table.put_item(Item=item)
        return merged

    def reset_system_onboarding(self) -> "SystemOnboardingState":
        """Reset the system-setup onboarding state to pending (admin re-trigger)."""
        self._table.delete_item(Key={"PK": SYSTEM_ONBOARDING_PK, "SK": SYSTEM_ONBOARDING_SK})
        return SystemOnboardingState()

    # =========================================================================
    # Theme Policy Operations (per-tenant, single record)
    # =========================================================================

    def get_theme_policy(self, tenant_id: str) -> "ThemePolicy":
        """Get a tenant's theme policy, or model defaults when absent.

        Never raises and never returns ``None``: the client bootstraps its
        theme runtime from this document on every page load, so a missing
        record (or a transient read failure) must still yield a usable policy.
        """
        try:
            response = self._table.get_item(Key=theme_policy_key(tenant_id))
            item = response.get("Item")
            if not item:
                return ThemePolicy()
            return ThemePolicy.model_validate(strip_dynamo_keys(item))
        except Exception as e:
            logger.error(
                "Failed to get theme policy", extra={"error": str(e), "tenant_id": tenant_id}
            )
            return ThemePolicy()

    def update_theme_policy(
        self, tenant_id: str, changes: dict[str, Any], *, actor: str | None = None
    ) -> "ThemePolicy":
        """Merge a partial update into a tenant's theme policy and persist it.

        Merge (not replace) semantics: only keys present in ``changes`` are
        applied, so the admin UI's two independent saves — org defaults without
        ``branding``, and branding on its own — cannot clobber each other.
        ``branding`` itself is replaced wholesale when supplied, matching the
        client, which always sends the complete branding object.
        """
        current = self.get_theme_policy(tenant_id)
        data = current.model_dump()
        for key in (
            "default_theme_id",
            "default_color_mode",
            "default_reduce_effects",
            "locked_primary_color",
            "hidden_built_in_themes",
            "branding",
        ):
            if key in changes:
                data[key] = changes[key]
        data["updated_at"] = datetime.now(UTC).isoformat()
        data["updated_by"] = actor or data.get("updated_by")
        merged = ThemePolicy.model_validate(data)
        item = {
            **theme_policy_key(tenant_id),
            "entity_type": "THEME_POLICY",
            "tenant_id": tenant_id,
            **merged.model_dump(mode="json"),
        }
        self._table.put_item(Item=item)
        return merged

    # =========================================================================
    # Tenant onboarding policy (per tenant)
    # =========================================================================

    def get_tenant_onboarding_policy(self, tenant_id: str) -> "TenantOnboardingPolicy":
        """A tenant's onboarding policy, or the enabled default when none is stored."""
        try:
            response = self._table.get_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": ONBOARDING_POLICY_SK}
            )
            item = response.get("Item")
            if not item:
                return TenantOnboardingPolicy()
            return TenantOnboardingPolicy.model_validate(item)
        except Exception as e:  # noqa: BLE001 — a policy read must never break the app shell
            logger.error(
                "Failed to get tenant onboarding policy",
                extra={"tenant_id": tenant_id, "error": str(e)},
            )
            return TenantOnboardingPolicy()

    def set_tenant_onboarding_policy(
        self, tenant_id: str, *, enabled: bool, actor: str | None
    ) -> "TenantOnboardingPolicy":
        """Write a tenant's onboarding policy (one flag; a full put is unambiguous)."""
        policy = TenantOnboardingPolicy(
            enabled=enabled, updated_by=actor, updated_at=datetime.now(UTC).isoformat()
        )
        self._table.put_item(
            Item={
                "PK": f"TENANT#{tenant_id}",
                "SK": ONBOARDING_POLICY_SK,
                "entity_type": "ONBOARDING_POLICY",
                "tenant_id": tenant_id,
                **policy.model_dump(mode="json"),
            }
        )
        return policy

    # =========================================================================
    # Collection Type Operations
    # =========================================================================

    def get_collection_types(self, tenant_id: str) -> "list[CollectionType]":
        """Get all collection types for a tenant.

        Tolerates both camelCase (legacy) and snake_case DynamoDB items by
        normalizing top-level keys before Pydantic validation.
        """
        try:
            from boto3.dynamodb.conditions import Key

            response = self._table.query(
                KeyConditionExpression=Key("PK").eq(f"TENANT#{tenant_id}#SYSTEM")
                & Key("SK").begins_with("COLLTYPE#"),
            )
            items = response.get("Items", [])
            result: list[CollectionType] = []
            for item in items:
                cleaned = strip_dynamo_keys(
                    item,
                    extra_keys=frozenset({"tenantId", "tenant_id", "entity_type"}),
                )
                result.append(
                    CollectionType.model_validate(_normalize_collection_type_keys(cleaned))
                )
            return result
        except Exception as e:
            logger.error("Failed to get collection types", extra={"error": str(e)})
            return []

    # =========================================================================
    # Initialization (called by CDK custom resource)
    # =========================================================================

    def initialize_defaults(self, tenant_id: str = "default") -> dict[str, Any]:
        """Initialize system collection types.

        Idempotent — skips records that already exist.

        Delegates to the shared seed registry
        (``shared_utilities.system_config_seeds.CollectionTypesSeedProvider``) so
        this runtime path, the deploy-time custom resource, and the new-tenant
        provisioning worker all write the SAME collection-type definitions. The
        former local ``SYSTEM_COLLECTION_TYPES`` copy was removed to end the drift
        with the CDK stack's inline seed.

        Note: the default *tenant* record (``TENANT#default / CONFIG``) is seeded
        by the deploy-time custom resource in
        ``infra/custom_resources/seed_tenant_resources`` (via the same registry),
        NOT here. Tenant CRUD is owned by the tenants service.
        """
        from shared_utilities.system_config_seeds import CollectionTypesSeedProvider
        from shared_utilities.system_seed_registry import SeedContext

        provider = CollectionTypesSeedProvider()
        written = provider.seed(
            SeedContext(
                tenant_id=tenant_id,
                is_default=(tenant_id == "default"),
                force=False,
                tables={"CONFIG_TABLE_NAME": self._table},
                # This legacy runtime path only ever targets the ``default``
                # tenant (see signature default), for which no posture is written,
                # so no delegation writer is needed. A non-default tenant MUST be
                # seeded through the provisioning worker, which supplies one.
                delegation_writer=None,
            )
        )
        return {"collectionTypes": written}


# ---------------------------------------------------------------------------
# Internal helpers — input normalization for Simple_Domain Pydantic hydration
# ---------------------------------------------------------------------------


def _split_camel(name: str) -> str:
    """Convert a camelCase identifier to snake_case (leaves snake_case intact)."""
    if "_" in name or name.islower():
        return name
    out: list[str] = []
    for i, ch in enumerate(name):
        if ch.isupper() and i > 0:
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


_SETTINGS_CAMEL_TO_SNAKE: dict[str, str] = {
    "featureFlags": "feature_flags",
    "defaultTenantId": "default_tenant_id",
    "mediaAssets": "media_assets",
    "semanticSearch": "semantic_search",
    "workflowCanvas": "workflow_canvas",
    "apiKeys": "api_keys",
}


def _normalize_settings_keys(item: dict[str, Any]) -> dict[str, Any]:
    """Normalize top-level + nested keys on a SystemSettings DynamoDB item."""
    out: dict[str, Any] = {}
    for key, value in item.items():
        snake_key = _SETTINGS_CAMEL_TO_SNAKE.get(key, _split_camel(key))
        if isinstance(value, dict) and snake_key in ("buckets", "feature_flags"):
            out[snake_key] = {
                _SETTINGS_CAMEL_TO_SNAKE.get(k, _split_camel(k)): v for k, v in value.items()
            }
        else:
            out[snake_key] = value
    return out


_COLLECTION_TYPE_CAMEL_TO_SNAKE: dict[str, str] = {
    "isActive": "is_active",
    "isSystem": "is_system",
    "allowedItemTypes": "allowed_item_types",
    "tenantId": "tenant_id",
    "createdAt": "created_at",
    "updatedAt": "updated_at",
}


def _normalize_collection_type_keys(item: dict[str, Any]) -> dict[str, Any]:
    """Normalize top-level keys on a CollectionType DynamoDB item."""
    return {_COLLECTION_TYPE_CAMEL_TO_SNAKE.get(k, _split_camel(k)): v for k, v in item.items()}
