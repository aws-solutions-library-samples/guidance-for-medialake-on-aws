"""Guardrail: the tenant-mismatch forbid is first and
non-overridable — it wins over EVERY permit, for any cross-tenant request.

The authorization model makes the tenant-isolation forbid the *only* always-wins rule in the
whole authorization model: a request whose resource tenant differs from the
token's active tenant is denied first, and no grant (owner, self, platform-admin,
or tenant-member-general) can override it.

This file locks that invariant against the **real** upstream components:

* It drives the real ``_call_avp`` (from the deployed authorizer bundle) with a
  genuine cross-tenant input via the ``resource_attributes`` lever, then
  evaluates the resulting AVP payload with the **same** faithful ``_cedar_decision``
  evaluator used by ``test_cedar_composition_correctness.py`` (reused by import,
  not re-implemented — so a divergence in the semantics model can't hide here).
* It asserts the forbid beats the platform-admin permit (AC #3) and beats the
  owner + tenant-member permits (AC #1), and — property-style (Hypothesis) — that
  ANY ``t_principal != t_resource`` pair denies regardless of which permits apply.
* It re-asserts the single-forbid / 5-policy invariants at the source level
  (this story authors NO new Cedar policy), complementing the synth-level checks
  in ``infra/tests/stacks/test_authorization_stack_cedar_policies.py`` and the
  permit-only checks in ``test_permit_only_invariant.py`` (kept green).

AC #3 boundary note: legitimate platform cross-tenant *administration* is NOT
delivered here — the platform-scope checks own it. This guardrail guarantees only that no
permit bypasses the forbid for tenant data.
"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import pathlib
import re
from types import ModuleType

from hypothesis import given, settings
from hypothesis import strategies as st

# This file lives at backend/tests/guardrails/test_tenant_forbid_first.py,
# so parents[3] is the repository root.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_AUTHORIZATION_STACK = REPO_ROOT / "infra/stacks/authorization_stack.py"
_COMPOSITION_TEST = pathlib.Path(__file__).with_name("test_cedar_composition_correctness.py")


def _load_composition_helpers() -> ModuleType:
    """Load the composition test module by path to reuse its REAL evaluator.

    Reusing ``_cedar_decision`` / ``_avp_client`` / ``_captured_entities`` /
    ``_principal`` / ``_resource_attrs`` guarantees this file tests the exact same
    forbid-wins semantics model and the same real ``_call_avp`` path — no parallel
    re-implementation to drift out of sync. Loaded by explicit path so it works
    identically under pytest-xdist workers.
    """
    spec = importlib.util.spec_from_file_location(
        "cedar_composition_helpers_for_forbid_first", _COMPOSITION_TEST
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_comp = _load_composition_helpers()
_cedar_decision = _comp._cedar_decision
_avp_client = _comp._avp_client
_captured_entities = _comp._captured_entities
_principal = _comp._principal
_resource_attrs = _comp._resource_attrs


def _capture_cross_tenant(t_principal: str, t_resource: str) -> dict:
    """Drive the real ``_call_avp`` for a (principal, resource) tenant pair.

    Returns the captured AVP request payload — the resource entity's ``tenant_id``
    is whatever the client built from ``resource_attributes`` (the lever), so
    a genuine mismatch is exercised, not a forced one.
    """
    client = _avp_client()
    captured = _captured_entities(client)
    # NOTE: ``_principal`` seeds the tenant via its Pydantic ALIAS (``tenantId``)
    # and the model has ``populate_by_name=True``, so the alias wins over a
    # ``tenant_id=`` field-name override — pass ``tenantId`` to actually set the
    # principal's tenant (otherwise it silently stays the default "tenant-1").
    asyncio.run(
        client._call_avp(
            principal=_principal(tenantId=t_principal),
            action="assets:read",
            resource_type="assets",
            resource_id="a-1",
            resource_attributes={"tenant_id": t_resource},
        )
    )
    return captured


# ===========================================================================
# AC #3 — forbid wins over the platform-admin permit
# ===========================================================================


class TestForbidBeatsPlatformAdmin:
    def test_cross_tenant_denied_even_for_platform_admin(self):
        """A cross-tenant request is DENY even when PlatformOperatorFullAccessPolicy
        would otherwise match (``is_platform_admin=True``). Forbid > platform-admin."""
        captured = _capture_cross_tenant("tenant-1", "tenant-2")
        # The mismatch is real: the client honored the supplied resource tenant.
        assert _resource_attrs(captured).get("tenant_id", {}).get("string") == "tenant-2"
        assert _cedar_decision(captured, is_platform_admin=True) == "DENY"

    def test_same_tenant_platform_admin_still_allowed(self):
        """Control: an in-tenant platform admin is ALLOWED — the forbid only bites
        on a genuine mismatch, it does not blanket-deny."""
        captured = _capture_cross_tenant("tenant-1", "tenant-1")
        assert _cedar_decision(captured, is_platform_admin=True) == "ALLOW"


# ===========================================================================
# AC #1 — forbid wins over owner + tenant-member permits
# ===========================================================================


class TestForbidBeatsEveryPermit:
    def test_cross_tenant_denied_even_with_owner_and_member_permits(self):
        """A cross-tenant request is DENY even when OwnerFullAccessPolicyV2 (the
        principal is the resource owner) AND TenantMemberGeneralAccessPolicy would
        both match. Forbid > owner and forbid > tenant-member."""
        captured = _capture_cross_tenant("tenant-1", "tenant-2")
        # Inject an owner attribute equal to the principal so OwnerFullAccessPolicyV2
        # would fire if the forbid did not win. (We are modelling "every permit
        # applies" at the evaluator level; the mismatch itself is real from the
        # client's construction.)
        principal_type = captured["principal"]["entityType"]
        principal_id = captured["principal"]["entityId"]
        for e in captured["entities"]["entityList"]:
            if e["identifier"]["entityType"] == captured["resource"]["entityType"]:
                e["attributes"]["owner"] = {
                    "entityIdentifier": {
                        "entityType": principal_type,
                        "entityId": principal_id,
                    }
                }
        # Even with owner + tenant-member + platform-admin all satisfiable, DENY.
        assert _cedar_decision(captured, is_platform_admin=True) == "DENY"

    # Each example rebuilds a fresh AVP client and re-imports the authorizer
    # bundle, so per-call timing is dominated by one-off module load on the first
    # example (~1s) — turn off Hypothesis's per-example deadline (this is a
    # correctness property, not a perf test) and keep a modest example count.
    @settings(deadline=None, max_examples=50)
    @given(
        t_principal=st.text(min_size=1, max_size=12, alphabet="abcdefghij-0123456789"),
        t_resource=st.text(min_size=1, max_size=12, alphabet="abcdefghij-0123456789"),
        is_admin=st.booleans(),
    )
    def test_property_any_mismatch_is_denied_regardless_of_permits(
        self, t_principal, t_resource, is_admin
    ):
        """Property: for ANY pair with ``t_principal != t_resource``, the decision is
        DENY regardless of which permits are present (owner injected + optional
        platform-admin). Same-tenant pairs are ALLOWed (the forbid does not fire)."""
        captured = _capture_cross_tenant(t_principal, t_resource)
        # Make owner match too, so "every permit" is on the table.
        principal_type = captured["principal"]["entityType"]
        principal_id = captured["principal"]["entityId"]
        for e in captured["entities"]["entityList"]:
            if e["identifier"]["entityType"] == captured["resource"]["entityType"]:
                e["attributes"]["owner"] = {
                    "entityIdentifier": {"entityType": principal_type, "entityId": principal_id}
                }
        decision = _cedar_decision(captured, is_platform_admin=is_admin)
        if t_principal != t_resource:
            assert decision == "DENY", (
                f"mismatch {t_principal!r} != {t_resource!r} must DENY even with "
                f"owner/member/admin permits (is_admin={is_admin})"
            )
        else:
            assert decision == "ALLOW"


# ===========================================================================
# Single-forbid / 5-policy invariants — this story authors NO new policy.
# ===========================================================================


def _cedar_statements() -> list[str]:
    """Return every Cedar ``statement=`` string authored in the stack (AST-based)."""
    source = _AUTHORIZATION_STACK.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(_AUTHORIZATION_STACK))
    statements: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        func_name = (
            func.attr
            if isinstance(func, ast.Attribute)
            else func.id
            if isinstance(func, ast.Name)
            else None
        )
        if func_name != "StaticPolicyDefinitionProperty":
            continue
        for kw in node.keywords:
            if kw.arg != "statement":
                continue
            value = kw.value
            if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
                value = value.func.value  # unwrap """...""".strip()
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                statements.append(value.value)
    return statements


def _count_effect(statement: str, effect: str) -> int:
    pattern = re.compile(rf"(?:^|\s){re.escape(effect)}\s*\(", re.MULTILINE)
    return len(pattern.findall(statement))


class TestPolicySetUnchanged:
    def test_exactly_nine_policies(self):
        """The set is exactly 9 policies (2 forbids + 7 permits). The second forbid is the
        Collection no-access forbid; see ``CollectionNoAccessForbidPolicy``.

        Before it: 8 policies (1 forbid + 7 permits).

        Arming the forbid added no Cedar policy (the original 5). Sharing and
        team ownership later added two ADDITIVE permits:
        ``OwnerTeamFullAccessPolicy`` (team-owned
        resources) and ``SharedResourceAccessPolicy`` (additive
        sharing). Declared-route authorization added one more PERMIT:
        ``UploadTargetAccessPolicy``
        — the allow-list-guarded grant for the ``upload`` action carved out of
        ``TenantMemberGeneralAccessPolicy``. All are pure permits that compose
        with the tenant-isolation forbid, so the single-forbid invariant below is
        untouched. Any further change to this count needs the same treatment:
        name the story and confirm the new policy is a permit.
        """
        statements = _cedar_statements()
        assert len(statements) == 9, (
            f"expected exactly 9 Cedar policies (2 forbids + 7 permits; "
            f"5 tenant permits + 2 share/ownership permits + "
            f"UploadTargetAccessPolicy), found {len(statements)}"
        )

    def test_exactly_two_forbids_and_one_is_tenant_isolation(self):
        """Two forbids: the tenant_id mismatch deny and the Collection no-access deny."""
        statements = _cedar_statements()
        forbids = [s for s in statements if _count_effect(s, "forbid") >= 1]
        assert len(forbids) == 2, f"expected exactly 2 forbids, found {len(forbids)}"
        assert any("resource is MediaLake::Collection" in f for f in forbids)
        forbid = next(f for f in forbids if "resource is MediaLake::Collection" not in f)
        assert "tenant_id" in forbid and "!=" in forbid, (
            "the single forbid must be the cross-tenant deny "
            "(principal.tenant_id != resource.tenant_id)"
        )

    def test_all_other_policies_are_permits(self):
        """Every non-forbid statement is a permit (permit-only model preserved)."""
        for s in _cedar_statements():
            if _count_effect(s, "forbid") >= 1:
                continue
            assert _count_effect(s, "permit") >= 1, (
                f"a non-forbid Cedar policy must be a permit; offending:\n{s}"
            )


def test_ac3_boundary_platform_admin_cross_tenant_is_deferred_to_2_6():
    """AC #3 boundary doc-assertion: legitimate platform cross-tenant administration
    is NOT delivered by this story.

    The forbid denies EVERY cross-tenant data request, including a platform admin's
    (asserted above). The mechanism by which a platform-scoped principal legitimately
    administers other tenants belongs to the platform-scope checks; this guardrail guarantees only that no
    permit bypasses the forbid for tenant data. This test documents that boundary and
    fails loudly if someone later weakens the forbid to carve out platform admins here
    instead of in 2.6.
    """
    captured = _capture_cross_tenant("tenant-1", "tenant-2")
    assert _cedar_decision(captured, is_platform_admin=True) == "DENY", (
        "platform-admin cross-tenant access must NOT be granted by weakening the "
        "tenant forbid — that carve-out belongs to the platform-scope check"
    )
