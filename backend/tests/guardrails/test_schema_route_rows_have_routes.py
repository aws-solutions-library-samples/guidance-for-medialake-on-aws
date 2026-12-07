"""Guardrail: every ``schemas…`` row in the edge authorizer table matches a declared route.

``test_route_table_covers_all_app_routes.py`` pins the forward direction (every route is
mapped) and deliberately skips the reverse, because wildcard rows legitimately cover many
concrete paths. For the schema service the reverse matters: the legacy schema model left
``GET``/``POST /schemas``, ``PUT``/``PATCH``/``DELETE /schemas/*`` and
``POST /schemas/update-availability`` rows behind after their routes were deleted, and a row
with no route is a grant nobody reviews.

A row matches a route when the methods are equal, the segment counts are equal, and every
segment either is ``*`` in the row, is a path parameter in the route, or is the same literal.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[2]
_AUTHORIZER_ROOT = _BACKEND / "src" / "auth" / "custom_authorizer"
if str(_AUTHORIZER_ROOT) not in sys.path:
    sys.path.insert(0, str(_AUTHORIZER_ROOT))

from route_permissions import ROUTE_PERMISSIONS  # noqa: E402

_SCHEMA_API = _BACKEND / "src" / "schema" / "api"
_ROUTE_DECORATOR = re.compile(r'@app\.(get|post|put|patch|delete)\(\s*"(/[^"]+)"')
_PARAM = re.compile(r"^<[^>]+>$")

#: Registered outside a decorator: ``register_health_route(path="/schemas/health")``.
_NON_DECORATOR_ROUTES = frozenset({("GET", "schemas/health")})


def _declared_routes() -> set[tuple[str, str]]:
    routes = set(_NON_DECORATOR_ROUTES)
    for path in _SCHEMA_API.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        for method, raw in _ROUTE_DECORATOR.findall(path.read_text(encoding="utf-8")):
            routes.add((method.upper(), raw.strip("/")))
    return routes


def _matches(row: tuple[str, str], route: tuple[str, str]) -> bool:
    row_method, row_path = row
    route_method, route_path = route
    if row_method != route_method:
        return False
    row_segments = row_path.split("/")
    route_segments = route_path.split("/")
    if len(row_segments) != len(route_segments):
        return False
    return all(
        r == "*" or _PARAM.match(d) or r == d
        for r, d in zip(row_segments, route_segments, strict=True)
    )


def test_the_schema_api_declares_routes():
    """A vacuous route scan would pass the real assertion for the wrong reason."""
    routes = _declared_routes()
    assert ("GET", "schemas/blocks") in routes
    assert len(routes) > 30


def test_every_schema_row_matches_a_declared_route():
    routes = _declared_routes()
    rows = [
        key for key in ROUTE_PERMISSIONS if key[1] == "schemas" or key[1].startswith("schemas/")
    ]
    assert rows, "no schemas rows found; the table moved"
    orphans = sorted(row for row in rows if not any(_matches(row, route) for route in routes))
    assert not orphans, (
        "route_permissions.py carries schemas rows that no schema route serves; delete them "
        f"(or declare the route): {orphans}"
    )


def test_the_deleted_legacy_rows_stay_deleted():
    for row in (
        ("GET", "schemas"),
        ("POST", "schemas"),
        ("POST", "schemas/update-availability"),
        ("PUT", "schemas/*"),
        ("PATCH", "schemas/*"),
        ("DELETE", "schemas/*"),
    ):
        assert row not in ROUTE_PERMISSIONS, row
