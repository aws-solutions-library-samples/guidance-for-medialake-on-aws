"""Guardrail: RBAC + ABAC composition is correct.

Two load-bearing properties of the permit-only composition:

1. **Overlapping grants compose as an additive union** (AC #3). When a principal
   draws scopes from several teams, ``normalize_scopes`` on the union yields the
   minimal-but-equivalent set: a broader scope absorbs a narrower one, and the
   platform carve-out is preserved (a tenant ``*:*`` never swallows
   ``platform.*``). No grant subtracts from another. Covered with property-based
   tests (Hypothesis).

2. **The fix makes Cedar meaningful** (AC #1). After removing the fake
   ``owner = principal`` attribute, the resource entity built for a non-self,
   non-admin, in-tenant request carries ``tenant_id`` and NO ``owner`` — so:
     - ``OwnerFullAccessPolicyV2`` (``resource has owner && resource.owner ==
       principal``) does NOT fire (``resource has owner`` is false), and
     - ``TenantMemberGeneralAccessPolicy`` (same-tenant) DOES fire, and
     - a cross-tenant request is still denied by the tenant-isolation forbid.
   We assert the *entity shape* the real ``_call_avp`` emits (mocking only the
   boto3 client) and evaluate the three canonical Cedar policies against it with
   a faithful in-test evaluator (Cedar itself is not available in unit tests).
"""

from __future__ import annotations

import asyncio
import importlib.util
import pathlib
import sys
import types
from types import ModuleType
from unittest.mock import MagicMock

import pytest
from hypothesis import given
from hypothesis import strategies as st

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_AUTHORIZER_ROOT = REPO_ROOT / "backend/src/auth/custom_authorizer"

# The custom authorizer bundle depends on two Lambda-layer leaf deps that are
# absent from the local venv (``jwt`` for the JWT strategy, ``cachetools`` for
# the L1 memory cache). Stub them so avp_client / models import cleanly, matching
# the convention in tests/auth/test_authorizer_decision_point.py.
for _leaf in ("jwt", "cachetools"):
    if _leaf not in sys.modules:
        _stub = types.ModuleType(_leaf)
        _stub.__dict__.setdefault("__getattr__", lambda name: MagicMock())
        sys.modules[_leaf] = _stub


