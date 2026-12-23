"""Guardrail: a ``test_*.py`` under ``backend/src`` must sit where the domain runner collects it.

``scripts/ci/backend-domain-tests.sh`` runs ``backend/tests/<domain>`` one process per domain,
plus three own-package suites: ``src/auth/custom_authorizer/tests``, ``src/notifications/tests``
and ``src/websocket_transport/tests``. A test file anywhere else under ``backend/src`` is never
run by CI. Such files rotted: the pipelines ones failed when run by hand and nobody knew. A test
that never runs proves nothing, so this guard fails on one.

A file counts as a test file only when it holds a test: a module-level ``test_*`` function, or
a class with ``test_*`` methods. Some route modules are merely NAMED ``test_*.py`` (the
``POST /<resource>/test`` routes, whose function is registered with ``@app.<verb>``) and are
not tests.

``_UNCOLLECTED`` lists the test files found in other domains when this guard was added. It can
only shrink: move a file under ``backend/tests/<domain>/`` and delete its line. A stale line
(file moved, deleted, or no longer a test) fails the guard too, so the list cannot rot.
"""

from __future__ import annotations

import ast
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
SRC = BACKEND / "src"

#: Roots under ``backend/src`` whose tests the runner executes (own-package suites).
COLLECTED_ROOTS = (
    SRC / "auth" / "custom_authorizer" / "tests",
    SRC / "notifications" / "tests",
    SRC / "websocket_transport" / "tests",
)

#: Test files that exist outside every collected root. Do not add to this list.
_UNCOLLECTED: frozenset[str] = frozenset(
    {
        # Integrations: stubs ``handler`` and ``infra`` in ``sys.modules`` because it only
        # imports inside the Lambda bundle. Needs a rewrite before it can move.
        "integrations/api/routes/test_sfn_targets.py",
    }
)


def _is_route(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True for a function registered with ``@app.<verb>(...)``: a route, not a test."""
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        while isinstance(target, ast.Attribute):
            target = target.value
        if isinstance(target, ast.Name) and target.id == "app":
            return True
    return False


def _holds_a_test(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if (
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            and node.name.startswith("test_")
            and not _is_route(node)
        ):
            return True
        if isinstance(node, ast.ClassDef) and any(
            isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef)
            and member.name.startswith("test_")
            for member in node.body
        ):
            return True
    return False


def _is_collected(path: Path) -> bool:
    return any(root in path.parents for root in COLLECTED_ROOTS)


def _test_files_in_src() -> list[str]:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        if ".venv" in path.parts or "__pycache__" in path.parts:
            continue
        if not (path.name.startswith("test_") or path.name.endswith("_test.py")):
            continue
        if _holds_a_test(path):
            found.append(path.relative_to(SRC).as_posix())
    return found


def test_every_test_file_under_src_is_collected_or_listed() -> None:
    stray = [
        rel
        for rel in _test_files_in_src()
        if not _is_collected(SRC / rel) and rel not in _UNCOLLECTED
    ]
    assert not stray, (
        "These test files are never run by CI. Move each under backend/tests/<domain>/ "
        "(or into an own-package suite the runner collects): " + ", ".join(stray)
    )


def test_the_uncollected_list_only_names_files_that_still_need_moving() -> None:
    still_stray = {rel for rel in _test_files_in_src() if not _is_collected(SRC / rel)}
    stale = sorted(_UNCOLLECTED - still_stray)
    assert not stale, (
        "Delete these lines from _UNCOLLECTED (moved, deleted or no longer tests): "
        + ", ".join(stale)
    )
