"""Collections domain validation — pure Python, no AWS imports.

Two responsibilities:

1. **Shape validation** of inbound values (names, limits, hierarchy, rules).
2. **Capability checks** — the in-service half of the ownership/sharing model.
   Cedar/AVP is the outer gate (route-level); these functions enforce the
   *record-level* matrix documented in the integration plan, notably that
   **delete is never granted by a share** (only the user owner, the owning
   team's Owner/Admin, or a tenant admin may delete).
"""

from datetime import UTC, datetime
from typing import Any

from domain.errors import (
    BatchSizeExceededError,
    CollectionValidationError,
    HierarchyCycleError,
    MaxDepthExceededError,
)
from domain.models import (
    MAX_BATCH_ASSETS,
    MAX_DESCRIPTION_LENGTH,
    MAX_EXCLUSIONS_PER_COLLECTION,
    MAX_NAME_LENGTH,
    MAX_NESTING_DEPTH,
    MAX_RULES_PER_COLLECTION,
    MAX_SHARES_PER_COLLECTION,
    Collection,
    LogicalOperator,
    PrincipalType,
    RuleOperator,
    SharePermission,
    permission_at_least,
)

from shared_utilities.exceptions import ForbiddenError

# --- Error codes ---

ERR_VALIDATION = "VALIDATION_ERROR"
ERR_NAME_CONFLICT = "NAME_CONFLICT"
ERR_HIERARCHY_CYCLE = "HIERARCHY_CYCLE"
ERR_MAX_DEPTH = "MAX_DEPTH_EXCEEDED"
ERR_BATCH_SIZE = "BATCH_SIZE_EXCEEDED"
ERR_NOT_TEAM_MEMBER = "NOT_TEAM_MEMBER"

#: Team roles that may delete a team-owned collection.
_TEAM_DELETE_ROLES = frozenset({"owner", "admin"})
#: Team roles granting full control short of ownership transfer.
_TEAM_ADMIN_ROLES = frozenset({"owner", "admin"})
#: Team roles granting read+write of contents/metadata.
_TEAM_WRITE_ROLES = frozenset({"owner", "admin", "member"})


def validate_name(name: str) -> str:
    """Validate and normalise a collection (or type) name."""
    if name is None or not str(name).strip():
        raise CollectionValidationError("Collection name required", field="name")
    cleaned = str(name).strip()
    if len(cleaned) > MAX_NAME_LENGTH:
        raise CollectionValidationError(f"Name exceeds {MAX_NAME_LENGTH} characters", field="name")
    return cleaned


def validate_description(description: str | None) -> str:
    """Validate an optional description."""
    if description is None:
        return ""
    if len(description) > MAX_DESCRIPTION_LENGTH:
        raise CollectionValidationError("Description too long", field="description")
    return description


def validate_ownership(owner_id: str | None, owner_team_id: str | None) -> None:
    """Ownership is a user **XOR** a team — never both, never neither."""
    if owner_id and owner_team_id:
        raise CollectionValidationError("A collection is owned by a user or a team, not both")
    if not owner_id and not owner_team_id:
        raise CollectionValidationError("An owner is required")


def validate_permission(permission: str) -> str:
    """Validate a share permission level."""
    valid = {p.value for p in SharePermission}
    if permission not in valid:
        raise CollectionValidationError(
            f"permission must be one of {sorted(valid)}", field="permission"
        )
    return permission


def validate_principal_type(principal_type: str) -> str:
    """Validate a shared-principal type."""
    valid = {p.value for p in PrincipalType}
    if principal_type not in valid:
        raise CollectionValidationError(
            f"principalType must be one of {sorted(valid)}", field="principalType"
        )
    return principal_type


def validate_batch_size(items: list[Any]) -> None:
    """Enforce the batch add/remove cap."""
    if len(items) > MAX_BATCH_ASSETS:
        raise BatchSizeExceededError(f"Batch exceeds {MAX_BATCH_ASSETS} items")
    if not items:
        raise CollectionValidationError("Batch must contain at least one item")


