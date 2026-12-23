"""The readiness route agrees with its OpenAPI entry, the authorizer table and the handler.

Three encodings of one fact: ``docs/api/indexes.yaml`` declares the path and its permission,
the authorizer maps the wildcard route to a permission, and the handler registers the route. A
disagreement fails closed (a 403 on a working endpoint), so they are compared here.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

_REPO = Path(__file__).resolve().parents[4]
_SPEC = (_REPO / "docs/api/indexes.yaml").read_text(encoding="utf-8")
# Loaded by file path: the authorizer directory holds modules named like this domain's own
# (``handler``, ``models``), so putting it on ``sys.path`` would shadow them.
_table = importlib.util.spec_from_file_location(
    "authorizer_route_permissions",
    _REPO / "backend/src/auth/custom_authorizer/route_permissions.py",
)
assert _table is not None and _table.loader is not None
_permissions = importlib.util.module_from_spec(_table)
_table.loader.exec_module(_permissions)
get_required_permission = _permissions.get_required_permission

_PATH = "/v1/indexes/content-indexes/{family}/paths"


def test_the_spec_declares_the_route_and_the_authorizer_grants_the_same_permission() -> None:
    assert f"  {_PATH}:" in _SPEC
    declared = re.search(r"x-required-permission:\s*(\S+)", _SPEC)
    assert declared is not None
    assert get_required_permission("GET", "indexes/content-indexes/assets/paths") == declared[1]


def test_the_handler_registers_the_route() -> None:
    import api.routes.get_content_index_paths  # noqa: F401
    from handler import app

    resolved = app._static_routes + app._dynamic_routes
    assert any("content-indexes" in str(route.rule.pattern) for route in resolved)


def test_the_spec_and_the_handler_agree_on_the_families() -> None:
    from api.routes import get_content_index_paths as route

    assert [f.value for f in route._NAMESPACED] == ["assets", "entities"]
    assert "enum: [assets, entities]" in _SPEC