def _load_authorizer_module(mod_name: str, file_stem: str) -> ModuleType:
    """Load a custom_authorizer module by file path under a unique alias.

    The authorizer directory is added to ``sys.path`` so the module's bare
    intra-package imports (``models``, ``cache.*``) resolve, mirroring the
    Lambda runtime where that directory is the code root.
    """
    root = str(_AUTHORIZER_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    spec = importlib.util.spec_from_file_location(mod_name, _AUTHORIZER_ROOT / f"{file_stem}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_permissions = _load_authorizer_module("authz_perms_composition", "permissions")
normalize_scopes = _permissions.normalize_scopes
permission_granted = _permissions.permission_granted


# ===========================================================================
# AC #3 — overlapping grants compose as an additive union
# ===========================================================================

# Draw scopes from a small, realistic catalog so wildcards actually overlap.
_RESOURCES = ["assets", "assets.versions", "collections", "pipelines", "teams", "*"]
_ACTIONS = ["read", "list", "create", "update", "delete", "*"]
_scope = st.builds(lambda r, a: f"{r}:{a}", st.sampled_from(_RESOURCES), st.sampled_from(_ACTIONS))
_scope_sets = st.lists(_scope, min_size=0, max_size=12).map(set)


class TestAdditiveUnionComposition:
    @given(team_a=_scope_sets, team_b=_scope_sets)
    def test_union_is_lossless_normalization_grants_exactly_the_union(self, team_a, team_b):
        """The normalized union grants EVERY scope either team granted, and grants
        NOTHING that the raw union did not (additive + lossless)."""
        union = team_a | team_b
        normalized = normalize_scopes(union)

        # Lossless: everything in the raw union is still granted by the minimal set.
        for scope in union:
            assert permission_granted(normalized, scope), (
                f"{scope} granted by raw union but not by normalized {normalized}"
            )

        # No over-grant: every scope the normalized set grants was already granted
        # by the raw union (nothing invented).
        for scope in normalized:
            assert permission_granted(union, scope)

    @given(scopes=_scope_sets)
    def test_normalize_is_idempotent(self, scopes):
        """Normalizing an already-normalized set is a no-op (stable minimal form)."""
        once = normalize_scopes(scopes)
        twice = normalize_scopes(once)
        assert sorted(once) == sorted(twice)

    def test_broader_scope_absorbs_narrower(self):
        """A team with ``assets:*`` absorbs another team's ``assets:read``."""
        team_direct = {"assets:read"}
        team_broad = {"assets:*"}
        normalized = normalize_scopes(team_direct | team_broad)
        assert "assets:read" not in normalized
        assert "assets:*" in normalized
        # Still grants the narrower capability (additive union preserved).
        assert permission_granted(normalized, "assets:read")

    def test_full_tenant_grant_collapses_but_preserves_platform_carveout(self):
        """``*:*`` collapses tenant scopes but never absorbs ``platform.*`` scopes."""
        scopes = {"assets:read", "collections:*", "*:*", "platform.tenants:read"}
        normalized = normalize_scopes(scopes)
        assert "*:*" in normalized
        assert "assets:read" not in normalized
        assert "collections:*" not in normalized
        # Platform scope survives (carve-out): *:* does NOT grant it.
        assert "platform.tenants:read" in normalized
        assert not permission_granted({"*:*"}, "platform.tenants:read")


# ===========================================================================
# AC #1 — the fix: resource entity shape drives correct Cedar firing
# ===========================================================================


def _avp_client():
    """Fresh AVPClient with a mocked boto3 client (no real AVP call)."""
    from unittest.mock import MagicMock

    avp_mod = _load_authorizer_module("authz_avp_client_composition", "avp_client")
    client = avp_mod.AVPClient()
    client.policy_store_id = "ps-test"
    client.client = MagicMock()
    return client


def _principal(**overrides):
    from models import AuthStrategy, PrincipalType

    kwargs = {
        "principalType": PrincipalType.USER,
        "principalId": "user-1",
        "tenantId": "tenant-1",
        "groups": [],
        "teams": ["TeamAlpha"],
        "permissions": ["assets:read"],
        "authStrategy": AuthStrategy.JWT,
    }
    kwargs.update(overrides)
    from models import Principal

    return Principal(**kwargs)


def _captured_entities(client) -> dict:
    """Run _call_avp with a capturing fake client; return entities keyed by identity."""
    captured: dict = {}

    def _fake(**params):
        captured.update(params)
        return {"decision": "ALLOW", "determiningPolicies": [], "errors": []}

    client.client.is_authorized.side_effect = _fake
    return captured


# --- A faithful in-test evaluator of the three canonical Cedar policies -----
#
# Cedar itself is unavailable in unit tests, so we evaluate the exact ``when``
# clauses of the policies authored in authorization_stack.py against the AVP
# request the real _call_avp emits. forbid wins over permit (permit-only model).


def _resource_attrs(captured) -> dict:
    resource_id = captured["resource"]["entityId"]
    resource_type = captured["resource"]["entityType"]
    for e in captured["entities"]["entityList"]:
        if (
            e["identifier"]["entityId"] == resource_id
            and e["identifier"]["entityType"] == resource_type
        ):
            return e.get("attributes", {})
    return {}


def _principal_attrs(captured) -> dict:
    pid = captured["principal"]["entityId"]
    ptype = captured["principal"]["entityType"]
    for e in captured["entities"]["entityList"]:
        if e["identifier"]["entityId"] == pid and e["identifier"]["entityType"] == ptype:
            return e.get("attributes", {})
    return {}


def _cedar_decision(captured, *, is_platform_admin: bool = False) -> str:
    """Evaluate the 5-policy permit-only set against an AVP request payload.

    Mirrors the Cedar semantics: the single tenant-isolation forbid wins; else
    any matching permit → ALLOW; else default DENY.
    """
    p_attrs = _principal_attrs(captured)
    r_attrs = _resource_attrs(captured)
    principal_id = captured["principal"]["entityId"]

    p_tenant = p_attrs.get("tenant_id", {}).get("string")
    r_tenant = r_attrs.get("tenant_id", {}).get("string")

    # Policy 1: tenant-isolation forbid (wins over any permit).
    if p_tenant is not None and r_tenant is not None and p_tenant != r_tenant:
        return "DENY"

    # Policy 1b: Collection no-access forbid (a collection instance with no level).
    if captured["resource"]["entityType"].endswith("Collection"):
        level = r_attrs.get("access_level", {}).get("string")
        route_scoped = r_attrs.get("route_scoped", {}).get("boolean", False)
        if not route_scoped and (level is None or level == "none"):
            return "DENY"

    # Policy 2: OwnerFullAccessPolicyV2 — resource has owner && owner == principal.
    owner = r_attrs.get("owner", {}).get("entityIdentifier", {}).get("entityId")
    if owner is not None and owner == principal_id:
        return "ALLOW"

    # Policy 3: SelfAccessPolicyV2 — resource has user_id && user_id == principal.
    user_id = r_attrs.get("user_id", {}).get("entityIdentifier", {}).get("entityId")
    if user_id is not None and user_id == principal_id:
        return "ALLOW"

    # Policy 4: PlatformOperatorFullAccessPolicy — same-tenant platform operator.
    if is_platform_admin and p_tenant is not None and r_tenant is not None and p_tenant == r_tenant:
        return "ALLOW"

    # Policy 5: TenantMemberGeneralAccessPolicy — same-tenant principal.
    if p_tenant is not None and r_tenant is not None and p_tenant == r_tenant:
        return "ALLOW"

    return "DENY"


class TestResourceEntityTypeMatchesStrictSchema:
    """AC #1 correctness lock: the resource entity type ``_call_avp`` emits MUST
    be a type the STRICT Cedar schema declares.

    The route layer hands ``_call_avp`` the PLURAL route noun (``assets``); the
    schema in ``authorization_stack.py`` declares SINGULAR entity types
    (``MediaLake::Asset``) and every action's ``appliesTo`` lists only those.
    If the client emits a plural ``MediaLake::Assets``, a STRICT-validated policy
    store rejects the request and ``_call_avp`` fail-secures to DENY — which would
    make ``TenantMemberGeneralAccessPolicy`` (and every resource permit) unable to
    fire, silently defeating this story's whole point. This lock catches any
    regression of that mapping by cross-checking against the real schema.
    """

    def _schema_resource_entity_types(self) -> set[str]:
        """Extract the ``MediaLake::*`` entity types the Cedar schema declares."""
        import re

        stack_src = (REPO_ROOT / "infra/stacks/authorization_stack.py").read_text(encoding="utf-8")
        # The schema's action appliesTo blocks name each resource entity type as a
        # ``"MediaLake::Xxx"`` string literal; collect the distinct set.
        return set(re.findall(r'"(MediaLake::[A-Za-z]+)"', stack_src))

    def test_known_route_nouns_map_to_declared_schema_entity_types(self):
        client = _avp_client()
        declared = self._schema_resource_entity_types()
        # The resource nouns the route layer can hand to the authorizer.
        for noun in ("assets", "collections", "pipelines", "reviews", "userprofile"):
            captured = _captured_entities(client)
            asyncio.run(
                client._call_avp(
                    principal=_principal(),
                    action=f"{noun}:read",
                    resource_type=noun,
                    resource_id="r-1",
                )
            )
            emitted = captured["resource"]["entityType"]
            assert emitted in declared, (
                f"resource_type {noun!r} emits {emitted!r}, which is not a Cedar "
                f"schema entity type — a STRICT store would reject it (fail-secure "
                f"DENY). Declared types: {sorted(declared)}"
            )
            # Specifically: never the plural form the route noun would naively
            # capitalize to.
            assert not emitted.endswith("s"), (
                f"{emitted!r} looks plural; the schema declares singular entity types"
            )


class TestTaskOneFixMakesCedarMeaningful:
    def test_non_userprofile_resource_has_no_fake_owner(self):
        """The fix: an Asset resource entity carries tenant_id and NO owner."""
        client = _avp_client()
        captured = _captured_entities(client)
        asyncio.run(
            client._call_avp(
                principal=_principal(),
                action="assets:read",
                resource_type="assets",
                resource_id="a-1",
            )
        )
        attrs = _resource_attrs(captured)
        assert "tenant_id" in attrs, "tenant_id must always be present"
        assert "owner" not in attrs, (
            "the fake owner=principal must be gone — otherwise "
            "OwnerFullAccessPolicyV2 is a universal permit"
        )

    def test_userprofile_still_carries_user_id_for_self_access(self):
        """The /me/* UserProfile branch keeps user_id = principal (SelfAccessPolicyV2)."""
        client = _avp_client()
        captured = _captured_entities(client)
        asyncio.run(
            client._call_avp(
                principal=_principal(),
                action="userprofile:read",
                resource_type="userprofile",
                resource_id="user-1",
            )
        )
        attrs = _resource_attrs(captured)
        user_id = attrs.get("user_id", {}).get("entityIdentifier", {}).get("entityId")
        assert user_id == "user-1"
        assert "owner" not in attrs

    def test_non_owner_non_admin_in_tenant_request_is_permitted(self):
        """AC #1: after the fix, an ordinary in-tenant request is PERMITTED by
        TenantMemberGeneralAccessPolicy (NOT by a fake-owner permit)."""
        client = _avp_client()
        captured = _captured_entities(client)
        asyncio.run(
            client._call_avp(
                principal=_principal(principal_id="user-1", tenant_id="tenant-1"),
                action="assets:read",
                resource_type="assets",
                resource_id="a-owned-by-someone-else",
            )
        )
        # No owner attr → OwnerFullAccess does NOT fire; same-tenant → TenantMember fires.
        attrs = _resource_attrs(captured)
        assert "owner" not in attrs
        assert _cedar_decision(captured) == "ALLOW"

    def test_cross_tenant_request_is_denied_regardless_of_grants(self):
        """AC #1 / tenant isolation: a cross-tenant request is DENIED even for an
        admin — the forbid wins over every permit.

        Rewrite (discharges the retrospective action *"derive test inputs
        from the real upstream component — kill the test-masks-the-gap class"*):
        the previous version proved the forbid only by MUTATING the captured
        resource tenant to ``tenant-2`` AFTER the call, which never exercised the
        client actually constructing a cross-tenant entity — masking the fact that
        the forbid was dormant. This drives the REAL ``_call_avp`` with a genuine
        cross-tenant input via the new lever (``resource_attributes``) and
        asserts the resource entity carries ``tenant-2`` because the client HONORED
        the argument — with NO post-hoc mutation."""
        client = _avp_client()
        captured = _captured_entities(client)
        # Principal in tenant-1; caller supplies a resource in tenant-2. The client
        # itself must build the resource entity with tenant_id == "tenant-2".
        asyncio.run(
            client._call_avp(
                principal=_principal(tenant_id="tenant-1"),
                action="assets:read",
                resource_type="assets",
                resource_id="a-1",
                resource_attributes={"tenant_id": "tenant-2"},
            )
        )
        # The mismatch arises from the client's OWN construction — not a mutation.
        attrs = _resource_attrs(captured)
        assert attrs.get("tenant_id", {}).get("string") == "tenant-2", (
            "the client must honor resource_attributes['tenant_id'] so the "
            "cross-tenant mismatch is real, not forced by the test"
        )
        # Forbid wins even for a platform admin (AC #3): DENY, no post-hoc edits.
        assert _cedar_decision(captured, is_platform_admin=True) == "DENY"

    def test_same_tenant_fallback_when_no_resource_tenant_supplied(self):
        """AC #1 companion: with ``resource_attributes=None`` the resource tenant
        equals the CLAIM tenant (same-tenant → ALLOW), proving the fallback that
        keeps the edge path working is intact after arming the forbid."""
        client = _avp_client()
        captured = _captured_entities(client)
        asyncio.run(
            client._call_avp(
                principal=_principal(tenant_id="tenant-1"),
                action="assets:read",
                resource_type="assets",
                resource_id="a-1",
                resource_attributes=None,
            )
        )
        attrs = _resource_attrs(captured)
        assert attrs.get("tenant_id", {}).get("string") == "tenant-1", (
            "with no supplied resource tenant, the resource entity must fall back to "
            "the claim tenant (interim default) — same-tenant, so no false mismatch"
        )
        assert _cedar_decision(captured) == "ALLOW"


class TestCollectionNoAccessForbid:
    """The second forbid: a collection INSTANCE with no level is denied, a route with no
    instance (list, create, literal sub-paths) is not. Driven through the real ``_call_avp``."""

    def _decide(self, resource_id, attributes):
        client = _avp_client()
        captured = _captured_entities(client)
        asyncio.run(
            client._call_avp(
                principal=_principal(tenant_id="tenant-1"),
                action="collections:read",
                resource_type="collections",
                resource_id=resource_id,
                resource_attributes=attributes,
            )
        )
        return captured

    def test_level_none_is_denied_even_for_a_platform_admin(self):
        captured = self._decide("c-1", {"tenant_id": "tenant-1", "access_level": "none"})
        assert _cedar_decision(captured, is_platform_admin=True) == "DENY"

    def test_an_instance_with_no_level_is_denied(self):
        captured = self._decide("c-1", {"tenant_id": "tenant-1"})
        assert _cedar_decision(captured) == "DENY"
        assert _cedar_decision(self._decide("c-1", None)) == "DENY"

    @pytest.mark.parametrize("level", ["viewer", "contributor", "editor", "admin", "owner"])
    def test_any_real_level_is_not_forbidden(self, level):
        captured = self._decide("c-1", {"tenant_id": "tenant-1", "access_level": level})
        assert _cedar_decision(captured) == "ALLOW"

    @pytest.mark.parametrize("resource_id", ["*", "favorites", "shareable-principals"])
    def test_a_route_with_no_instance_still_works(self, resource_id):
        captured = self._decide(resource_id, {"collection_route": True})
        assert _resource_attrs(captured)["route_scoped"] == {"boolean": True}
        assert _cedar_decision(captured) == "ALLOW"

    def test_the_marker_is_never_sent_with_a_level(self):
        captured = self._decide("c-1", {"tenant_id": "tenant-1", "access_level": "viewer"})
        assert "route_scoped" not in _resource_attrs(captured)
