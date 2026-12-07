"""Guardrail: every Models Service route is mapped in the edge authorizer table.

``test_route_table_covers_all_app_routes.py`` pins this same invariant for the
Python services by enumerating ``@app.<method>`` decorators. The Models Service is
**TypeScript** — its routes are declared as ``route('POST', '/invoke', handler)``
in ``backend/src/models/api/router.ts`` — so that scan cannot see them, and
``route_permissions.py`` says as much in a comment above the models block.

The consequence is not theoretical. An unmapped route resolves to the
``"NOT_FOUND"`` sentinel and is DENIED fail-closed, so a new Models Service route
ships as a dead 403 surface that every unit test passes straight through:

* the first time it happened, the whole of Settings → AI Models was 403 for
  everyone including platform admins (recorded in ``route_permissions.py``),
* the second time, ``POST /models/transcribe`` shipped unmapped and the first
  live transcription run failed at its submit step with a bare "Access denied"
  — after a full six-stack deploy, from code whose own tests were green.

This test enumerates the TypeScript route table and asserts the authorizer
resolves every entry, so the third time fails here instead.

Path translation: the router strips a ``/models`` (or ``/v1/models``) prefix
before matching, so ``route('GET', '/jobs/{jobId}')`` is reached as
``models/jobs/{id}`` and keyed in the authorizer as ``models/jobs/*``.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

# The custom-authorizer bundle uses bare imports and cannot import the shared
# layer, so add the bundle root to sys.path to load the live table (mirrors
# test_route_table_covers_all_app_routes.py).
_REPO_ROOT = Path(__file__).resolve().parents[2]
_AUTHORIZER_ROOT = _REPO_ROOT / "src" / "auth" / "custom_authorizer"
if str(_AUTHORIZER_ROOT) not in sys.path:
    sys.path.insert(0, str(_AUTHORIZER_ROOT))

from route_permissions import get_required_permission  # noqa: E402

_ROUTER_TS = _REPO_ROOT / "src" / "models" / "api" / "router.ts"
_API_STACK_PY = _REPO_ROOT.parent / "infra" / "stacks" / "api_stack.py"

#: ``route('POST', '/invoke', invoke),`` — method and path only; the handler
#: identifier is irrelevant here.
_ROUTE_CALL = re.compile(
    r"""route\(\s*['"](?P<method>GET|POST|PUT|PATCH|DELETE)['"]\s*,\s*['"](?P<path>[^'"]*)['"]""",
)


def _declared_routes() -> list[tuple[str, str]]:
    """Every (method, authorizer-path) the TypeScript router declares."""
    assert _ROUTER_TS.is_file(), f"models router not found at {_ROUTER_TS}"
    source = _ROUTER_TS.read_text(encoding="utf-8")

    routes: list[tuple[str, str]] = []
    for match in _ROUTE_CALL.finditer(source):
        method = match.group("method")
        raw = match.group("path").strip("/")
        # A path parameter is a wildcard segment to the authorizer.
        normalized = re.sub(r"\{[^}]+\}", "*", raw)
        # The router matches AFTER stripping the /models prefix, so the authorizer
        # sees it re-attached. The root route ('/') is just `models`.
        path = f"models/{normalized}" if normalized else "models"
        routes.append((method, path))
    return routes


def test_the_router_was_actually_parsed():
    """A regex that silently matches nothing would make this whole file vacuous."""
    routes = _declared_routes()
    assert len(routes) >= 20, f"only parsed {len(routes)} routes — did the route() form change?"
    # Two anchors: one long-standing route and one that this guardrail was written for.
    assert ("POST", "models/invoke") in routes
    assert ("GET", "models/jobs/*") in routes


def test_every_models_route_resolves_to_a_permission():
    unmapped = [
        f"{method} /{path}"
        for method, path in _declared_routes()
        if get_required_permission(method, path) == "NOT_FOUND"
    ]
    assert not unmapped, (
        "Models Service route(s) missing from ROUTE_PERMISSIONS — each is a "
        "fail-closed 403 for every caller, including platform admins:\n  "
        + "\n  ".join(sorted(unmapped))
        + "\n\nAdd them to the models block in "
        "backend/src/auth/custom_authorizer/route_permissions.py."
    )


def _service_allowed_actions(service: str) -> set[str]:
    """The ``allowedActions`` a service identity carries in ``api_stack.py``.

    Parsed as Python via :mod:`ast` rather than by slicing the source text. The
    obvious ``split('"pipeline-node": [', 1)[1].split(']', 1)[0]`` is what this
    replaces, and it was silently wrong: the block's own comments contain a
    ``]`` — ``"Access denied [FORBIDDEN]"`` — so the slice ended two thirds of the
    way in and reported ``models:invoke`` missing while it sat right there in the
    list. A guardrail that fails on a bracket inside a comment teaches the reader
    to distrust it, which is worse than not having it.
    """
    tree = ast.parse(_API_STACK_PY.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=False):
            if isinstance(key, ast.Constant) and key.value == service:
                assert isinstance(value, ast.List), (
                    f"{service!r} in api_stack.py is not a list literal any more; "
                    "this guardrail needs updating to match its new shape."
                )
                return {
                    element.value
                    for element in value.elts
                    if isinstance(element, ast.Constant) and isinstance(element.value, str)
                }
    raise AssertionError(f"{service!r} service identity block not found in {_API_STACK_PY}")


def test_the_service_identity_block_was_actually_parsed():
    """Guard the AST parse, so the capability assertions cannot pass vacuously."""
    granted = _service_allowed_actions("pipeline-node")
    assert len(granted) >= 10, f"only parsed {len(granted)} actions — did the block move?"
    # An anchor unrelated to the transcription routes below: if this disappears,
    # the parse is wrong rather than the grant genuinely removed.
    assert "assets:create" in granted


def test_the_transcription_routes_use_the_capabilities_the_node_holds():
    """The pipeline-node service identity must actually carry what these demand.

    ``transcribe-submit`` and ``transcribe-audio`` 1.3.0 reach these routes as the
    ``pipeline-node`` service caller, whose ``allowedActions`` are declared in
    ``infra/stacks/api_stack.py``. Mapping the submit to something outside that
    list (``models:create``, say) would 403 just as thoroughly as leaving it
    unmapped, and just as invisibly.

    The routes are now the generic ones: batch transcription was folded into
    ``POST /models/invoke`` with ``?async=true`` and is read back from
    ``GET /models/jobs/{jobId}``, so the dedicated ``models/transcribe`` pair no
    longer exists to be mapped.
    """
    assert get_required_permission("POST", "models/invoke") == "models:invoke"
    assert get_required_permission("GET", "models/jobs/abc123") == "models:read"

    granted = _service_allowed_actions("pipeline-node")
    assert "models:invoke" in granted
    assert "models:read" in granted
