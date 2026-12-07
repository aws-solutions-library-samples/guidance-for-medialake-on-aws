"""Guardrail P3: module-level AWS SDK instantiation is forbidden in
API route handlers.

Constructors that trigger network connections (boto3 clients, OpenSearch
clients, gateway/repository adapters) must live behind a lazy-init
factory function (e.g. ``_get_gateway()``) so that importing a route
module is a pure, side-effect-free operation. This keeps Lambda cold
starts fast and prevents the regression that caused the Nodes API to
return 500 on cold invocations.

Pins the rule that no handler imports an AWS SDK client at module level.

The test parses every file matching ``backend/src/*/api/routes/*.py``
through :mod:`ast`. It inspects only the top-level ``module.body`` and
does **not** descend into ``FunctionDef``, ``AsyncFunctionDef``, or
``ClassDef`` bodies -- this is what permits the legitimate
lazy-getter pattern::

    _gateway: Optional[NodeSearchGateway] = None

    def _get_gateway() -> NodeSearchGateway:
        global _gateway
        if _gateway is None:
            _gateway = NodeSearchGateway()  # inside a function -- ok
        return _gateway

An escape-hatch pragma ``# noqa: P3-MODULE-AWS`` on the offending
source line silences the check for a single line. Every use requires
a tracking issue.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

# The test file lives at:
#   backend/tests/guardrails/test_no_module_level_aws_sdk.py
# so parents[3] is the repository root.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
ROUTES_GLOB = "backend/src/*/api/routes/*.py"

FORBIDDEN_CALLABLES: frozenset[str] = frozenset(
    {
        "boto3.client",
        "boto3.resource",
        "OpenSearch",
        "NodeSearchGateway",
        "NodeRepository",
        "NodeSearchIndex",
    }
)

PRAGMA = "# noqa: P3-MODULE-AWS"


def _callable_name(node: ast.AST) -> str | None:
    """Return the dotted callable name for a Call's func, or ``None``.

    Resolves simple names (``NodeSearchGateway``) and dotted attribute
    chains (``boto3.client``) by recursion. Returns ``None`` for any
    other expression (subscripts, lambdas, etc.) -- those are not
    candidates for the forbidden-callable check.

    Examples:
        ``boto3.client(...)`` -> ``"boto3.client"``
        ``NodeSearchGateway()`` -> ``"NodeSearchGateway"``
        ``foo.bar.baz()`` -> ``"foo.bar.baz"``
    """
    if isinstance(node, ast.Call):
        return _callable_name(node.func)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _callable_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return None


def _violations_in(path: pathlib.Path) -> list[tuple[int, str]]:
    """Return (lineno, callable_name) pairs for module-level violations.

    Parses ``path`` with :func:`ast.parse` and iterates only over
    ``tree.body`` -- the top-level module statements. Nested
    ``FunctionDef``, ``AsyncFunctionDef``, and ``ClassDef`` bodies are
    intentionally skipped so lazy-init factories remain legal.

    Flags a node when it is an ``Assign`` or ``AnnAssign`` whose
    right-hand side is an ``ast.Call`` and whose resolved callable
    name is a member of :data:`FORBIDDEN_CALLABLES`. The escape-hatch
    pragma :data:`PRAGMA` on the source line identified by the Call's
    ``lineno`` suppresses the violation.

    Returns an empty list when the file is clean.
    """
    source = path.read_text(encoding="utf-8")
    source_lines = source.splitlines()
    tree = ast.parse(source, filename=str(path))

    violations: list[tuple[int, str]] = []
    for node in tree.body:  # top-level only -- no descent into nested scopes
        if not isinstance(node, ast.Assign | ast.AnnAssign):
            continue

        rhs = node.value
        if not isinstance(rhs, ast.Call):
            continue

        name = _callable_name(rhs)
        if name is None or name not in FORBIDDEN_CALLABLES:
            continue

        lineno = rhs.lineno
        source_line = source_lines[lineno - 1] if 0 < lineno <= len(source_lines) else ""
        if PRAGMA in source_line:
            continue

        violations.append((lineno, name))

    return violations


ROUTE_FILES: list[pathlib.Path] = sorted(REPO_ROOT.glob(ROUTES_GLOB))


@pytest.mark.parametrize(
    "route_file",
    ROUTE_FILES,
    ids=lambda p: str(p.relative_to(REPO_ROOT)),
)
def test_no_module_level_aws_sdk_in_route(route_file: pathlib.Path) -> None:
    """Assert that ``route_file`` has no module-level forbidden-callable calls.

    Correctness property: P3 (lazy-init invariant)
    """
    violations = _violations_in(route_file)
    assert not violations, (
        f"{route_file.relative_to(REPO_ROOT)}: "
        f"module-level forbidden callable(s) detected. "
        f"Move construction behind a lazy-init factory (e.g. _get_gateway()).\n"
        + "\n".join(f"  line {lineno}: {name}" for lineno, name in violations)
    )
