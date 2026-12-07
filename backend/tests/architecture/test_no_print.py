"""Architecture test: no print() calls in handler files.

Handlers SHALL NOT contain print() statements; use Powertools Logger instead.
"""

import ast
from pathlib import Path

BACKEND_SRC = Path(__file__).resolve().parent.parent.parent / "src"


def _find_handler_files() -> list[Path]:
    """Find all handler.py files under backend/src/."""
    patterns = [
        "*/api/handler.py",
        "*/handlers/*.py",
        "*/workers/*/handler.py",
    ]
    files: list[Path] = []
    for pattern in patterns:
        files.extend(BACKEND_SRC.glob(pattern))
    return sorted(set(files))


def _has_print_calls(filepath: Path) -> list[int]:
    """Return line numbers of print() calls in a Python file."""
    source = filepath.read_text()
    tree = ast.parse(source, filename=str(filepath))
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "print":
                lines.append(node.lineno)
    return lines


def test_no_print_in_handlers():
    """Verify no handler.py file contains print() calls."""
    handler_files = _find_handler_files()
    assert handler_files, "No handler files found — check BACKEND_SRC path"

    violations: list[str] = []
    for filepath in handler_files:
        rel = filepath.relative_to(BACKEND_SRC)
        lines = _has_print_calls(filepath)
        for line in lines:
            violations.append(f"{rel}:{line}")

    assert not violations, (
        f"{len(violations)} print() call(s) found in handler files:\n"
        + "\n".join(f"  - {v}" for v in violations)
    )
