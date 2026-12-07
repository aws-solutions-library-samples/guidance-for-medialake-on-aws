"""Guardrail: identity API handlers must not log the raw API Gateway event.

``api_middleware`` defaults to ``log_event=True``, which makes Powertools write
the whole proxy event at INFO. For the identity surfaces that event carries the
caller's bearer token (``headers.Authorization``) and request bodies full of
emails and names. Anyone with read access to the log group could replay the
token while it is valid.

The opt-out is a single keyword argument and nothing else would notice it being
dropped, so this pins it for the handlers listed below.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[2] / "src"

#: Handlers whose requests carry identity data. Extend when another surface
#: handles credentials or PII in its bodies.
_HANDLERS = (
    "users/api/handler.py",
    "me/api/handler.py",
    "integrations/api/handler.py",
    "webhooks/api/handler.py",
)


def _api_middleware_calls(tree: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "api_middleware"
    ]


@pytest.mark.parametrize("relative", _HANDLERS)
def test_handler_disables_event_logging(relative: str) -> None:
    tree = ast.parse((_SRC / relative).read_text())
    calls = _api_middleware_calls(tree)
    assert calls, f"{relative}: no api_middleware(...) decorator found"
    for call in calls:
        log_event = next((kw for kw in call.keywords if kw.arg == "log_event"), None)
        assert log_event is not None, f"{relative}: api_middleware must pass log_event=False"
        assert isinstance(log_event.value, ast.Constant) and log_event.value.value is False, (
            f"{relative}: log_event must be the literal False"
        )
