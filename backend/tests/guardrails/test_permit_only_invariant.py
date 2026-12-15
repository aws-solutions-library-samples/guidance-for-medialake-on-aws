"""Guardrail: the permit-only invariant.

v2 is a **permit-only** authorization model. Access is additive: some grant must
permit an action, and nothing subtracts. The *only* deny in the whole system is
the single structural tenant-isolation ``forbid`` in the Cedar policy set
(other tests harden its semantics; this one locks the set of forbids: it and the Collection no-access forbid).

The ``PermissionSet`` data model reserves a ``False`` (deny) effect in
``permissions: dict[str, bool]`` for a future v3, but nothing in v2 may emit or
evaluate it. These guardrails fail the build if the permit-only invariant is
broken at any of the three enforcement layers:

- **Cedar/AVP** — exactly one ``forbid(`` across the whole policy set, every
  other statement is a ``permit(`` (Test 1).
- **Pre-token resolution** — ``_resolve_team_permissions`` only ever reads the
  scope *string* out of ``RESOLVED_PERMISSIONS`` rows; a ``False``-effect entry
  can never leak into the resolved ``custom:permissions`` claim (Test 2).
- **Edge authorizer** — ``permission_granted`` is a pure permit matcher over a
  set of scope strings; it never consults a deny-effect boolean and never raises
  on a scope (Test 3).

If you legitimately need to add a second forbid (you almost certainly do not in
v2), this guardrail must be updated deliberately with a written rationale — that
is the point of the friction.
"""

from __future__ import annotations

import ast
import importlib.util
import pathlib
import re
from types import ModuleType

# This file lives at backend/tests/guardrails/test_permit_only_invariant.py,
# so parents[3] is the repository root.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

_AUTHORIZATION_STACK = REPO_ROOT / "infra/stacks/authorization_stack.py"
_AUTHORIZER_PERMISSIONS = REPO_ROOT / "backend/src/auth/custom_authorizer/permissions.py"
_PRE_TOKEN_HANDLER = REPO_ROOT / "backend/src/auth/pre_token_gen/handler.py"


