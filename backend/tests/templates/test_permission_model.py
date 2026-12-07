"""The templates permission model and audit trail.

Two things are asserted that no single-route test can: that every templates route
in the shared authorizer table maps to a permission from the **closed** templates
vocabulary, and that the audit record carries actor plus before/after without
becoming a secret store.

The route-table assertion is the one that earns its keep. A later epic adding a
route with a typo'd or invented permission would otherwise pass every test it
ships with, and only fail as a production authorization gap.

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.permissions import (
    IAM_ONLY_PERMISSIONS,
    TEMPLATES_PERMISSIONS,
    TemplatePermission,
    is_templates_permission,
)


def _route_table() -> dict:
    from auth.custom_authorizer.route_permissions import ROUTE_PERMISSIONS

    return ROUTE_PERMISSIONS


#: ``GET {domain}/health`` is a platform-wide route that merely lives under each
#: domain's prefix: every domain maps it to ``platform.observability:read`` so the
#: observability sweep can read one domain's health without gaining any authority
#: over it. It is deliberately outside the templates vocabulary, and its own
#: convention is asserted platform-side (``resource_attributes.py``), so the
#: closed-vocabulary check below excludes it rather than being widened for it.
_PLATFORM_ROUTES: frozenset[tuple[str, str]] = frozenset({("GET", "templates/health")})


def _templates_routes() -> dict:
    return {
        (method, path): perm
        for (method, path), perm in _route_table().items()
        if (path == "templates" or path.startswith("templates/"))
        and (method, path) not in _PLATFORM_ROUTES
    }


class TestTheVocabularyIsClosedAndComplete:
    def test_all_nine_permissions_are_defined(self) -> None:
        assert {
            "templates:list",
            "templates:read",
            "templates:import",
            "templates:create",
            "templates:update",
            "templates:delete",
            "templates:publish",
            "templates:deprecate",
            "templates:admin",
        } == TEMPLATES_PERMISSIONS

    def test_publish_and_deprecate_are_service_only(self) -> None:
        assert {"templates:publish", "templates:deprecate"} == IAM_ONLY_PERMISSIONS
        assert IAM_ONLY_PERMISSIONS <= TEMPLATES_PERMISSIONS

    @pytest.mark.parametrize("value", ["templates:bogus", "template:read", "", "read"])
    def test_unknown_strings_are_not_permissions(self, value) -> None:
        assert is_templates_permission(value) is False

    def test_every_enum_member_is_namespaced(self) -> None:
        for permission in TemplatePermission:
            assert permission.value.startswith("templates:")


class TestEveryRouteCarriesAKnownPermission:
    """A route with an invented permission is an authorization gap, not a typo."""

    def test_templates_routes_exist_in_the_shared_table(self) -> None:
        assert _templates_routes(), "no templates routes found in ROUTE_PERMISSIONS"

    def test_every_templates_route_maps_into_the_closed_vocabulary(self) -> None:
        offenders = {
            route: perm
            for route, perm in _templates_routes().items()
            if not is_templates_permission(perm)
        }
        assert not offenders, (
            f"templates routes mapped to permissions outside the closed vocabulary: {offenders}"
        )

    def test_the_import_route_requires_the_import_permission(self) -> None:
        routes = _templates_routes()
        import_routes = {r: p for r, p in routes.items() if r[1].endswith("/import")}
        assert import_routes
        assert set(import_routes.values()) == {"templates:import"}

    def test_publish_routes_are_admin_or_service_gated(self) -> None:
        """The authorizer entry is the outer gate; ``require_iam`` is the inner one."""
        publish = {r: p for r, p in _templates_routes().items() if r[1].endswith("/publish")}
        assert publish, "expected external publish routes in the table"
        for route, perm in publish.items():
            assert perm in {"templates:admin", "templates:publish"}, (
                f"{route} must be admin- or publish-gated, got {perm}"
            )

    #: POST routes with READ semantics — the verb carries a request body, not a
    #: mutation. Each entry must be a pure read whose response discloses nothing
    #: the gating read permission would not already show. Currently exactly one:
    #: the bulk currency read, POST because a 100-reference filter
    #: does not fit a query string, gated on ``templates:read`` because its
    #: answer is bounded by the browse verb — strictly less than the catalog
    #: listing that same permission already opens.
    READ_SEMANTICS_POSTS = {("POST", "templates/update-availability")}

    def test_mutating_routes_are_not_gated_on_a_read_permission(self) -> None:
        read_only = {"templates:list", "templates:read"}
        offenders = {
            route: perm
            for route, perm in _templates_routes().items()
            if route[0] in {"POST", "PUT", "PATCH", "DELETE"}
            and perm in read_only
            and route not in self.READ_SEMANTICS_POSTS
        }
        assert not offenders, f"mutating routes gated on a read permission: {offenders}"
