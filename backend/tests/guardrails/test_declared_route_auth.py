"""Guardrails for declared route authorization (RouteAuthSpec).

Locks the three contracts that make
route-declared Cedar resources safe on a STRICT policy store:

1. **Schema sync** — every ``RouteAuthSpec.resource_entity`` names a Cedar entity
   type declared in the infra schema, and every ``cedar_action`` is a declared
   action whose ``appliesTo`` includes that entity. (The ``entity-views`` incident
   showed a STRICT store turns an undeclared type into a blanket fail-closed 403;
   this makes that a test failure instead.)
2. **Declaration integrity** — every declared route exists in ROUTE_PERMISSIONS,
   its pattern has enough wildcards to bind ``resource_param``, and
   ``get_route_auth`` binds the right path segment.
3. **Upload carve-out** — the 'upload' action is granted by NO broad permit: the
   tenant-member permit carves it out, and only the allow-list-guarded
   UploadTargetAccessPolicy (plus the admin permit) can grant it. Without the
   carve-out, per-target upload grants are unenforceable.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
AUTHORIZER_DIR = REPO_ROOT / "backend" / "src" / "auth" / "custom_authorizer"
STACK_PATH = REPO_ROOT / "infra" / "stacks" / "authorization_stack.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader, f"could not load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _route_permissions():
    return _load_module("_guardrail_route_permissions", AUTHORIZER_DIR / "route_permissions.py")


def _stack_source() -> str:
    return STACK_PATH.read_text(encoding="utf-8")


def _schema_dict() -> dict:
    """Extract the Cedar schema dict from the stack source.

    The schema is an inline Python literal (``schema = { ... }``) in
    ``_create_policy_store``. Parse it by slicing the balanced braces and
    evaluating the literal with ``eval`` on a restricted namespace — the same
    trick the composition guardrail uses regex for, but structured so we can
    check ``appliesTo`` relationships, not just type names.
    """
    src = _stack_source()
    start = src.index("schema = {") + len("schema = ")
    depth = 0
    end = start
    for i in range(start, len(src)):
        ch = src[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    literal = src[start:end]
    # The literal is plain dict/str/bool syntax (True/False); eval with no builtins.
    schema = eval(literal, {"__builtins__": {}}, {})  # noqa: S307 — trusted repo source
    assert isinstance(schema, dict) and "MediaLake" in schema
    return schema["MediaLake"]


class TestDeclaredSpecsMatchSchema:
    def test_every_declared_entity_type_is_in_the_schema(self):
        rp = _route_permissions()
        schema = _schema_dict()
        declared_types = set(schema["entityTypes"].keys())
        for key, spec in rp.ROUTE_AUTH_SPECS.items():
            assert spec.resource_entity in declared_types, (
                f"route {key} declares Cedar entity {spec.resource_entity!r}, which is "
                f"not in the STRICT schema — AVP would reject it (fail-closed 403). "
                f"Declared: {sorted(declared_types)}"
            )

    def test_every_declared_action_applies_to_its_entity(self):
        rp = _route_permissions()
        schema = _schema_dict()
        actions = schema["actions"]
        for key, spec in rp.ROUTE_AUTH_SPECS.items():
            if spec.cedar_action is None:
                continue
            assert spec.cedar_action in actions, (
                f"route {key} declares cedar_action {spec.cedar_action!r}, which is "
                f"not a schema action"
            )
            applies = actions[spec.cedar_action]["appliesTo"]["resourceTypes"]
            assert f"MediaLake::{spec.resource_entity}" in applies, (
                f"route {key}: action {spec.cedar_action!r} does not apply to "
                f"MediaLake::{spec.resource_entity} (appliesTo: {applies})"
            )


class TestDeclarationIntegrity:
    def test_every_declared_route_exists_in_route_permissions(self):
        rp = _route_permissions()
        for key in rp.ROUTE_AUTH_SPECS:
            assert key in rp.ROUTE_PERMISSIONS, (
                f"ROUTE_AUTH_SPECS key {key} has no ROUTE_PERMISSIONS entry — a "
                f"declaration for a route that cannot match is dead (or worse, "
                f"masks a missing Tier-1 capability)"
            )

    def test_resource_param_is_bindable(self):
        rp = _route_permissions()
        for (method, pattern), spec in rp.ROUTE_AUTH_SPECS.items():
            if spec.resource_param is None:
                # Binds ``*`` (a capability-level decision); nothing to bind.
                continue
            wildcards = pattern.split("/").count("*")
            assert spec.resource_param < wildcards, (
                f"route ({method}, {pattern}) declares resource_param="
                f"{spec.resource_param} but the pattern has only {wildcards} wildcards"
            )

    def test_get_route_auth_binds_the_declared_segment(self):
        rp = _route_permissions()
        result = rp.get_route_auth("POST", "uploads/connectors/c-123/presigned-url")
        assert result is not None
        spec, resource_id = result
        assert spec.resource_entity == "Connector"
        assert resource_id == "c-123"
        assert spec.cedar_action == "upload"

        result = rp.get_route_auth("POST", "uploads/aliases/a-9/presigned-url")
        assert result is not None
        spec, resource_id = result
        assert spec.resource_entity == "UploadAlias"
        assert resource_id == "a-9"

    def test_undeclared_routes_return_none(self):
        rp = _route_permissions()
        assert rp.get_route_auth("POST", "uploads/presigned-url") is None
        assert rp.get_route_auth("GET", "assets/a-1") is None
        assert rp.get_route_auth("GET", "does/not/exist") is None

    def test_get_required_permission_unchanged_for_declared_routes(self):
        """Tier-1 capability lookup is unaffected by a declaration."""
        rp = _route_permissions()
        assert (
            rp.get_required_permission("POST", "uploads/connectors/c-1/presigned-url")
            == "uploads:create"
        )
        # And the legacy body-addressed routes keep working.
        assert rp.get_required_permission("POST", "uploads/complete") == "uploads:create"


class TestUploadCarveOut:
    """The 'upload' action must be deny-by-default: no broad permit grants it."""

    def _policies(self) -> list[str]:
        src = _stack_source()
        # Every Cedar statement literal in the stack is a triple-quoted block
        # starting with permit( or forbid(.
        return re.findall(r'"""\s*\n((?:permit|forbid)\(.*?)"""', src, re.S)

    def test_tenant_member_permit_carves_out_upload(self):
        statements = self._policies()
        broad = [
            s
            for s in statements
            if s.startswith("permit(principal, action, resource)")
            and "principal.tenant_id == resource.tenant_id" in s
            and "owner" not in s
            and "shared_with" not in s
            and "user_id" not in s
        ]
        assert broad, "TenantMemberGeneralAccessPolicy not found"
        for statement in broad:
            assert 'MediaLake::Action::"upload"' in statement and "unless" in statement, (
                "TenantMemberGeneralAccessPolicy must carve out the 'upload' action "
                "(unless clause) — without it, per-target upload grants are "
                "unenforceable (any in-tenant member could upload anywhere)"
            )

    def test_only_the_allowlist_policy_grants_upload_by_action(self):
        statements = self._policies()
        # Action-SCOPED in the policy head (permit(principal, action == ..."upload").
        # The carve-out's `unless` clause also mentions the action string, so match
        # the head, not the whole statement.
        granting = [
            s
            for s in statements
            if s.startswith('permit(principal, action == MediaLake::Action::"upload"')
        ]
        assert len(granting) == 1, (
            f"expected exactly ONE permit scoped to the upload action "
            f"(UploadTargetAccessPolicy), found {len(granting)}"
        )
        assert "upload_allowed_users" in granting[0]
        assert "upload_allowed_teams" in granting[0]

    def test_the_upload_policy_honours_the_three_access_modes(self):
        """open: anyone in the tenant (uploads:create is checked at the edge);
        restricted: allow-lists only; closed: no clause permits it."""
        (policy,) = [
            s
            for s in self._policies()
            if s.startswith('permit(principal, action == MediaLake::Action::"upload"')
        ]
        assert "resource has upload_access" in policy
        assert 'resource.upload_access == "open"' in policy
        assert 'resource.upload_access == "restricted"' in policy
        # Closed is the absence of a permit: no clause may name it.
        assert '"closed"' not in policy
        # The allow-lists only ever apply inside the restricted branch.
        restricted_at = policy.index('resource.upload_access == "restricted"')
        assert policy.index("upload_allowed_users") > restricted_at
        assert policy.index("upload_allowed_teams") > restricted_at

    def test_platform_operators_do_not_bypass_a_closed_target(self):
        """Closed means nobody: the operator permit carves upload out."""
        (operator,) = [s for s in self._policies() if "platform_operator" in s]
        unless = operator[operator.index("unless") :]
        assert 'action == MediaLake::Action::"upload"' in unless

    def test_schema_declares_the_upload_action_and_targets(self):
        schema = _schema_dict()
        assert "upload" in schema["actions"]
        applies = schema["actions"]["upload"]["appliesTo"]["resourceTypes"]
        assert set(applies) == {"MediaLake::Connector", "MediaLake::UploadAlias"}
        for entity in ("Connector", "UploadAlias"):
            attrs = schema["entityTypes"][entity]["shape"]["attributes"]
            assert "upload_allowed_users" in attrs and "upload_allowed_teams" in attrs
            assert attrs["upload_access"] == {"type": "String", "required": False}
            assert attrs["tenant_id"]["required"] is True

    def test_schema_is_json_serializable(self):
        """The stack json.dumps() the schema; a non-literal would break synth."""
        json.dumps(_schema_dict())


class TestSelfProfileRoutesMatchSchema:
    """Every route the authorizer sends to Cedar as the caller's UserProfile must ask
    for an action the STRICT schema allows on UserProfile.

    The declared-route checks above cover only ROUTE_AUTH_SPECS. Self-profile routes
    take the inferred path, and nothing checked them: every /me POST/DELETE, the
    notification dismiss/retry routes and invitation acceptance were mapped to
    ``create``/``delete``, which the schema does not declare for UserProfile, so AVP
    rejected the request and the authorizer denied it.
    """

    def _self_profile_routes(self):
        rp = _route_permissions()
        return [
            (method, pattern)
            for (method, pattern) in rp.ROUTE_PERMISSIONS
            if rp.is_self_profile_route(method, pattern.replace("*", "x"))
        ]

    def test_self_profile_route_families_are_all_classified(self):
        rp = _route_permissions()
        assert rp.is_self_profile_route("POST", "me/favorites")
        assert rp.is_self_profile_route("DELETE", "me/search/history/h-1")
        assert rp.is_self_profile_route("POST", "invitations/accept")
        assert rp.is_self_profile_route("DELETE", "notifications/n-1")
        # A notification route with a capability is NOT the caller's own state.
        assert not rp.is_self_profile_route("POST", "notifications/send")
        assert not rp.is_self_profile_route("GET", "assets/a-1")

    def test_every_self_profile_route_uses_an_action_userprofile_allows(self):
        rp = _route_permissions()
        actions = _schema_dict()["actions"]
        allowed = {
            name
            for name, spec in actions.items()
            if "MediaLake::UserProfile" in spec["appliesTo"]["resourceTypes"]
        }
        routes = self._self_profile_routes()
        assert len(routes) >= 30, routes  # every /me route, plus notifications + invitations
        bad = [
            (method, pattern, rp.self_profile_action(method))
            for method, pattern in routes
            if rp.self_profile_action(method) not in allowed
        ]
        assert not bad, f"actions not declared for MediaLake::UserProfile ({allowed}): {bad}"

    def test_reads_stay_reads(self):
        rp = _route_permissions()
        assert rp.self_profile_action("GET") == "read"
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            assert rp.self_profile_action(method) == "update"
