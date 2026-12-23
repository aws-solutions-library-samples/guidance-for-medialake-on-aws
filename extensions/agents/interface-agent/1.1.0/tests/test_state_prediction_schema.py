"""State predictions must name arguments that actually exist in the Gateway schema.

A mismatched argument name fails silently: the prediction simply never fires, there is
no error, and the UI just never updates. `search_assets` shipped with `query` instead
of `q` for exactly that reason, and it was only caught by reading a live
TOOL_CALL_ARGS delta.

This pins each mapping to the OpenAPI document the Gateway derives its tool
definitions from, so changing a route signature breaks the build instead of quietly
switching a feature off.
"""

from __future__ import annotations

import json
from pathlib import Path

from agui_runtime import STATE_PREDICTIONS

# extensions/agents/interface-agent/1.0.0/tests -> extensions/agents/interface-agent
_AGENT_ROOT = Path(__file__).resolve().parents[2]
_SPEC = _AGENT_ROOT / "gateway" / "medialake-openapi.json"


def _arguments_by_operation() -> dict[str, set[str]]:
    """operationId -> every argument name the agent could pass (path, query, body)."""
    spec = json.loads(_SPEC.read_text(encoding="utf-8"))
    out: dict[str, set[str]] = {}
    for path_item in spec.get("paths", {}).values():
        for operation in path_item.values():
            if not isinstance(operation, dict):
                continue
            op_id = operation.get("operationId")
            if not op_id:
                continue
            names = {
                p.get("name")
                for p in operation.get("parameters", [])
                if isinstance(p, dict) and p.get("name")
            }
            schema = (
                operation.get("requestBody", {})
                .get("content", {})
                .get("application/json", {})
                .get("schema", {})
            )
            names.update(schema.get("properties", {}).keys())
            out[op_id] = names
    return out


def test_the_spec_is_present():
    assert _SPEC.is_file(), f"Gateway OpenAPI spec not found at {_SPEC}"


def test_every_predicted_argument_exists_on_its_tool():
    args_by_op = _arguments_by_operation()
    problems: list[str] = []

    for state_key, tool_suffix, tool_argument in STATE_PREDICTIONS:
        if tool_suffix not in args_by_op:
            problems.append(
                f"{state_key}: no operation '{tool_suffix}' in the spec "
                f"(available: {sorted(args_by_op)})"
            )
            continue
        if tool_argument not in args_by_op[tool_suffix]:
            problems.append(
                f"{state_key}: '{tool_suffix}' has no argument '{tool_argument}' "
                f"(it accepts: {sorted(args_by_op[tool_suffix])})"
            )

    assert problems == [], "state predictions do not match the Gateway schema: " + str(
        problems
    )


def test_search_prediction_uses_q_not_query():
    """The specific regression, pinned by name so it cannot come back quietly."""
    search = [p for p in STATE_PREDICTIONS if p[1] == "search_assets"]
    assert search, "search_assets prediction disappeared"
    assert all(arg == "q" for _, _, arg in search), (
        "search_assets takes 'q'; 'query' silently disables the prediction"
    )
