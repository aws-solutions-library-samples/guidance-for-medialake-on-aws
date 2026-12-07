"""The agents API never logs the raw API Gateway event.

Powertools' ``log_event`` writes the whole event: headers with the bearer
token, ``X-ML-Forwarded-Token`` and the SigV4 ``X-Amz-Security-Token``, and
bodies with user text and agent instructions. An early deploy found every
``/agents`` request logged that way, as ``api_middleware`` defaults to it.
"""

from __future__ import annotations

import ast
from pathlib import Path

HANDLER = Path(__file__).resolve().parents[3] / "src" / "agents" / "api" / "handler.py"


def test_api_middleware_is_applied_with_log_event_false():
    calls = [
        node
        for node in ast.walk(ast.parse(HANDLER.read_text()))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "api_middleware"
    ]
    assert calls, "the agents handler does not use api_middleware"
    for call in calls:
        flags = {kw.arg: kw.value for kw in call.keywords}
        assert "log_event" in flags, "api_middleware defaults to logging the raw event"
        assert isinstance(flags["log_event"], ast.Constant) and flags["log_event"].value is False
