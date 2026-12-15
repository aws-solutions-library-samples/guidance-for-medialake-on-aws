"""The authorizer's route table and the Collections routers must name the same routes.

A permission entry with no route is stale (it grants nothing and hides a removed surface); a
route with no entry is denied by the authorizer. The test reads the router decorators from the
route modules, so it needs no Lambda environment.
"""

from __future__ import annotations

import re
from pathlib import Path

from auth.custom_authorizer.route_permissions import ROUTE_PERMISSIONS

_ROUTES = Path(__file__).resolve().parents[2] / "src" / "collections" / "api" / "routes"
_DECORATOR = re.compile(
    r"""^@\w+\.(get|post|put|patch|delete)\(\s*["']([^"']+)["']""", re.MULTILINE
)
_ROOTS = ("collections", "collection-types")
#: Registered by ``register_health_route``, not by a decorator in the route modules.
_HEALTH = {("GET", "collections/health")}


def _router_routes() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set(_HEALTH)
    for module in sorted(_ROUTES.glob("*.py")):
        for method, path in _DECORATOR.findall(module.read_text()):
            found.add((method.upper(), re.sub(r"<[^>/]+>", "*", path.strip("/"))))
    return found


def _table_routes() -> set[tuple[str, str]]:
    return {(method, path) for method, path in ROUTE_PERMISSIONS if path.split("/")[0] in _ROOTS}


def test_the_decorators_were_found():
    assert len(_router_routes()) > 30


def test_every_permission_entry_matches_a_router_route():
    stale = sorted(_table_routes() - _router_routes())
    assert not stale, f"route_permissions.py entries without a Collections route: {stale}"


def test_every_router_route_has_a_permission_entry():
    missing = sorted(_router_routes() - _table_routes())
    assert not missing, f"Collections routes without a route_permissions.py entry: {missing}"
