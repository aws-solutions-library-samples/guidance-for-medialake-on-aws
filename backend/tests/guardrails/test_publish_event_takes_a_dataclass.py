"""Guardrail — ``publish_event`` is never handed a dict literal.

``shared_utilities.events.publish_event`` builds the EventBridge detail with
``dataclasses.asdict(event)``; a dict raises ``TypeError``. Every audit emitter that
passed ``{"source", "detail_type", "detail"}`` did so inside a best-effort
``except Exception`` guard, so the failure was a log line and the audit event simply
never existed — found live on the pipelines abort and re-run routes. A dict-shaped
payload goes through ``publish_detail(source, detail_type, detail, ...)``.

This sweeps every non-test module under ``backend/src`` (AST, so prose and strings
cannot trip it) for a ``publish_event(...)`` call whose first argument is a dict
display.
"""

from __future__ import annotations

import ast
from pathlib import Path

BACKEND_SRC = Path(__file__).resolve().parents[2] / "src"


def _offenders() -> list[str]:
    found: list[str] = []
    for path in sorted(BACKEND_SRC.rglob("*.py")):
        if "__pycache__" in path.parts or "tests" in path.parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - the build would fail first
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            name = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr
                if isinstance(func, ast.Attribute)
                else None
            )
            if name == "publish_event" and isinstance(node.args[0], ast.Dict):
                found.append(f"{path.relative_to(BACKEND_SRC)}:{node.lineno}")
    return found


def test_no_publish_event_call_passes_a_dict():
    assert _offenders() == [], (
        "publish_event takes a domain dataclass; use publish_detail for a dict payload"
    )
