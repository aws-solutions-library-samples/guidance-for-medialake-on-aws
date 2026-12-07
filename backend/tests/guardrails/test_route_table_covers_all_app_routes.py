"""Guardrail: every backend API route is mapped in the edge authorizer table.

The custom authorizer resolves each request against
``route_permissions.ROUTE_PERMISSIONS``; a route that is ABSENT resolves to the
``"NOT_FOUND"`` sentinel and is DENIED fail-closed. That is correct
for a genuinely unknown path, but it silently breaks any REAL route the table
forgot — which is exactly how ~135 sub-resource/action routes (large parts of
Assets, Pipelines, Schemas, Connectors, Notifications, Uploads, Teams) ended up
returning 403 for everyone, including a platform admin, until the 2026-07-11
authorization audit mapped them.

This test pins COMPLETENESS: it enumerates every ``@app.<method>("/path")``
route declared across ``backend/src`` and asserts the route table resolves each
to a capability or a deliberate ``None`` (never ``NOT_FOUND``). A newly added
endpoint that isn't mapped fails the build here instead of shipping a dead 403
surface. The reverse direction (no STALE table entries) is intentionally NOT
asserted — wildcard patterns legitimately cover many concrete paths.

Complements ``test_permissionless_routes_allowlist.py`` (which locks the set of
``None`` routes) and ``test_no_allow_by_default_authz.py`` (fail-closed default).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# The custom-authorizer bundle uses bare imports and cannot import the shared
# layer, so add the bundle root to sys.path to load the live table (mirrors
# test_permissionless_routes_allowlist.py).
_REPO_ROOT = Path(__file__).resolve().parents[2]
_AUTHORIZER_ROOT = _REPO_ROOT / "src" / "auth" / "custom_authorizer"
if str(_AUTHORIZER_ROOT) not in sys.path:
    sys.path.insert(0, str(_AUTHORIZER_ROOT))

from route_permissions import get_required_permission  # noqa: E402

_BACKEND_SRC = _REPO_ROOT / "src"

# The reference/template Lambda under ``_examples`` is not a deployed API surface
# and is intentionally not routed through the edge authorizer.
_EXCLUDED_NOUNS = frozenset({"example"})

# ``/internal/*`` routes are wired ``AWS_IAM`` at API Gateway with a resource
# policy pinning invoke to a specific service execution role (SigV4-only) and
# never pass through the JWT custom authorizer. For a tenant token, resolving
# to NOT_FOUND → fail-closed DENY is the DESIGNED behavior, not a missing
# mapping — mapping them (even to ``None``) would OPEN an IAM boundary to JWT
# callers. See assets/api/routes/internal_migrate_batch.py.
#
# ``/password-reset/*`` (backend/src/auth/password_reset) is public by design: the
# caller cannot sign in. API Gateway wires those two POSTs with no authorizer
# (pinned by infra/tests/stacks/test_auth_api_service_stack_password_reset.py), so
# the custom authorizer never sees them; the Lambda itself requires CloudFront's
# origin header and answers every email the same way.
_EXCLUDED_PREFIXES = ("internal/", "password-reset/")

_ROUTE_DECORATOR = re.compile(
    r'@app\.(get|post|put|patch|delete)\(\s*"(/[^"]+)"',
)

# TypeScript services register routes with ``route('METHOD', '/relative/path')``
# where the path is RELATIVE to the service's gateway mount prefix (the router
# strips the ``/v1/<prefix>`` before matching). Map each such service dir to its
# mount prefix so the discovered routes match the edge table's absolute keys.
# (The Python @app services embed the full path, so they need no prefix.)
_TS_ROUTE = re.compile(r"route\(\s*'(GET|POST|PUT|PATCH|DELETE)'\s*,\s*'(/[^']*)'")
_TS_SERVICE_PREFIXES = {
    _BACKEND_SRC / "models": "models",
}


def _normalize(raw_path: str, prefix: str = "") -> str:
    """Strip slashes, prefix a mount noun, and turn <id>/{id} params into ``*``."""
    p = raw_path.strip("/")
    if prefix:
        p = f"{prefix}/{p}" if p else prefix
    return re.sub(r"[<{][^>}]+[>}]", "*", p)


def _discover_app_routes() -> set[tuple[str, str]]:
    """Enumerate every backend API route — Python ``@app`` AND TypeScript ``route()``.

    Path params (``<id>`` / ``{id}``) are normalized to the ``*`` single-segment
    wildcard the route table uses; the leading slash is stripped for the table's
    key shape. TS routes are prefixed with their service's gateway mount noun.
    """
    routes: set[tuple[str, str]] = set()

    # Python @app.<method>("/path") — full path embedded.
    for py in _BACKEND_SRC.rglob("*.py"):
        # Skip caches, tests, and any local virtualenv/site-packages living
        # in-tree (src/auth/custom_authorizer is its own uv package, so a
        # developer running its suite grows a .venv whose powertools
        # docstrings are full of @app.get("/todos") examples).
        if any(
            part in ("__pycache__", "tests", ".venv", "site-packages", "node_modules")
            for part in py.parts
        ):
            continue
        try:
            text = py.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for method, raw_path in _ROUTE_DECORATOR.findall(text):
            path = _normalize(raw_path)
            if path.split("/")[0] in _EXCLUDED_NOUNS:
                continue
            routes.add((method.upper(), path))

    # TypeScript route('METHOD', '/relative') — path relative to a mount prefix.
    for service_dir, prefix in _TS_SERVICE_PREFIXES.items():
        for ts in service_dir.rglob("*.ts"):
            if "node_modules" in ts.parts:
                continue
            try:
                text = ts.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for method, raw_path in _TS_ROUTE.findall(text):
                path = _normalize(raw_path, prefix)
                if path.split("/")[0] in _EXCLUDED_NOUNS:
                    continue
                routes.add((method.upper(), path))

    return routes


def test_every_app_route_is_mapped() -> None:
    """No declared backend route resolves to ``NOT_FOUND`` (fail-closed 403).

    Validates: the edge authorizer table covers the live API surface, so a real
    route can never silently 403 for want of a mapping.
    """
    routes = _discover_app_routes()
    assert routes, "discovered zero routes — the enumerator regexps are broken"

    unmapped = sorted(
        f"{method} {path}"
        for (method, path) in routes
        if not path.startswith(_EXCLUDED_PREFIXES)
        and get_required_permission(method, path) == "NOT_FOUND"
    )

    assert not unmapped, (
        f"{len(unmapped)} backend API route(s) are NOT mapped in "
        "ROUTE_PERMISSIONS and therefore resolve to NOT_FOUND → fail-closed DENY "
        "(403) for every caller, including a platform admin. Map each to its "
        "domain's capability (or an explicit reviewed None) in "
        "route_permissions.py:\n\n  " + "\n  ".join(unmapped)
    )


def test_enumerator_finds_a_known_python_route() -> None:
    """Test-of-the-test: the Python @app enumerator discovers real routes.

    Guards against a silently-passing completeness check (an empty enumerator set
    would make ``test_every_app_route_is_mapped`` vacuously true).
    """
    routes = _discover_app_routes()
    assert ("GET", "assets/*") in routes, (
        "enumerator did not find the well-known GET /assets/{id} route — Python route "
        "discovery is broken and the completeness guarantee would be vacuous"
    )


def test_enumerator_finds_a_known_typescript_route() -> None:
    """Test-of-the-test: the TS ``route()`` enumerator discovers real routes.

    The models service is TypeScript (not Python @app); this is exactly the shape
    that was originally missed — pin that the enumerator now sees it, prefixed
    with the ``models`` mount noun.
    """
    routes = _discover_app_routes()
    assert ("GET", "models/selectable") in routes, (
        "enumerator did not find the TS route GET /models/selectable — TypeScript "
        "route discovery is broken, so TS services could silently go unmapped"
    )
