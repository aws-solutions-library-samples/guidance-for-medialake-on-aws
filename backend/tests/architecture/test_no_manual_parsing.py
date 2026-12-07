"""Architecture test: no json.loads(event...) patterns in API handlers.

API handlers SHALL use parse_request_body() instead of manual json.loads() parsing.
"""

import ast
from pathlib import Path

BACKEND_SRC = Path(__file__).resolve().parent.parent.parent / "src"


def _find_api_handler_files() -> list[Path]:
    """Find all API handler and route files under backend/src/."""
    patterns = [
        "*/api/handler.py",
        "*/api/routes/*.py",
    ]
    files: list[Path] = []
    for pattern in patterns:
        files.extend(BACKEND_SRC.glob(pattern))
    return sorted(set(files))


def _has_json_loads_event(filepath: Path) -> list[int]:
    """Return line numbers where json.loads is called with an 'event' argument."""
    source = filepath.read_text()
    tree = ast.parse(source, filename=str(filepath))
    lines: list[int] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue

        # Match json.loads(...)
        func = node.func
        is_json_loads = False
        if isinstance(func, ast.Attribute) and func.attr == "loads":
            if isinstance(func.value, ast.Name) and func.value.id == "json":
                is_json_loads = True

        if not is_json_loads or not node.args:
            continue

        # Check if the first argument references 'event'
        first_arg = node.args[0]
        if _references_name(first_arg, "event"):
            lines.append(node.lineno)

    return lines


def _references_name(node: ast.AST, name: str) -> bool:
    """Check if an AST node references a given name anywhere in its subtree."""
    if isinstance(node, ast.Name) and node.id == name:
        return True
    return any(_references_name(child, name) for child in ast.iter_child_nodes(node))


def test_no_manual_json_loads_in_handlers():
    """Verify no API handler uses json.loads(event...) for request parsing."""
    handler_files = _find_api_handler_files()
    assert handler_files, "No API handler files found — check BACKEND_SRC path"

    violations: list[str] = []
    for filepath in handler_files:
        rel = filepath.relative_to(BACKEND_SRC)
        lines = _has_json_loads_event(filepath)
        for line in lines:
            violations.append(f"{rel}:{line}")

    assert not violations, (
        f"{len(violations)} json.loads(event...) pattern(s) found in API handlers:\n"
        + "\n".join(f"  - {v}" for v in violations)
    )
