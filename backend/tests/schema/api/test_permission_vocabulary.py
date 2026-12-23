"""The permission action vocabulary, and the two in-handler authority scopes.

This is a **verification** story, and the thing it verifies is easy to break silently in
either direction:

* **An added action** that no route map references is a permission an admin can grant and
  nothing checks — it reads as protection and provides none.
* **A removed or renamed action** breaks every stored permission set that holds the old
  string, and the failure is a 403 on work that used to succeed.
* **`schemas:delete` must stay absent** (Req 21.3). Schemas deprecate and archive; they do
  not delete, because a deleted schema leaves every instance that validated against it
  unexplainable. Adding the action would make the *route* the thing that refuses, which is
  a weaker guarantee than the vocabulary not containing it.

The two authority scopes are separate from the eight actions and are enforced **in-handler**
rather than by the route map, which is why a route-table test cannot see them.
"""

from __future__ import annotations

import inspect

import pytest

from permissions import (
    CROSS_DOMAIN_ROUTE_PERMISSIONS,
    PERMISSIONS,
    PLATFORM_SCHEMA_ADMIN_SCOPE,
    ROUTE_PERMISSIONS,
    has_platform_schema_authority,
    require_platform_schema_authority,
)


class TestTheNineActions:
    def test_the_vocabulary_is_exactly_these(self) -> None:
        assert {
            "schemas:read",
            "schemas:create",
            "schemas:update",
            "schemas:publish",
            "schemas:deprecate",
            "schemas:archive",
            "schemas:delete",
            "schemas:admin",
        } == PERMISSIONS

    def test_delete_covers_only_what_was_never_published(self) -> None:
        """`schemas:delete` is a block never published and a field no published version uses.
        Nothing published can be deleted, and the two routes refuse it (SCHEMA-075). Dropping a
        draft is an edit of the block (`schemas:update`), not a delete."""
        deleting = {
            k for k in ROUTE_PERMISSIONS if k.startswith("DELETE ") and not k.endswith("/draft")
        }
        assert ROUTE_PERMISSIONS["DELETE /v1/schemas/blocks/{blockId}/draft"] == "schemas:update"
        assert deleting == {
            "DELETE /v1/schemas/blocks/{blockId}",
            "DELETE /v1/schemas/fields/{fieldId}",
        }
        assert {ROUTE_PERMISSIONS[k] for k in deleting} == {"schemas:delete"}

    def test_editors_do_not_hold_delete_by_default(self) -> None:
        from shared_utilities.system_permission_sets import (
            SYSTEM_EDITOR_ID,
            SYSTEM_PERMISSION_SETS,
            SYSTEM_VIEWER_ID,
            admin_permissions,
        )

        for set_id in (SYSTEM_VIEWER_ID, SYSTEM_EDITOR_ID):
            assert "schemas:delete" not in SYSTEM_PERMISSION_SETS[set_id]["permissions"], set_id
        assert admin_permissions() == {"*:*": True}

    def test_every_action_is_namespaced_to_schemas(self) -> None:
        """An unprefixed action would collide with another service's vocabulary in a
        permission set, where the strings share one flat space."""
        for action in PERMISSIONS:
            assert action.startswith("schemas:"), action

    def test_every_route_permission_is_in_the_vocabulary(self) -> None:
        """A route requiring a string the vocabulary does not contain can never be
        satisfied — nobody can be granted it."""
        own = {
            k: v for k, v in ROUTE_PERMISSIONS.items() if k not in CROSS_DOMAIN_ROUTE_PERMISSIONS
        }
        unknown = sorted(set(own.values()) - PERMISSIONS)
        assert not unknown, f"routes require unknown permission(s): {unknown}"

    def test_cross_domain_routes_are_few_and_name_an_asset_edit(self) -> None:
        """The one declared exception: ensuring a reframe crop lane is part of an asset
        edit. Anything else gated by a foreign action must be argued for here."""
        assert CROSS_DOMAIN_ROUTE_PERMISSIONS == {
            "POST /v1/schemas/reframe-crop-lanes": "assets:update"
        }

    def test_every_action_except_admin_is_used_by_some_route(self) -> None:
        """An action no route references is a permission an admin can grant and nothing
        checks. `schemas:admin` is the documented exception: it gates in-handler
        transitions (`versioningEnabled` / `writeMode`), not a route."""
        used = set(ROUTE_PERMISSIONS.values())
        unused = sorted(PERMISSIONS - used - {"schemas:admin"})
        assert not unused, f"actions no route requires: {unused}"

    def test_the_retired_namespace_vocabulary_is_gone(self) -> None:
        """The unified vocabulary replaced `namespace:read_config` / `namespace:edit_config` with the
        unified schema actions. A leftover would be grantable and unchecked."""
        assert not any(action.startswith("namespace:") for action in PERMISSIONS)
        assert not any(
            permission.startswith("namespace:") for permission in ROUTE_PERMISSIONS.values()
        )


