"""Every route the Models Service router serves must be mapped at the edge authorizer.

An unmapped route is denied (fail closed), so a route added to ``router.ts`` without
a ``route_permissions.py`` entry answers 403 for every caller, admins included.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_AUTHORIZER_ROOT = str(_ROOT / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

from route_permissions import get_required_permission  # noqa: E402

_ROUTER = _ROOT / "src" / "models" / "api" / "router.ts"
_ROUTE = re.compile(r"route\('(GET|POST|PUT|PATCH|DELETE)',\s*'([^']*)'")


def _router_routes() -> list[tuple[str, str]]:
    found = _ROUTE.findall(_ROUTER.read_text())
    return sorted({(m, p) for m, p in found})


def test_router_routes_are_found() -> None:
    assert ("POST", "/upscale") in _router_routes()


@pytest.mark.parametrize(("method", "path"), _router_routes())
def test_router_route_has_an_authorizer_mapping(method: str, path: str) -> None:
    concrete = re.sub(r"\{[^}]+\}", "01JC0000000000000000000001", path).strip("/")
    resource = f"models/{concrete}" if concrete else "models"
    assert get_required_permission(method, resource), f"{method} {resource} is unmapped"
