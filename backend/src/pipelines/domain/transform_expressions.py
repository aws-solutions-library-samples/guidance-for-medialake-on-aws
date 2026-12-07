"""Save-time check of Transform node expressions — pure domain logic, no AWS imports.

The ``transform`` node evaluates a JSONata expression when it runs; a syntax error used
to surface only then, as a failed step. Validation (``PIPE_028``) parses the expression
with the same pinned ``jsonata-python`` the node uses, so a malformed one is refused at
save. An expression that still holds a ``{{…}}`` reference is not checked: the node
middleware substitutes references before the node sees the text.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["BLOCKED_FUNCTIONS", "TRANSFORM_NODE_TYPE", "expression_problem"]

TRANSFORM_NODE_TYPE = "transform"

#: Functions the transform node refuses at evaluation (its ``BLOCKED_FUNCTIONS``):
#: a clock or random number would make a reused result wrong, and ``$eval`` runs text
#: that is not the saved expression. Refused at save too, so it is not a failed run.
BLOCKED_FUNCTIONS: tuple[str, ...] = ("now", "millis", "random", "eval")
_BLOCKED_CALL = re.compile(r"\$(" + "|".join(BLOCKED_FUNCTIONS) + r")\s*\(")


def expression_problem(expression: Any) -> str | None:
    """Why ``expression`` cannot be a Transform expression, or ``None`` when it can.

    Returns ``None`` too when the parser is not installed, so a missing optional
    dependency never blocks a save; the node still checks at run time.
    """
    if not isinstance(expression, str) or not expression.strip():
        return "has no expression"
    if "{{" in expression:
        return None
    try:
        import jsonata  # noqa: PLC0415 — optional; see docstring
    except ImportError:
        return None
    try:
        jsonata.Jsonata(expression)
    except Exception as exc:  # jsonata.JException carries position and code
        return f"has an expression that does not parse: {exc}"
    blocked = _BLOCKED_CALL.search(expression)
    if blocked:
        return (
            f"calls ${blocked.group(1)}(), which Transform refuses: its result must depend "
            "only on its inputs"
            + (
                ", and $eval runs text that is not the saved expression"
                if blocked.group(1) == "eval"
                else ""
            )
        )
    return None
