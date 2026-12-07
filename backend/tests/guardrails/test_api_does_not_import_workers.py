"""Guardrail: an API Lambda's code never imports the ``workers`` package.

Every domain's API Lambda is packaged from ``backend/src/<domain>/api`` plus its domain
layer (``domain/`` and ``infra/``). ``workers/`` is not in that artifact, so an import of
``workers.…`` from API code resolves in unit tests (which put ``backend/src/<domain>`` on
``sys.path``) and fails in Lambda with ``ModuleNotFoundError``. That is how
``GET /agents/invocations/recent`` answered 502: its route lazily imported the projector's
record mapping from ``workers.invocations_projector``.

Code both sides need belongs in the domain layer. The check parses every API module with
:mod:`ast` and looks at imports at ANY depth, because the failing import was a lazy one
inside a function.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
API_GLOB = "backend/src/*/api/**/*.py"
FORBIDDEN_ROOT = "workers"


def _api_files() -> list[pathlib.Path]:
    return sorted(
        p
        for p in REPO_ROOT.glob(API_GLOB)
        if "__pycache__" not in p.parts and ".venv" not in p.parts
    )


def _worker_imports(tree: ast.AST) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            hits += [
                (node.lineno, a.name) for a in node.names if a.name.split(".")[0] == FORBIDDEN_ROOT
            ]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if node.module.split(".")[0] == FORBIDDEN_ROOT:
                hits.append((node.lineno, node.module))
    return hits


_FILES = _api_files()


def test_glob_matches_api_modules() -> None:
    """Fail loudly if the layout moves and the glob stops matching anything."""
    assert len(_FILES) > 50, f"only {len(_FILES)} API files matched {API_GLOB}"


@pytest.mark.parametrize("path", _FILES, ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_api_module_does_not_import_workers(path: pathlib.Path) -> None:
    rel = str(path.relative_to(REPO_ROOT))
    hits = _worker_imports(ast.parse(path.read_text(encoding="utf-8"), filename=rel))
    assert not hits, (
        f"{rel} imports from the workers package, which the API Lambda does not ship: "
        + ", ".join(f"line {ln}: {name}" for ln, name in hits)
        + ". Move the shared code into the domain layer."
    )
