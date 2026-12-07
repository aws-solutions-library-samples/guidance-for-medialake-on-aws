"""Tenant-rooted resource ownership & attribute-based sharing model.

This is the *shared foundation* every resource type adopts so that
ownership, transfer, and additive sharing are modelled **once** and future types
onboard through a registry without engine rework.

Design contract:

* **Tenant-rooted.** ``tenant_id`` is mandatory and IMMUTABLE on every
  resource. It is the isolation root the decision point keys off
  (``TenantIsolationPolicyV2``) and is embedded in the storage partition key, so
  a cross-tenant id is simply not in the caller's partition (fail-closed by
  construction).

* **Ownership ≠ authorization scope.** Provenance (who created it,
  ``origin_type``) and *current ownership* (``owner_type``/``owner_id``, both
  nullable) are stored on the resource, but they do NOT themselves decide who may
  act — the decision point does. ``authority_scope`` ("tenant" | "owned") is a
  DERIVED classifier (owner present → "owned"; absent → tenant-shared), matching
  the authorizer's ``ResourceAttributeOutcome.authority_scope``.

* **Transfer preserves provenance.** Ownership transfer updates only the
  owner fields; ``tenant_id`` and ``origin_type`` never change.

* **Additive sharing.** Sharing grants access via visibility maps
  (``shared_with_teams`` / ``shared_with_users``) — never by rewriting ownership.
  The decision point composes owner + shared grants + capabilities within the
  tenant boundary.

* **Owner authority is explicit, not implicit super-access.** The owner's
  rights are expressed as an explicit ``OwnerFullAccessPolicyV2`` permit keyed on
  ``resource.owner == principal`` — an owner is powerful because a policy says so,
  not because ownership magically bypasses the engine. After transfer, authority
  follows the *current* ``owner_id``.

Pure Python, no AWS imports — safe to import from any domain and from tests.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, field_validator

from shared_utilities.models import InternalModel


class OriginType(StrEnum):
    """How a resource came into existence (provenance).

    Provenance is immutable: it records the resource's genesis and never changes,
    even across ownership transfers. Distinct from ``authority_scope`` (which is a
    derived access classifier).
    """

    USER = "user"  # created by an end user (personal assets, user collections)
    CONNECTOR = "connector"  # ingested by a connector (tenant-shared by default)
    SYSTEM = "system"  # created by the platform/system
    PIPELINE = "pipeline"  # produced by a workflow/pipeline run


class OwnerType(StrEnum):
    """The kind of principal that currently owns a resource.

    Nullable at the resource level: a resource with no owner is tenant-shared
    (``authority_scope == "tenant"``). A ``TEAM`` owner is what unblocks the
    Team-owned-resource authorization is deferred.
    """

    USER = "user"
    TEAM = "team"


# Derived authority-scope literals — kept as module constants so producers and the
# authorizer agree on the exact strings (mirrors resource_attributes.authority_scope).
AUTHORITY_SCOPE_TENANT = "tenant"
AUTHORITY_SCOPE_OWNED = "owned"


class ResourceOwnership(InternalModel):
    """The tenant-rooting + ownership + sharing envelope shared by every resource.

    Adopting resource types (collections, personal assets) EMBED these
    fields (composition, not inheritance, so a domain model stays a single flat
    row). ``tenant_id`` and ``origin_type`` are set at creation and never mutated;
    ``owner_*`` and the ``shared_with_*`` maps evolve via the transfer/share
    services.

    Storage shape is pure snake_case (``InternalModel``); the API boundary emits
    camelCase.
    """

    # --- Tenant rooting: mandatory + immutable ---------------------
    tenant_id: str = Field(..., min_length=1, description="Owning tenant; immutable root")

    # --- Provenance: immutable ------------------------------------
    origin_type: OriginType = Field(..., description="How the resource was created (provenance)")

    # --- Current ownership: nullable, mutable via transfer only --
    owner_type: OwnerType | None = Field(
        default=None, description="Kind of current owner (user/team), or None if tenant-shared"
    )
    owner_id: str | None = Field(
        default=None, description="Current owner principal id, or None if tenant-shared"
    )

    # --- Additive sharing: visibility maps, never rewrite ownership -
    shared_with_users: list[str] = Field(
        default_factory=list, description="User ids granted additive access"
    )
    shared_with_teams: list[str] = Field(
        default_factory=list, description="Team ids granted additive access"
    )

    @field_validator("tenant_id")
    @classmethod
    def _tenant_not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("tenant_id cannot be empty")
        return v.strip()

    @field_validator("owner_id")
    @classmethod
    def _owner_id_shape(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            raise ValueError("owner_id cannot be blank when set")
        return v.strip() if v else v

    # -- derived --------------------------------------------------------------

    @property
    def authority_scope(self) -> str:
        """Derived access classifier: "owned" iff an owner is set.

        Never stored — always computed from the current owner so it cannot drift
        from ``owner_id``. Matches the authorizer's
        ``ResourceAttributeOutcome.authority_scope`` string values exactly.
        """
        return AUTHORITY_SCOPE_OWNED if self.owner_id else AUTHORITY_SCOPE_TENANT

    @property
    def is_owned(self) -> bool:
        return self.owner_id is not None

    def owned_by(self, owner_type: OwnerType, owner_id: str) -> bool:
        """True iff this resource is currently owned by the given principal."""
        return self.owner_type == owner_type and self.owner_id == owner_id

    def is_shared_with_user(self, user_id: str) -> bool:
        return user_id in self.shared_with_users

    def is_shared_with_any_team(self, team_ids: list[str]) -> bool:
        team_set = set(team_ids)
        return any(t in team_set for t in self.shared_with_teams)
