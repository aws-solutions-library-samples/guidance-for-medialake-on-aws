"""Guardrail: the ``resource_attributes`` tenant lever that
arms the mismatch forbid is honored in EVERY documented shape — and cannot be
silently defeated.

makes ``_call_avp`` honor a caller-supplied resource ``tenant_id`` so the
``TenantIsolationPolicyV2`` forbid can fire on a genuine cross-tenant request.
The helper (`_extract_resource_tenant`) is contracted to:

  * accept the AVP-typed shape ``{"tenant_id": {"string": "t"}}`` (and defensively
    ``{"String": "t"}``), normalizing it to the resource entity's ``tenant_id``;
  * accept the plain shape ``{"tenant_id": "t"}``;
  * fall back to the claim tenant when no usable tenant is supplied; and
  * treat a **blank/whitespace** value as ABSENT — a blank supplied tenant must
    NOT become the resource tenant (otherwise a caller could pass ``" "`` to
    manufacture a phantom mismatch, or an empty string could silently defeat the
    check by never differing from a real claim tenant).

The story's own tests (``test_cedar_composition_correctness.py``,
``test_tenant_forbid_first.py``) only ever exercise the **plain** shape and
``None``. This file locks the remaining contracted branches — the TYPED shape
(the shape a real 2.7 decision-time resolver will hand in, since AVP entities are
typed) and the BLANK-value security guard — end-to-end through the real
``_call_avp``, so a regression in the lever cannot silently re-dormant the forbid.
"""

from __future__ import annotations

import asyncio
import importlib.util
import pathlib
from types import ModuleType

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_COMPOSITION_TEST = pathlib.Path(__file__).with_name("test_cedar_composition_correctness.py")
_AVP_CLIENT = REPO_ROOT / "backend/src/auth/custom_authorizer/avp_client.py"


