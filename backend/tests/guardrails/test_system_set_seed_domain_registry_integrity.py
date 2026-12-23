"""Anti-drift guardrail: the
system/platform set definitions, the domain's well-known ID constant, and the
shared capability registry cannot silently diverge.

The system/platform sets are the well-known baseline that bootstrap and
provisioning must be able to trust. The definitions were promoted
into ONE shared source of truth imported by BOTH the deploy-time custom resource
AND the runtime provisioning worker:

  * shared → ``shared_utilities.system_permission_sets``
             (``SYSTEM_PERMISSION_SETS`` = the default-tenant view;
             ``build_system_permission_sets(is_default=...)`` = the parameterized
             builder that applies the AC #4 carve-out)
  * domain → ``backend/src/permissions/domain/models.py``
             (``SystemPermissionSetIds`` — what the modify guard + serializer key on)

This guardrail loads the SHARED source (not the infra file by path — it no longer
holds the definitions, only re-exports them), so a divergence between the
deploy-seed and the runtime-provision is impossible: both import this one module.
It asserts:

  (a) the shared set of IDs is EXACTLY ``SystemPermissionSetIds.all_ids()``;
  (b) EVERY capability string in EVERY set validates against the shared registry
      via ``validate_permission_string`` (so a set can never carry an
      un-authorable / unregistered capability);
  (c) ``platform-operators`` carries a ``platform`` / ``platform.*`` scope (both
      guards provably fire on it) and exists only in ``default``, AND
      ``tenant-administrators`` carries NO ``platform.*`` scope in ANY tenant, so
      being admin of ``default`` is not platform authority.

"""

from __future__ import annotations

import pytest

from shared_utilities.permissions import parse_permission
from shared_utilities.system_permission_sets import (
    SYSTEM_PERMISSION_SETS,
    build_system_permission_sets,
)
from tests.guardrails._permissions_domain import load_models, load_validation

SystemPermissionSetIds = load_models().SystemPermissionSetIds
validate_permission_string = load_validation().validate_permission_string

_ADMIN_ID = "tenant-administrators"
_PLATFORM_ID = "platform-operators"


def _seed() -> dict:
    """The shared source of truth's default-tenant view (byte-identical to what
    the deploy-time custom resource seeds for ``default``)."""
    return SYSTEM_PERMISSION_SETS


# Materialise once so parametrize ids are the capability strings.
_SEED_SETS = _seed()
_SEED_CAPABILITIES: list[tuple[str, str]] = sorted(
    (ps_id, cap) for ps_id, definition in _SEED_SETS.items() for cap in definition["permissions"]
)


def _is_platform_scope(capability: str) -> bool:
    """True iff the capability's resource is ``platform`` or ``platform.*``."""
    try:
        resource, _action = parse_permission(capability)
    except ValueError:
        return False
    return resource == "platform" or resource.startswith("platform.")


# ---------------------------------------------------------------------------
# (a) seed IDs == domain IDs
# ---------------------------------------------------------------------------


def test_seed_ids_exactly_match_domain_ids() -> None:
    """The two hardcoded ID lists must be identical — no silent divergence."""
    seed_ids = set(_SEED_SETS.keys())
    domain_ids = SystemPermissionSetIds.all_ids()
    assert seed_ids == domain_ids, (
        "System-set ID drift between the deploy-time seed and the domain constant.\n"
        f"  seed   (SYSTEM_PERMISSION_SETS keys): {sorted(seed_ids)}\n"
        f"  domain (SystemPermissionSetIds):      {sorted(domain_ids)}\n"
        f"  only in seed:   {sorted(seed_ids - domain_ids)}\n"
        f"  only in domain: {sorted(domain_ids - seed_ids)}\n"
        "Update BOTH so bootstrap/provisioning and the modify/assignment guards agree."
    )


# ---------------------------------------------------------------------------
# (b) every seeded capability validates against the shared registry
# ---------------------------------------------------------------------------


def test_seed_capability_set_is_non_empty() -> None:
    """Sanity: the loader actually found capabilities (guards a vacuous pass)."""
    assert _SEED_CAPABILITIES, "no seeded capabilities discovered — loader broken?"


@pytest.mark.parametrize(
    "ps_id,capability",
    _SEED_CAPABILITIES,
    ids=[f"{ps_id}:{cap}" for ps_id, cap in _SEED_CAPABILITIES],
)
def test_every_seeded_capability_validates(ps_id: str, capability: str) -> None:
    """Every seeded capability is registry-valid (registered resource+action).

    A seeded set can never carry an un-authorable / unregistered capability, so
    a provisioning-time re-seed stays honest.
    """
    validate_permission_string(capability)


# ---------------------------------------------------------------------------
# (c) platform-operators carries a platform scope (both guards fire on it)
# ---------------------------------------------------------------------------


def test_platform_operators_carries_a_platform_scope() -> None:
    """``platform-operators`` must grant ≥1 ``platform`` / ``platform.*`` scope.

    This is what makes BOTH the assignment guard and the
    modify guard provably fire on it (control-reachability against the real
    seed). If a future edit stripped the platform scope, the guards would no
    longer treat it as platform-granting.
    """
    admin = _SEED_SETS[_PLATFORM_ID]
    platform_keys = [
        cap for cap, granted in admin["permissions"].items() if granted and _is_platform_scope(cap)
    ]
    assert platform_keys, (
        f"{_PLATFORM_ID!r} carries no platform/platform.* scope — the platform "
        "assignment guard (3.2) and modify guard (3.3) would not fire on it."
    )