def validate_share_capacity(collection: Collection, adding: int = 1) -> None:
    """Enforce the per-collection share cap across both principal maps."""
    current = len(collection.shared_with_users) + len(collection.shared_with_teams)
    if current + adding > MAX_SHARES_PER_COLLECTION:
        raise CollectionValidationError(f"Collection exceeds {MAX_SHARES_PER_COLLECTION} shares")


def validate_rule_capacity(existing_rules: int, adding: int = 1) -> None:
    """Enforce the per-collection rule cap."""
    if existing_rules + adding > MAX_RULES_PER_COLLECTION:
        raise CollectionValidationError(f"Collection exceeds {MAX_RULES_PER_COLLECTION} rules")


def validate_exclusion_capacity(existing: int, adding: int = 1) -> None:
    """Enforce the per-collection exclusion-tombstone cap."""
    if existing + adding > MAX_EXCLUSIONS_PER_COLLECTION:
        raise CollectionValidationError(
            f"Collection exceeds {MAX_EXCLUSIONS_PER_COLLECTION} rule exclusions"
        )


def validate_depth(parent_ancestor_ids: list[str]) -> None:
    """A new child under ``parent`` must not exceed the nesting limit."""
    # child depth == len(parent.ancestor_ids) + 1
    if len(parent_ancestor_ids) + 1 >= MAX_NESTING_DEPTH:
        raise MaxDepthExceededError(f"Exceeds {MAX_NESTING_DEPTH} level nesting limit")


def validate_no_cycle(
    collection_id: str, new_parent_ancestor_ids: list[str], new_parent_id: str
) -> None:
    """Re-parenting must not make a collection its own ancestor."""
    if new_parent_id == collection_id or collection_id in new_parent_ancestor_ids:
        raise HierarchyCycleError("Move would create a circular hierarchy")


def validate_rule_conditions(conditions: list[dict[str, Any]], logical_operator: str) -> None:
    """Validate a rule's conditions and combining operator."""
    if logical_operator not in {o.value for o in LogicalOperator}:
        raise CollectionValidationError(
            "logicalOperator must be AND or OR", field="logicalOperator"
        )
    if not conditions:
        raise CollectionValidationError("A rule requires at least one condition")
    valid_ops = {o.value for o in RuleOperator}
    for cond in conditions:
        field_name = cond.get("field")
        operator = cond.get("operator")
        if not field_name:
            raise CollectionValidationError("Condition requires a field")
        if operator not in valid_ops:
            raise CollectionValidationError(
                f"Condition operator must be one of {sorted(valid_ops)}"
            )
        # EXISTS is the only operator that legitimately carries no value.
        if operator != RuleOperator.EXISTS.value and cond.get("value") is None:
            raise CollectionValidationError(f"Condition on '{field_name}' requires a value")


# ---------------------------------------------------------------------------
# Capability checks (record-level authorization)
# ---------------------------------------------------------------------------


def _grant_is_active(grant: Any, *, now: datetime | None = None) -> bool:
    """Whether a share grant is still in force.

    A grant with a past ``expires_at`` must confer nothing. The timestamp is
    **parsed** rather than string-compared: a lexicographic comparison treats
    garbage like ``"not-a-date"`` as later than any real timestamp (``'n' > '2'``),
    which would fail *open* and grant indefinite access. An unparseable or
    non-string value is therefore treated as expired.
    """
    expires_at = getattr(grant, "expires_at", None)
    if not expires_at:
        return True
    reference = now or datetime.now(UTC)
    try:
        parsed = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed > reference


def _effective_share_permission(
    collection: Collection, user_id: str, user_team_ids: frozenset[str]
) -> str | None:
    """Highest permission the principal holds via a non-expired share."""
    best: str | None = None
    grant = collection.shared_with_users.get(user_id)
    if grant is not None and _grant_is_active(grant):
        best = grant.permission
    for team_id in user_team_ids:
        team_grant = collection.shared_with_teams.get(team_id)
        if team_grant is None or not _grant_is_active(team_grant):
            continue
        if best is None or permission_at_least(team_grant.permission, best):
            best = team_grant.permission
    return best


