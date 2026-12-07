"""Tests for the tenant-rooted resource ownership & sharing model.

Covers the model and registry, transfer, additive sharing, and owner authority
and composition. Pure-domain, no AWS.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError as PydanticValidationError

from shared_utilities.resource_ownership import (
    AUTHORITY_SCOPE_OWNED,
    AUTHORITY_SCOPE_TENANT,
    OriginType,
    OwnerType,
    ResourceOwnership,
)
from shared_utilities.resource_registry import (
    ResourceTypeSpec,
    get_resource_type_spec,
    register_resource_type,
    registered_resource_types,
)
from shared_utilities.resource_sharing import (
    OwnershipError,
    Principal,
    UnauthorizedOwnershipChange,
    compose_access,
    is_owner,
    owner_authority,
    share_with_team,
    share_with_user,
    transfer_ownership,
    unshare_team,
    unshare_user,
)

# --- Model ------------------------------------------------------


def test_tenant_id_mandatory_and_blank_rejected():
    with pytest.raises(PydanticValidationError):
        ResourceOwnership(origin_type=OriginType.USER)  # type: ignore[call-arg]
    with pytest.raises(ValueError):
        ResourceOwnership(tenant_id="   ", origin_type=OriginType.USER)


def test_authority_scope_derived_from_owner():
    tenant_shared = ResourceOwnership(tenant_id="t1", origin_type=OriginType.CONNECTOR)
    assert tenant_shared.authority_scope == AUTHORITY_SCOPE_TENANT
    assert tenant_shared.is_owned is False

    owned = ResourceOwnership(
        tenant_id="t1", origin_type=OriginType.USER, owner_type=OwnerType.USER, owner_id="u9"
    )
    assert owned.authority_scope == AUTHORITY_SCOPE_OWNED
    assert owned.is_owned is True


def test_origin_type_and_owner_type_enums():
    r = ResourceOwnership(tenant_id="t1", origin_type="user", owner_type="team", owner_id="team-x")
    assert r.origin_type is OriginType.USER
    assert r.owner_type is OwnerType.TEAM


# --- Registry (adopt without engine rework) --------------


def test_registry_has_v2_types_plural_and_singular():
    assert "collections" in registered_resource_types()
    assert "personal-assets" in registered_resource_types()
    assert get_resource_type_spec("collection") is get_resource_type_spec("collections")


def test_registry_new_type_adopts_without_engine_change():
    register_resource_type(
        ResourceTypeSpec(
            resource_type="widgets",
            table_env_var="WIDGETS_TABLE_NAME",
            pk_template="TENANT#{tenant}#WIDGET#{rid}",
            sk_template="META#CORE",
        )
    )
    spec = get_resource_type_spec("widgets")
    assert spec is not None and spec.pk_template == "TENANT#{tenant}#WIDGET#{rid}"
    assert get_resource_type_spec("widget") is spec  # singular auto-registered


# --- Owner authority (explicit, not implicit) -------------------


def _owned_by_user(owner="u1", tenant="t1"):
    return ResourceOwnership(
        tenant_id=tenant, origin_type=OriginType.USER, owner_type=OwnerType.USER, owner_id=owner
    )


def test_owner_has_authority_non_owner_does_not():
    r = _owned_by_user("u1")
    owner = Principal(tenant_id="t1", user_id="u1")
    other = Principal(tenant_id="t1", user_id="u2")
    assert owner_authority(r, owner) is True
    assert owner_authority(r, other) is False


def test_admin_has_authority():
    r = _owned_by_user("u1")
    admin = Principal(tenant_id="t1", user_id="admin", is_admin=True)
    assert owner_authority(r, admin) is True


def test_cross_tenant_never_has_authority():
    r = _owned_by_user("u1", tenant="t1")
    foreign_owner = Principal(tenant_id="t2", user_id="u1")
    assert owner_authority(r, foreign_owner) is False
    assert compose_access(r, foreign_owner) is False


def test_team_owner_authority_via_membership():
    r = ResourceOwnership(
        tenant_id="t1", origin_type=OriginType.USER, owner_type=OwnerType.TEAM, owner_id="team-x"
    )
    member = Principal(tenant_id="t1", user_id="u5", team_ids=("team-x", "team-y"))
    non_member = Principal(tenant_id="t1", user_id="u6", team_ids=("team-z",))
    assert is_owner(r, member) is True
    assert owner_authority(r, member) is True
    assert owner_authority(r, non_member) is False


# --- Ownership transfer -----------------------------------------


def test_transfer_moves_owner_preserves_provenance_and_tenant():
    r = _owned_by_user("u1")
    owner = Principal(tenant_id="t1", user_id="u1")
    out = transfer_ownership(r, owner, OwnerType.USER, "u2")
    assert out.owner_id == "u2"
    assert out.tenant_id == "t1"  # immutable
    assert out.origin_type is OriginType.USER  # provenance intact
    # input not mutated
    assert r.owner_id == "u1"


def test_transfer_to_team_authority_follows_current_owner():
    r = _owned_by_user("u1")
    owner = Principal(tenant_id="t1", user_id="u1")
    out = transfer_ownership(r, owner, OwnerType.TEAM, "team-x")
    # old owner no longer has authority; a member of the new team does
    assert owner_authority(out, owner) is False
    member = Principal(tenant_id="t1", user_id="u9", team_ids=("team-x",))
    assert owner_authority(out, member) is True


def test_transfer_by_non_owner_denied():
    r = _owned_by_user("u1")
    intruder = Principal(tenant_id="t1", user_id="u2")
    with pytest.raises(UnauthorizedOwnershipChange):
        transfer_ownership(r, intruder, OwnerType.USER, "u2")


def test_transfer_requires_new_owner_id():
    r = _owned_by_user("u1")
    owner = Principal(tenant_id="t1", user_id="u1")
    with pytest.raises(OwnershipError):
        transfer_ownership(r, owner, OwnerType.USER, "  ")


# --- Additive sharing -------------------------------------------


def test_share_is_additive_and_does_not_touch_ownership():
    r = _owned_by_user("u1")
    owner = Principal(tenant_id="t1", user_id="u1")
    shared = share_with_user(r, owner, "u2")
    assert shared.shared_with_users == ["u2"]
    assert shared.owner_id == "u1"  # ownership unchanged
    # shared user gains access, but NOT owner authority
    u2 = Principal(tenant_id="t1", user_id="u2")
    assert compose_access(shared, u2) is True
    assert owner_authority(shared, u2) is False


def test_share_with_team_grants_members():
    r = _owned_by_user("u1")
    owner = Principal(tenant_id="t1", user_id="u1")
    shared = share_with_team(r, owner, "team-x")
    member = Principal(tenant_id="t1", user_id="u7", team_ids=("team-x",))
    non_member = Principal(tenant_id="t1", user_id="u8", team_ids=("team-z",))
    assert compose_access(shared, member) is True
    assert compose_access(shared, non_member) is False


def test_share_idempotent_and_unshare():
    r = _owned_by_user("u1")
    owner = Principal(tenant_id="t1", user_id="u1")
    once = share_with_user(r, owner, "u2")
    twice = share_with_user(once, owner, "u2")
    assert twice.shared_with_users == ["u2"]
    back = unshare_user(twice, owner, "u2")
    assert back.shared_with_users == []


def test_share_by_non_owner_denied():
    r = _owned_by_user("u1")
    other = Principal(tenant_id="t1", user_id="u2")
    with pytest.raises(UnauthorizedOwnershipChange):
        share_with_user(r, other, "u3")
    with pytest.raises(UnauthorizedOwnershipChange):
        share_with_team(r, other, "team-x")


def test_unshare_team_idempotent():
    r = ResourceOwnership(
        tenant_id="t1",
        origin_type=OriginType.USER,
        owner_type=OwnerType.USER,
        owner_id="u1",
        shared_with_teams=["team-x"],
    )
    owner = Principal(tenant_id="t1", user_id="u1")
    out = unshare_team(r, owner, "team-x")
    assert out.shared_with_teams == []
    # unshare again → still empty (idempotent)
    assert unshare_team(out, owner, "team-x").shared_with_teams == []


# --- Composition (owner + shared, tenant-bounded) ---------------


def test_compose_access_private_unshared_denies_other_member():
    """A private, unshared, not-owned-by-caller resource denies a bare same-tenant
    member at the resource-grant lens (the broad member grant is the Cedar tier)."""
    r = _owned_by_user("u1")
    other = Principal(tenant_id="t1", user_id="u2")
    assert compose_access(r, other) is False