def _load_composition_helpers() -> ModuleType:
    """Reuse the composition test's REAL ``_call_avp`` driver + evaluator.

    Reusing ``_avp_client`` / ``_captured_entities`` / ``_principal`` /
    ``_resource_attrs`` / ``_cedar_decision`` guarantees this file tests the exact
    same real path and forbid-wins semantics — no parallel re-implementation to
    drift. Loaded by explicit path so it works under pytest-xdist workers (matches
    ``test_tenant_forbid_first.py``).
    """
    spec = importlib.util.spec_from_file_location(
        "cedar_composition_helpers_for_tenant_lever", _COMPOSITION_TEST
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_comp = _load_composition_helpers()
_avp_client = _comp._avp_client
_captured_entities = _comp._captured_entities
_principal = _comp._principal
_resource_attrs = _comp._resource_attrs
_cedar_decision = _comp._cedar_decision


def _load_avp_client_module() -> ModuleType:
    """Load ``avp_client`` by path to reach the module-private helper under test."""
    spec = importlib.util.spec_from_file_location("avp_client_for_tenant_lever", _AVP_CLIENT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_avp_mod = _load_avp_client_module()
_extract_resource_tenant = _avp_mod._extract_resource_tenant


def _resource_tenant_of(captured: dict) -> str | None:
    return _resource_attrs(captured).get("tenant_id", {}).get("string")


def _drive(t_principal: str, resource_attributes: dict | None) -> dict:
    """Drive the real ``_call_avp`` and return the captured AVP request payload."""
    client = _avp_client()
    captured = _captured_entities(client)
    # ``_principal`` seeds the tenant via its Pydantic ALIAS (``tenantId``) with
    # populate_by_name=True, so the alias wins over a field-name override — pass
    # ``tenantId`` to actually vary the principal tenant (see forbid-first test).
    asyncio.run(
        client._call_avp(
            principal=_principal(tenantId=t_principal),
            action="assets:read",
            resource_type="assets",
            resource_id="a-1",
            resource_attributes=resource_attributes,
        )
    )
    return captured


# ===========================================================================
# Unit level — the helper honors each documented shape (and rejects the rest).
# ===========================================================================


class TestExtractResourceTenantShapes:
    def test_typed_shape_string_is_extracted(self):
        """AVP-typed shape ``{"tenant_id": {"string": "t2"}}`` yields ``"t2"``."""
        assert _extract_resource_tenant({"tenant_id": {"string": "t2"}}) == "t2"

    def test_typed_shape_capital_string_key_is_extracted(self):
        """Defensive: the capitalized ``{"String": "t2"}`` key is also accepted."""
        assert _extract_resource_tenant({"tenant_id": {"String": "t2"}}) == "t2"

    def test_plain_shape_is_extracted(self):
        """Plain shape ``{"tenant_id": "t2"}`` yields ``"t2"``."""
        assert _extract_resource_tenant({"tenant_id": "t2"}) == "t2"

    def test_none_and_empty_mapping_fall_back(self):
        """No usable tenant → ``None`` (caller falls back to the claim tenant)."""
        assert _extract_resource_tenant(None) is None
        assert _extract_resource_tenant({}) is None
        assert _extract_resource_tenant({"owner": "someone"}) is None

    def test_blank_plain_value_is_treated_as_absent(self):
        """A whitespace-only plain value must NOT become the resource tenant."""
        assert _extract_resource_tenant({"tenant_id": "   "}) is None

    def test_blank_typed_value_is_treated_as_absent(self):
        """A whitespace-only / empty typed value must NOT become the resource tenant."""
        assert _extract_resource_tenant({"tenant_id": {"string": "  "}}) is None
        assert _extract_resource_tenant({"tenant_id": {"string": ""}}) is None

    def test_non_string_value_is_ignored(self):
        """A non-string tenant (int / None) is not a usable tenant → absent."""
        assert _extract_resource_tenant({"tenant_id": 123}) is None
        assert _extract_resource_tenant({"tenant_id": None}) is None


# ===========================================================================
# End-to-end — the lever arms the forbid through the TYPED shape too, and the
# blank guard cannot be used to defeat the mismatch check.
# ===========================================================================


class TestTypedShapeArmsForbidEndToEnd:
    def test_typed_cross_tenant_resource_arms_forbid(self):
        """A caller supplying the TYPED cross-tenant shape produces a real mismatch
        (resource entity carries ``tenant-2`` by the client's own construction) and
        the forbid DENIES — even for a platform admin. No post-hoc mutation.

        This is the shape a decision-time resolver will hand in (AVP
        entity attributes are typed), so it must arm the forbid exactly like the
        plain shape does."""
        captured = _drive("tenant-1", {"tenant_id": {"string": "tenant-2"}})
        assert _resource_tenant_of(captured) == "tenant-2", (
            "the client must honor the TYPED resource_attributes shape so the "
            "cross-tenant mismatch is real"
        )
        assert _cedar_decision(captured, is_platform_admin=True) == "DENY"

    def test_typed_same_tenant_resource_allows(self):
        """Control: the TYPED shape naming the SAME tenant is not a mismatch → ALLOW."""
        captured = _drive("tenant-1", {"tenant_id": {"string": "tenant-1"}})
        assert _resource_tenant_of(captured) == "tenant-1"
        assert _cedar_decision(captured) == "ALLOW"


class TestBlankLeverCannotDefeatOrForgeMismatch:
    def test_blank_supplied_tenant_falls_back_to_claim(self):
        """A blank supplied resource tenant falls back to the CLAIM tenant — it does
        NOT leave the resource tenant blank (which would either forge a phantom
        mismatch against a real claim, or defeat the check by never differing)."""
        captured = _drive("tenant-1", {"tenant_id": "   "})
        assert _resource_tenant_of(captured) == "tenant-1", (
            "a blank supplied resource tenant must fall back to the claim tenant, "
            "never become the resource tenant"
        )
        # Same-tenant (fallback) → the forbid does not fire; ordinary in-tenant ALLOW.
        assert _cedar_decision(captured) == "ALLOW"

    def test_blank_typed_supplied_tenant_falls_back_to_claim(self):
        """Same guard via the TYPED shape: a blank typed value falls back to claim."""
        captured = _drive("tenant-1", {"tenant_id": {"string": ""}})
        assert _resource_tenant_of(captured) == "tenant-1"
        assert _cedar_decision(captured) == "ALLOW"

    def test_resource_tenant_is_always_present(self):
        """Regardless of the supplied shape, the resource entity ALWAYS carries a
        non-empty ``tenant_id`` (the STRICT schema marks it required; an absent or
        blank value would fail validation → silent over-deny)."""
        for attrs in (None, {}, {"tenant_id": "   "}, {"tenant_id": {"string": ""}}):
            captured = _drive("tenant-1", attrs)
            tenant = _resource_tenant_of(captured)
            assert isinstance(tenant, str) and tenant.strip(), (
                f"resource tenant must always be a non-empty string; "
                f"resource_attributes={attrs!r} produced {tenant!r}"
            )