# ---------------------------------------------------------------------------
# (d) The admin set never carries the platform plane; only default has operators
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("is_default", [True, False])
def test_admin_set_is_tenant_wide_only(is_default: bool) -> None:
    """``tenant-administrators`` carries ``*:*`` ONLY, in every tenant.

    The admin role maps to it, so a platform scope here would make every admin
    of ``default`` (or of any tenant) a platform operator: the
    privilege-escalation breach.
    """
    admin = build_system_permission_sets(is_default=is_default)[_ADMIN_ID]["permissions"]
    assert admin == {"*:*": True}
    assert not [cap for cap, granted in admin.items() if granted and _is_platform_scope(cap)]


def test_platform_operators_exists_only_in_default() -> None:
    # The platform plane plus Console's entry permission: ``platform.*:*`` matches no
    # ``spaces.<id>:open``, so the Platform operator set names Console's.
    assert build_system_permission_sets(is_default=True)[_PLATFORM_ID]["permissions"] == {
        "platform.*:*": True,
        "spaces.console:open": True,
    }
    assert _PLATFORM_ID not in build_system_permission_sets(is_default=False)


def test_no_role_maps_to_platform_operators() -> None:
    """The platform plane is a direct grant only (and there are no system teams)."""
    import shared_utilities.system_permission_sets as sps

    assert _PLATFORM_ID not in sps.ROLE_PERMISSION_SETS.values()
    assert not hasattr(sps, "DEFAULT_TEAM_ASSIGNMENTS")


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# (e) pipeline grant ↔ coarse capability consistency
# ---------------------------------------------------------------------------


def _has_wildcard(perms: dict) -> bool:
    return any(perms.get(w) for w in ("*:*", "platform.*:*"))


# Fine-grained pipeline grant action → the coarse capabilities the edge
# authorizer requires to REACH the routes that action operates on. If a set
# grants the fine action but lacks the coarse cap, the edge 403s before the
# in-handler grant is evaluated (route_permissions.py is the source of truth).
_PIPELINE_ACTION_COARSE_CAPS: dict[str, tuple[str, ...]] = {
    "view": ("pipelines:read", "pipelines:list"),
    "edit": ("pipelines:update",),
    "test": ("pipelines:execute",),
    "trigger": ("pipelines:execute",),
    "deploy": ("pipelines:execute",),
    "delete": ("pipelines:delete",),
    # abort_redrive / promote route to executions / alias caps; covered by the
    # broader sets. Kept minimal + conservative here to avoid false negatives.
}


@pytest.mark.parametrize("ps_id", sorted(_SEED_SETS.keys()))
def test_pipeline_grant_implies_coarse_capabilities(ps_id: str) -> None:
    """Every fine-grained pipeline action a set grants must be backed by the
    coarse capability that opens the corresponding route — otherwise the edge
    authorizer 403s BEFORE the fine-grained grant is evaluated in-handler,
    leaving the grant unreachable.

    Regressions caught: Viewer granted ``view`` but lacked ``pipelines:read``/
    ``pipelines:list`` (403 on GET /pipelines); Editor granted ``edit`` but
    lacked ``pipelines:update`` (403 on PATCH /pipelines/*). The two gates must
    agree (default sets ↔ decision point).
    """
    definition = _SEED_SETS[ps_id]
    grants = definition.get("pipeline_grants") or []
    if not grants:
        return
    perms = definition.get("permissions", {})
    if _has_wildcard(perms):
        return  # a wildcard set implicitly covers every route

    granted_actions: set[str] = set()
    for grant in grants:
        actions = grant.get("actions", [])
        if "*" in actions:
            granted_actions.update(_PIPELINE_ACTION_COARSE_CAPS)
        else:
            granted_actions.update(actions)

    missing: list[str] = []
    for action in granted_actions:
        for cap in _PIPELINE_ACTION_COARSE_CAPS.get(action, ()):
            if not perms.get(cap):
                missing.append(f"{action}→{cap}")
    assert not missing, (
        f"System set {ps_id!r} grants pipeline actions whose coarse route "
        f"capabilities are missing: {missing}. The edge authorizer would 403 "
        f"those routes before the fine-grained grant is evaluated."
    )


# ---------------------------------------------------------------------------
# Test-of-the-test (A2-2): the assertions have teeth on injected violations.
# ---------------------------------------------------------------------------


class TestOfTheTest:
    def test_bogus_id_would_fail_the_id_equality(self) -> None:
        """Injecting an extra seed id breaks (a); prove the equality is real."""
        seed_ids = set(_SEED_SETS.keys()) | {"totally-bogus-set"}
        assert seed_ids != SystemPermissionSetIds.all_ids()

    def test_bogus_capability_would_fail_validation(self) -> None:
        """A bogus capability must be rejected by the registry validator."""
        with pytest.raises(ValueError):
            validate_permission_string("bogus_resource:frobnicate")

    def test_platform_detection_is_reachable(self) -> None:
        """The platform-scope predicate actually distinguishes the two planes."""
        assert _is_platform_scope("platform.*:*") is True
        assert _is_platform_scope("*:*") is False
        assert _is_platform_scope("assets:read") is False
