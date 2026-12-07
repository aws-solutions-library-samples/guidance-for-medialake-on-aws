"""The Assets API runs with ``backend/src/assets/api`` as its Lambda code root.

There, the handler module is ``handler`` and the routes package is ``routes``; there
is no ``api`` package. An ``import api.…`` inside it works under pytest (which puts
``backend/src/assets`` on ``sys.path``) and fails in Lambda: the lifecycle fence's
``import api.handler`` made every fenced write answer 502 on a test deployment.
"""

from __future__ import annotations

import ast
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[3] / "src" / "assets" / "api"


def _api_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text())
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if a.name == "api" or a.name.startswith("api.")]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module == "api" or node.module.startswith("api."):
                found.append(node.module)
    return found


def test_no_module_under_the_api_code_root_imports_the_api_package():
    offenders = {
        str(p.relative_to(API_ROOT)): imports
        for p in sorted(API_ROOT.rglob("*.py"))
        if "__pycache__" not in p.parts and (imports := _api_imports(p))
    }
    assert offenders == {}
