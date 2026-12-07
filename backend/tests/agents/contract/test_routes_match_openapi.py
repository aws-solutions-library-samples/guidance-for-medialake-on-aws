"""Every agents route is in docs/api/agents.yaml, and every agents API operation is served or planned.

``docs/api/agents.yaml`` is the normative agents API contract. A route the Lambda serves
that the file does not describe fails here, and so does an operation the file
describes that no route serves, unless it is in :data:`PLANNED` with the phase
that builds it. A path's ``<name>`` and ``{name}`` segments compare by position.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

_REPO = Path(__file__).resolve().parents[4]
_ROUTES = _REPO / "backend" / "src" / "agents" / "api" / "routes"
_OPENAPI = _REPO / "docs" / "api" / "agents.yaml"
_METHODS = {"get", "post", "put", "patch", "delete"}

#: The agents API operations no route serves yet, with the phase that builds them.
PLANNED: dict[tuple[str, str], str] = {
    **dict.fromkeys(
        (),
        "OAuth connections",
    ),
    **dict.fromkeys(
        (("POST", "/agents/actions/{}/outcome"),),
        "Steps 48-56: tenant policy, the actions list and UI actions",
    ),
}


def _norm(path: str) -> str:
    return re.sub(r"<[^>]+>|\{[^}]+\}", "{}", path)


def _routes() -> set[tuple[str, str]]:
    found = {("GET", "/agents/health")}  # register_health_route in handler.py
    for source in _ROUTES.glob("*.py"):
        for m in re.finditer(
            r'@app\.(get|post|put|patch|delete)\(\s*"([^"]+)"', source.read_text()
        ):
            found.add((m.group(1).upper(), _norm(m.group(2))))
    return found


def _operations() -> set[tuple[str, str]]:
    doc = yaml.safe_load(_OPENAPI.read_text())
    return {
        (method.upper(), _norm(path))
        for path, item in doc["paths"].items()
        for method in item
        if method in _METHODS
    }


def test_every_route_is_described():
    assert sorted(_routes() - _operations()) == []


def test_every_operation_is_served_or_planned():
    unserved = _operations() - _routes()
    assert sorted(unserved - set(PLANNED)) == []


def test_a_planned_operation_that_is_now_served_leaves_the_list():
    assert sorted(set(PLANNED) & _routes()) == []


def test_every_planned_operation_is_in_the_contract():
    assert sorted(set(PLANNED) - _operations()) == []
