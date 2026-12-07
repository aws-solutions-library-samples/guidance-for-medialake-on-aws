"""Transform — build a payload from upstream outputs with one JSONata expression.

The plumbing node: rename, reshape, default, format, calculate, filter and map,
without writing a node for each mismatch between two nodes.

The expression's root is the primary input (``inputs.data``); ``$inputs`` binds
every connected step's output by alias (``inputs.inputs``). The value it returns
is the step's output under ``result``.

## Why the limits

* **Deterministic.** The manifest declares ``deterministic: true`` so step reuse
  may return an earlier result for the same inputs and expression. ``$now``,
  ``$millis`` and ``$random`` would make a reused result wrong, so they are
  refused at evaluation. ``$eval`` is refused too: it evaluates text that is not
  the saved expression, which also escapes the runtime bounds below.
* **Bounded.** A JSONata expression can recurse forever (the library has no
  default bound), so every evaluation runs with a time and depth limit, and the
  result is capped in size before it is written.
* **Loud when empty.** A path that does not exist evaluates to nothing; passing
  ``null`` downstream would turn a typo into a silent wrong answer, so an empty
  result fails the step unless ``allowEmpty`` is set.
"""

from __future__ import annotations

import json
import math
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    *([".."] * 5),
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

import jsonata  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)

__all__ = ["BLOCKED_FUNCTIONS", "MAX_RESULT_BYTES", "evaluate", "handler"]

#: Functions refused because they make the result depend on more than the inputs.
BLOCKED_FUNCTIONS: tuple[str, ...] = ("now", "millis", "random", "eval")

#: Evaluation bounds (milliseconds, recursion depth).
TIMEOUT_MS = 2000
MAX_DEPTH = 200

#: Largest serialized result written as the step's output.
MAX_RESULT_BYTES = 256 * 1024


def _blocked(name: str):
    def refuse(*_args: Any) -> Any:
        raise NodeContractError(
            f"transform: ${name}() is not allowed. This node is deterministic, so a run "
            "with the same inputs may reuse an earlier result; "
            + (
                "$eval evaluates text that is not part of the saved expression."
                if name == "eval"
                else "a clock or random value would make that reused result wrong."
            )
        )

    return refuse


def _to_json(value: Any) -> Any:
    """Normalise a JSONata result to plain JSON (no NaN/inf, no custom types)."""
    if isinstance(value, float) and not math.isfinite(value):
        raise NodeContractError("transform: the expression produced a non-finite number")
    if isinstance(value, dict):
        return {str(k): _to_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_json(v) for v in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    raise NodeContractError(
        f"transform: the expression returned a {type(value).__name__}, not JSON "
        "(a function, perhaps — call it instead of returning it)"
    )


def evaluate(expression: str, root: Any, inputs_by_alias: dict[str, Any]) -> Any:
    """Evaluate ``expression`` against ``root`` with ``$inputs`` bound. Pure."""
    if not isinstance(expression, str) or not expression.strip():
        raise NodeContractError("transform: 'expression' is required")
    try:
        compiled = jsonata.Jsonata(expression)
    except Exception as exc:  # jsonata.JException; syntax errors
        raise NodeContractError(f"transform: the expression does not parse: {exc}") from exc
    for name in BLOCKED_FUNCTIONS:
        compiled.register_lambda(name, _blocked(name))
    frame = compiled.create_frame()
    frame.bind("inputs", inputs_by_alias)
    frame.set_runtime_bounds(TIMEOUT_MS, MAX_DEPTH)
    try:
        value = compiled.evaluate(root, frame)
    except NodeContractError:
        raise
    except Exception as exc:  # jsonata.JException: type errors, timeouts, depth
        raise NodeContractError(f"transform: the expression failed: {exc}") from exc
    return _to_json(value)


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Evaluate the configured expression and return its value under ``result``."""
    config = dict(ctx.config or {})
    by_alias = {alias: dict(i.data or {}) for alias, i in (inputs.inputs or {}).items()}
    result = evaluate(str(config.get("expression") or ""), dict(inputs.data or {}), by_alias)

    if result is None and not bool(config.get("allowEmpty", False)):
        raise NodeContractError(
            "transform: the expression returned nothing — usually a field name that does "
            "not exist in the input. Fix the path, give it a default "
            '(`field ? field : "default"`), or turn on Allow empty result.'
        )
    size = len(json.dumps(result, separators=(",", ":")).encode())
    if size > MAX_RESULT_BYTES:
        raise NodeContractError(
            f"transform: the result is {size} bytes; the limit is {MAX_RESULT_BYTES}. "
            "Select only the fields the next step needs."
        )
    return NodeOutput(data={"result": result})