def _team_role(collection: Collection, team_roles: dict[str, str]) -> str | None:
    """The caller's role in the collection's **owning** team, if any."""
    if not collection.owner_team_id:
        return None
    role = team_roles.get(collection.owner_team_id)
    return role.lower() if role else None


def can_read(
    collection: Collection,
    user_id: str,
    *,
    is_tenant_admin: bool = False,
    team_roles: dict[str, str] | None = None,
) -> bool:
    """True when the caller may view the collection."""
    team_roles = team_roles or {}
    if is_tenant_admin or (collection.owner_id and collection.owner_id == user_id):
        return True
    if _team_role(collection, team_roles) is not None:
        # Any role in the owning team (incl. viewer) can read.
        return True
    return _effective_share_permission(collection, user_id, frozenset(team_roles)) is not None


def can_write_contents(
    collection: Collection,
    user_id: str,
    *,
    is_tenant_admin: bool = False,
    team_roles: dict[str, str] | None = None,
) -> bool:
    """True when the caller may add/remove **assets**."""
    team_roles = team_roles or {}
    if is_tenant_admin or (collection.owner_id and collection.owner_id == user_id):
        return True
    if (_team_role(collection, team_roles) or "") in _TEAM_WRITE_ROLES:
        return True
    held = _effective_share_permission(collection, user_id, frozenset(team_roles))
    return bool(held and permission_at_least(held, SharePermission.CONTRIBUTOR.value))


def can_edit(
    collection: Collection,
    user_id: str,
    *,
    is_tenant_admin: bool = False,
    team_roles: dict[str, str] | None = None,
) -> bool:
    """True when the caller may edit metadata / manage rules."""
    team_roles = team_roles or {}
    if is_tenant_admin or (collection.owner_id and collection.owner_id == user_id):
        return True
    if (_team_role(collection, team_roles) or "") in _TEAM_WRITE_ROLES:
        return True
    held = _effective_share_permission(collection, user_id, frozenset(team_roles))
    return bool(held and permission_at_least(held, SharePermission.EDITOR.value))


def can_share(
    collection: Collection,
    user_id: str,
    *,
    is_tenant_admin: bool = False,
    team_roles: dict[str, str] | None = None,
) -> bool:
    """True when the caller may manage members (people access)."""
    team_roles = team_roles or {}
    if is_tenant_admin or (collection.owner_id and collection.owner_id == user_id):
        return True
    if (_team_role(collection, team_roles) or "") in _TEAM_ADMIN_ROLES:
        return True
    held = _effective_share_permission(collection, user_id, frozenset(team_roles))
    return bool(held and permission_at_least(held, SharePermission.ADMIN.value))


def can_delete(
    collection: Collection,
    user_id: str,
    *,
    is_tenant_admin: bool = False,
    team_roles: dict[str, str] | None = None,
) -> bool:
    """True when the caller may delete the collection.

    **Deliberately narrow:** only the user owner, the owning team's
    Owner/Admin, or a tenant admin. A *shared* admin can do everything except
    delete and ownership transfer.
    """
    team_roles = team_roles or {}
    if is_tenant_admin:
        return True
    if collection.owner_id and collection.owner_id == user_id:
        return True
    return (_team_role(collection, team_roles) or "") in _TEAM_DELETE_ROLES


def can_transfer_ownership(
    collection: Collection,
    user_id: str,
    *,
    is_tenant_admin: bool = False,
    team_roles: dict[str, str] | None = None,
) -> bool:
    """Ownership transfer follows the same narrow rule as delete."""
    return can_delete(collection, user_id, is_tenant_admin=is_tenant_admin, team_roles=team_roles)


def require(capable: bool, message: str) -> None:
    """Raise :class:`ForbiddenError` unless ``capable``."""
    if not capable:
        raise ForbiddenError(message)
