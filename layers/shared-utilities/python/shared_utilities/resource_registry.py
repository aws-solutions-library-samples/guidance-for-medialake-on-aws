"""Shared resource-type registry for the ownership/sharing model.

The registry is the "adopt without engine rework" seam: a new resource
type becomes owner/share-aware by registering ONE ``ResourceTypeSpec`` here — the
transfer service, sharing service, and the authorizer's decision-time attribute
resolver all read from the registry instead of hard-coding each type.

What a spec declares:

* ``resource_type`` — the route noun (plural, e.g. ``"collections"``) the edge
  authorizer produces, so ``resource_attributes.py`` can look up the fetch shape
  by the same key it already parses.
* the DynamoDB table env var + PK/SK templates for the resource's core row, so the
  authorizer can point-read the row and resolve ``tenant_id`` + ``owner``.
* the item attributes that hold the owner id and the shared-with maps.

v2 scope registers **collections** and **personal assets**. Pipelines
already resolve a user ``owner_id`` via the authorizer's own ``_FetchSpec`` and
are intentionally NOT re-registered here (that spec predates the sharing model and stays the
source of truth for pipelines); the registry governs the *new* resource
types and any future ones.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ResourceTypeSpec:
    """How one resource type persists ownership + sharing so the engine can read it.

    Attributes:
        resource_type: route noun (plural) used as the registry + authorizer key.
        table_env_var: env var holding the resource's DynamoDB table name.
        pk_template: ``PK`` format string over ``{tenant}`` and ``{rid}``.
        sk_template: ``SK`` format string over ``{tenant}`` and ``{rid}``.
        owner_id_attribute: item attribute holding the current owner id.
        owner_type_attribute: item attribute holding the owner kind (user/team).
        shared_users_attribute: item attribute holding the shared-with-users list.
        shared_teams_attribute: item attribute holding the shared-with-teams list.
    """

    resource_type: str
    table_env_var: str
    pk_template: str
    sk_template: str
    owner_id_attribute: str = "owner_id"
    owner_type_attribute: str = "owner_type"
    shared_users_attribute: str = "shared_with_users"
    shared_teams_attribute: str = "shared_with_teams"


# --- v2 registered types ---------------------------------------
# Keyed by BOTH plural (route noun) and singular so callers/parsers agree, mirroring
# resource_attributes._FETCH_SPECS which registers both forms.
_REGISTRY: dict[str, ResourceTypeSpec] = {}


def register_resource_type(spec: ResourceTypeSpec) -> None:
    """Register (or replace) a resource type's ownership spec under both plural
    and singular keys. Idempotent — safe to call at module import."""
    _REGISTRY[spec.resource_type] = spec
    singular = spec.resource_type[:-1] if spec.resource_type.endswith("s") else spec.resource_type
    _REGISTRY.setdefault(singular, spec)


def get_resource_type_spec(resource_type: str) -> ResourceTypeSpec | None:
    """Look up a registered spec by route noun (plural or singular), or None."""
    return _REGISTRY.get((resource_type or "").lower())


def registered_resource_types() -> list[str]:
    """The plural route nouns currently registered (deduped, sorted)."""
    return sorted({spec.resource_type for spec in _REGISTRY.values()})


# Collections: tenant-rooted, user- or team-owned, additively shared.
register_resource_type(
    ResourceTypeSpec(
        resource_type="collections",
        table_env_var="COLLECTIONS_TABLE_NAME",
        pk_template="TENANT#{tenant}#COLLECTION#{rid}",
        sk_template="META#CORE",
    )
)

# Personal assets: tenant-rooted, user-owned (the "personal" in personal assets),
# additively shared. The connector-ingested asset case remains tenant-scoped
# (no owner) and is served by the authorizer's existing asset _FetchSpec.
register_resource_type(
    ResourceTypeSpec(
        resource_type="personal-assets",
        table_env_var="ASSETS_TABLE_NAME",
        pk_template="TENANT#{tenant}#ASSET#{rid}",
        sk_template="META#CORE",
    )
)
