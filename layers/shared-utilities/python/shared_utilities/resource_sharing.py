"""Ownership transfer, additive sharing, and owner-authority rules.

Pure domain operations over :class:`ResourceOwnership` — no AWS, no persistence.
An adopting domain (collections, personal assets) loads its resource row into a
``ResourceOwnership`` (embedded), calls these helpers to compute the new ownership
state + authority decision, then persists. Keeping the RULES here (not in each
domain) is what makes "adopt without engine rework" real.

Covers:
* :func:`transfer_ownership`: move owner fields; ``tenant_id`` +
  ``origin_type`` (provenance) are invariant; unauthorized transfer raises.
* :func:`share_with_user` / :func:`share_with_team` (+ unshare):
  additive visibility-map mutations; never touch ownership.
* :func:`owner_authority` / :func:`compose_access`: the documented,
  explicit owner-authority rules and the owner+shared+capability composition the
  decision point applies within the tenant boundary.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared_utilities.resource_ownership import OwnerType, ResourceOwnership


class OwnershipError(Exception):
    """Base for ownership/sharing rule violations (maps to 4xx at the boundary)."""


class UnauthorizedOwnershipChange(OwnershipError):  # noqa: N818 - public compatibility
    """Raised when a principal without authority attempts a transfer/share."""


class CrossTenantShareError(OwnershipError):
    """Raised when a share target would cross the tenant boundary."""


# ---------------------------------------------------------------------------
# Owner authority (explicit, not implicit super-access)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Principal:
    """The acting principal for an ownership/sharing/authority decision.

    ``team_ids`` are the caller's team memberships (the ``custom:teams`` claim),
    used for team-ownership and team-share evaluation.
    """

    tenant_id: str
    user_id: str
    team_ids: tuple[str, ...] = ()
    is_admin: bool = False  # tenant/platform admin with authority over the resource


def is_owner(resource: ResourceOwnership, principal: Principal) -> bool:
    """True iff the principal is the resource's CURRENT owner (user or one of the
    principal's teams). Authority follows the current owner after transfer."""
    if resource.owner_type == OwnerType.USER:
        return resource.owner_id == principal.user_id
    if resource.owner_type == OwnerType.TEAM:
        return resource.owner_id in principal.team_ids
    return False


def owner_authority(resource: ResourceOwnership, principal: Principal) -> bool:
    """Whether the principal holds OWNER authority over the resource.

    Owner authority is **explicit**: it is granted to the current owner (and to an
    authorized admin), NOT implied by any capability grant. A separately-granted
    (shared) user does NOT gain owner authority — sharing is additive access, not
    ownership. Same-tenant is a precondition (tenant isolation).
    """
    if resource.tenant_id != principal.tenant_id:
        return False
    return principal.is_admin or is_owner(resource, principal)


def compose_access(resource: ResourceOwnership, principal: Principal) -> bool:
    """Compose owner + shared grants within the tenant boundary.

    Returns True when the principal may access the resource by virtue of
    ownership OR an additive share. This is the *resource-grant* lens only; the
    coarse capability RBAC is enforced separately at the edge (see the authorizer
    composition note) and tenant isolation is a hard precondition here.

    Note: a bare same-tenant member is NOT granted by this function — that broad
    interim grant lives in ``TenantMemberGeneralAccessPolicy`` at the Cedar tier.
    This function models the *narrow* owner/shared branch sharing introduces so
    domains can reason about it directly and tests can assert member-deny for a
    genuinely private, unshared, unowned-by-caller resource.
    """
    if resource.tenant_id != principal.tenant_id:
        return False  # cross-tenant → never
    if owner_authority(resource, principal):
        return True
    if resource.is_shared_with_user(principal.user_id):
        return True
    return resource.is_shared_with_any_team(list(principal.team_ids))


# ---------------------------------------------------------------------------
# Ownership transfer (provenance-preserving)
# ---------------------------------------------------------------------------


def transfer_ownership(
    resource: ResourceOwnership,
    principal: Principal,
    new_owner_type: OwnerType,
    new_owner_id: str,
) -> ResourceOwnership:
    """Return a copy of ``resource`` with ownership moved to the new principal.

    Rules:
    * Only the current owner OR an authorized admin may transfer
      (:class:`UnauthorizedOwnershipChange` otherwise).
    * ``tenant_id`` and ``origin_type`` (provenance) are INVARIANT — a transfer
      cannot re-root or re-attribute a resource.
    * Owner fields update; sharing maps are preserved (transfer ≠ un-share).
    * A team owner must be a team; a user owner must be a user (enum-typed).

    Returns a NEW ``ResourceOwnership`` (does not mutate the input) so callers can
    diff/audit the change before persisting.
    """
    if not owner_authority(resource, principal):
        raise UnauthorizedOwnershipChange(
            "Only the current owner or an authorized admin may transfer ownership"
        )
    if not new_owner_id or not new_owner_id.strip():
        raise OwnershipError("new_owner_id is required")

    return resource.model_copy(
        update={
            "owner_type": new_owner_type,
            "owner_id": new_owner_id.strip(),
            # tenant_id + origin_type intentionally NOT in the update set (invariant).
        }
    )


# ---------------------------------------------------------------------------
# Additive sharing (visibility maps; never rewrite ownership)
# ---------------------------------------------------------------------------


def _require_share_authority(resource: ResourceOwnership, principal: Principal) -> None:
    if not owner_authority(resource, principal):
        raise UnauthorizedOwnershipChange(
            "Only the owner or an authorized admin may change sharing"
        )


def share_with_user(
    resource: ResourceOwnership, principal: Principal, target_user_id: str
) -> ResourceOwnership:
    """Additively share with a user. Ownership is untouched. Idempotent."""
    _require_share_authority(resource, principal)
    if not target_user_id or not target_user_id.strip():
        raise OwnershipError("target_user_id is required")
    target = target_user_id.strip()
    if target in resource.shared_with_users:
        return resource
    return resource.model_copy(update={"shared_with_users": [*resource.shared_with_users, target]})


def share_with_team(
    resource: ResourceOwnership, principal: Principal, target_team_id: str
) -> ResourceOwnership:
    """Additively share with a team. Ownership is untouched. Idempotent."""
    _require_share_authority(resource, principal)
    if not target_team_id or not target_team_id.strip():
        raise OwnershipError("target_team_id is required")
    target = target_team_id.strip()
    if target in resource.shared_with_teams:
        return resource
    return resource.model_copy(update={"shared_with_teams": [*resource.shared_with_teams, target]})


def unshare_user(
    resource: ResourceOwnership, principal: Principal, target_user_id: str
) -> ResourceOwnership:
    """Revoke a user share. Ownership untouched. Idempotent."""
    _require_share_authority(resource, principal)
    return resource.model_copy(
        update={"shared_with_users": [u for u in resource.shared_with_users if u != target_user_id]}
    )


def unshare_team(
    resource: ResourceOwnership, principal: Principal, target_team_id: str
) -> ResourceOwnership:
    """Revoke a team share. Ownership untouched. Idempotent."""
    _require_share_authority(resource, principal)
    return resource.model_copy(
        update={"shared_with_teams": [t for t in resource.shared_with_teams if t != target_team_id]}
    )