def _load_module(path: pathlib.Path, name: str) -> ModuleType:
    """Load a module from an explicit filesystem path (no package import)."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader, f"could not load {path}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Cedar policy statement extraction
# ---------------------------------------------------------------------------


def _cedar_statements() -> list[str]:
    """Return every Cedar policy statement string authored in the stack.

    Parses ``authorization_stack.py`` with :mod:`ast` and collects the
    ``statement=`` keyword string passed to each
    ``StaticPolicyDefinitionProperty(...)`` construction. This is robust to
    reordering / renaming of the policies — it keys off the constructor, not a
    hard-coded count.
    """
    source = _AUTHORIZATION_STACK.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(_AUTHORIZATION_STACK))

    statements: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        # Match StaticPolicyDefinitionProperty(...) (attribute or bare name).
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
            # The statement is a string literal, possibly wrapped in .strip().
            value = kw.value
            if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
                # e.g. \"\"\"...\"\"\".strip()
                value = value.func.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                statements.append(value.value)
    return statements


def _count_effect(statement: str, effect: str) -> int:
    """Count occurrences of a Cedar ``permit(``/``forbid(`` effect keyword.

    Matches the effect only at a statement-leading position (start of the
    trimmed statement or after whitespace/newline) followed by ``(`` — so the
    words appearing inside a comment or description do not count.
    """
    pattern = re.compile(rf"(?:^|\s){re.escape(effect)}\s*\(", re.MULTILINE)
    return len(pattern.findall(statement))


# ===========================================================================
# Test 1 — No Cedar forbid beyond tenant-isolation
# ===========================================================================


class TestNoExtraCedarForbid:
    def test_exactly_two_forbids_across_all_policies(self):
        """Exactly TWO ``forbid(`` statements exist: tenant isolation and collection no-access."""
        statements = _cedar_statements()
        # Sanity: the extractor actually found the policy set (guards against a
        # silent parse regression turning this into a vacuous pass).
        assert len(statements) >= 5, (
            f"expected the 5-policy set, extracted {len(statements)} statements"
        )

        forbid_total = sum(_count_effect(s, "forbid") for s in statements)
        assert forbid_total == 2, (
            f"permit-only invariant broken: expected exactly TWO Cedar forbids "
            f"(tenant isolation and the Collection no-access forbid), found {forbid_total}. "
            f"No user-authored deny policies are allowed in v2."
        )

    def test_the_forbids_are_tenant_isolation_and_collection_no_access(self):
        """One forbid keys off a tenant_id mismatch; the other only ever touches Collection."""
        statements = _cedar_statements()
        forbids = [s for s in statements if _count_effect(s, "forbid") >= 1]
        assert len(forbids) == 2
        isolation = [f for f in forbids if "principal.tenant_id != resource.tenant_id" in f]
        assert len(isolation) == 1
        (no_access,) = [f for f in forbids if f not in isolation]
        # Scoped to the Collection type in the policy head, so it cannot reach another type.
        assert "resource is MediaLake::Collection" in no_access
        assert "access_level" in no_access
        assert "route_scoped" in no_access

    def test_all_non_forbid_policies_are_permit(self):
        """Every statement that is not the forbid contains a ``permit(``."""
        statements = _cedar_statements()
        for s in statements:
            if _count_effect(s, "forbid") >= 1:
                continue
            assert _count_effect(s, "permit") >= 1, (
                f"a non-forbid Cedar policy must be a permit; offending statement:\n{s}"
            )


# ===========================================================================
# Test 2 — Pre-token resolution emits only permit scopes
# ===========================================================================


class TestPreTokenResolutionPermitOnly:
    def test_resolution_reads_only_the_scope_string_never_an_effect_boolean(self):
        """``_permission_scopes`` — the one place a RESOLVED_PERMISSIONS row becomes
        scopes — extracts scope *strings* from the row's ``permissions`` list; it
        never reads a per-scope boolean effect. A ``False``-effect entry has no path
        into the resolved claim because the resolution table stores a list of
        strings, not a map of scope→bool.

        We assert this structurally on the source: the function pulls values out
        of a DynamoDB ``L`` (list) of ``S`` (string) items, and there is no
        ``BOOL``/boolean effect handling in the resolution loop.
        """
        source = _PRE_TOKEN_HANDLER.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(_PRE_TOKEN_HANDLER))

        func = next(
            (
                n
                for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == "_permission_scopes"
            ),
            None,
        )
        assert func is not None, "_permission_scopes not found"

        body_src = ast.get_source_segment(source, func) or ""
        # It reads the string leaf of the permissions list...
        assert '"L"' in body_src and '"S"' in body_src, (
            "resolution must read the DynamoDB List-of-Strings permissions shape"
        )
        # ...and never consults a boolean deny effect.
        assert '"BOOL"' not in body_src, (
            "permit-only: the pre-token resolution must not read a BOOL effect"
        )

    def test_false_effect_entry_cannot_be_resolved_into_the_claim(self):
        """Behavioural lock: drive the REAL grant reader (``_read_tenant_grants``, the
        one BatchGetItem behind ``custom:permissions``) with a response whose
        permissions list mixes a normal permit scope (``{"S": ...}``) with a
        hypothetical deny-effect entry (``{"BOOL": False}``) and assert the resolved
        ``custom:permissions`` string carries only the permit scopes — the deny
        effect leaves no trace.

        This calls the actual resolver (not a re-implementation of its loop), so a
        regression that started honouring a BOOL effect would fail here.
        """
        import os
        from unittest.mock import MagicMock, patch

        handler = _load_module(_PRE_TOKEN_HANDLER, "pre_token_gen_permit_only")

        # A DynamoDB client whose batch_get_item returns one row with a mixed
        # permissions list: two permit strings and a reserved BOOL deny effect.
        fake_client = MagicMock()
        fake_client.batch_get_item.return_value = {
            "Responses": {
                "perms-table": [
                    {
                        "SK": {"S": "RESOLVED_PERMISSIONS"},
                        "permissions": {
                            "L": [
                                {"S": "assets:read"},
                                {"BOOL": False},  # reserved deny effect — must be ignored
                                {"S": "collections:list"},
                            ]
                        },
                    }
                ]
            },
            "UnprocessedKeys": {},
        }

        with (
            patch.dict(
                os.environ,
                {
                    "PERMISSIONS_TABLE_NAME": "perms-table",
                    "USERS_TABLE_NAME": "",
                    "TEAMS_TABLE_NAME": "",
                },
                clear=False,
            ),
            patch.object(handler.boto3, "client", return_value=fake_client),
        ):
            os.environ.pop("TENANTS_TABLE_NAME", None)
            # Users and Teams tables unset: only the permissions table is read.
            grants = handler._read_tenant_grants("tenant-1", "user-1")

        assert not grants.suspended
        resolved = handler._encode_scopes(set(grants.scopes))
        resolved_scopes = set(resolved.split(","))
        # Only the permit strings survived; no boolean/deny effect leaked in.
        assert resolved_scopes == {"assets:read", "collections:list"}
        assert "False" not in resolved and "True" not in resolved
        assert all(":" in s for s in resolved_scopes)


# ===========================================================================
# Test 3 — permission_granted is permit-only
# ===========================================================================


class TestPermissionGrantedPermitOnly:
    def _permissions_module(self) -> ModuleType:
        return _load_module(_AUTHORIZER_PERMISSIONS, "authorizer_permissions_permit_only")

    def test_returns_bool_never_raises_on_arbitrary_scopes(self):
        """``permission_granted`` returns True/False for any scope set — it never
        raises, and there is no deny-effect branch that could short-circuit."""
        mod = self._permissions_module()
        granted = {"assets:read", "collections:*", "*:list"}
        # A satisfied requirement...
        assert mod.permission_granted(granted, "assets:read") is True
        # ...and an unsatisfied one — both return a bool, neither raises.
        assert mod.permission_granted(granted, "pipelines:delete") is False

    def test_only_the_scope_key_matters_no_effect_boolean_consulted(self):
        """The matcher operates purely on scope *strings*. A deny effect is a
        concept of the PermissionSet data model, never of the edge check: the
        same set of scope strings yields the same decision regardless of any
        (nonexistent, at this layer) effect boolean.
        """
        mod = self._permissions_module()
        # Passing the permissions as a plain set of strings is the only supported
        # shape — the function signature takes an iterable of strings, so a
        # scope→bool map's *values* are structurally inaccessible to it.
        scopes = ["assets:read", "assets:delete"]
        assert mod.permission_granted(scopes, "assets:delete") is True
        assert mod.permission_granted(scopes, "assets:update") is False

    def test_source_has_no_deny_effect_logic(self):
        """Structural lock: the ``permission_granted`` body never references a
        deny/False effect. It matches on resource/action strings only."""
        source = _AUTHORIZER_PERMISSIONS.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(_AUTHORIZER_PERMISSIONS))
        func = next(
            (
                n
                for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == "permission_granted"
            ),
            None,
        )
        assert func is not None
        body_src = (ast.get_source_segment(source, func) or "").lower()
        # No deny / effect vocabulary in the matcher.
        for forbidden in ("deny", "forbid", "effect", "false-effect"):
            assert forbidden not in body_src, (
                f"permission_granted must be permit-only; found {forbidden!r} in its body"
            )