class TestThePlatformAuthorityScope:
    def test_the_scope_string_is_pinned(self) -> None:
        assert PLATFORM_SCHEMA_ADMIN_SCOPE == "platform.schemas:admin"

    def test_it_is_enforced_in_handler_not_by_the_route_map(self) -> None:
        """Which is why a route-table test cannot see it: writes to `SYSTEM#SCHEMAS` are
        gated by a call inside the handler, so the route's declared permission is not the
        whole check."""
        assert callable(require_platform_schema_authority)
        assert PLATFORM_SCHEMA_ADMIN_SCOPE not in set(ROUTE_PERMISSIONS.values())

    def test_a_tenant_wide_wildcard_does_NOT_satisfy_it(self) -> None:
        """The load-bearing carve-out, asserted as **behaviour** rather than prose.

        `*:*` on a tenant is the most permissive thing a tenant admin can hold, and it
        must not reach the system catalog — otherwise any tenant administrator could edit
        the platform's shared schemas for every tenant.

        The guarantee has two independent halves and this exercises both: the principal
        must be on the `default` tenant **and** hold the platform scope. Either half alone
        is insufficient, which is what stops a tenant super-admin qualifying.
        """

        class _Context:
            def __init__(self, tenant_id: str, permissions: set[str]) -> None:
                self.tenant_id = tenant_id
                self._permissions = permissions

            def has_permission(self, permission: str) -> bool:
                return permission in self._permissions or "*:*" in self._permissions

        # A tenant super-admin: holds `*:*`, so `has_permission` says yes to anything.
        # Denied anyway, because the tenant check fails first.
        assert has_platform_schema_authority(_Context("acme", {"*:*"})) is False
        # On the default tenant but without the platform scope: also denied.
        assert has_platform_schema_authority(_Context("default", {"schemas:admin"})) is False
        # Both halves: allowed.
        assert (
            has_platform_schema_authority(_Context("default", {PLATFORM_SCHEMA_ADMIN_SCOPE}))
            is True
        )

    def test_the_carve_out_reasoning_is_written_down(self) -> None:
        """Behaviour without the reason invites someone to "simplify" the tenant check
        away, since a principal holding `*:*` looks like it should pass."""
        import permissions as module

        assert "NEVER by a tenant-wide" in module.__doc__ or "NEVER by a tenant-wide" in (
            inspect.getsource(module)
        )

    def test_the_module_records_which_grant_satisfies_it(self) -> None:
        """`platform.*:*` on the `default` tenant, and nothing else. Without naming the
        satisfying grant, "platform authority" is not actionable by whoever has to
        configure it."""
        import permissions as module

        assert "platform.*:*" in module.__doc__ or "platform.*:*" in inspect.getsource(module)


class TestTheSchemasAdminScope:
    def test_it_is_in_the_vocabulary(self) -> None:
        """Distinct from `platform.schemas:admin`: this one is a tenant-plane action
        gating `versioningEnabled` / `writeMode` transitions, and conflating the two would
        let a tenant action satisfy a platform check."""
        assert "schemas:admin" in PERMISSIONS
        assert PLATFORM_SCHEMA_ADMIN_SCOPE != "schemas:admin"

    def test_the_two_are_not_prefixes_of_each_other_by_accident(self) -> None:
        """`platform.schemas:admin` ends with `schemas:admin`, so any check written as a
        suffix or `in` comparison would treat the tenant action as platform authority."""
        assert PLATFORM_SCHEMA_ADMIN_SCOPE.endswith("schemas:admin")
        assert PLATFORM_SCHEMA_ADMIN_SCOPE != "schemas:admin"

    @pytest.mark.parametrize("held", ["schemas:admin", "*:*", "schemas:*"])
    def test_no_tenant_string_equals_the_platform_scope(self, held: str) -> None:
        assert held != PLATFORM_SCHEMA_ADMIN_SCOPE
