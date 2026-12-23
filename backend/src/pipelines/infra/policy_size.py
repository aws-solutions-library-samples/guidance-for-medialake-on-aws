"""Size guard for a pipeline role's inline execution policy.

IAM caps a role's aggregate inline policies at 10,240 characters (whitespace excluded).
The per-pipeline ``PipelineExecutionPolicy`` is given a budget of
:data:`PIPELINE_INLINE_POLICY_BUDGET_CHARS` so the role's other inline policies (the
node integration-secret grants) keep room. The guard fails above the budget and its
message carries the size and the headroom left.
"""

from __future__ import annotations

import json
from typing import Any

#: Character budget for one pipeline's ``PipelineExecutionPolicy`` (whitespace excluded).
PIPELINE_INLINE_POLICY_BUDGET_CHARS = 9_000


class PolicySizeError(ValueError):
    """A policy document is above its size budget."""


def compact_size(document: dict[str, Any]) -> int:
    """The document's size as IAM counts it: JSON with whitespace removed."""
    return len(json.dumps(document, separators=(",", ":")))


def check_policy_size(
    document: dict[str, Any],
    budget: int = PIPELINE_INLINE_POLICY_BUDGET_CHARS,
    *,
    name: str = "PipelineExecutionPolicy",
) -> int:
    """Return the document's compact size, or raise :class:`PolicySizeError` above ``budget``.

    The message carries the size, the budget and the headroom left to the budget.
    """
    size = compact_size(document)
    if size > budget:
        raise PolicySizeError(
            f"{name} is {size} characters, over the {budget}-character budget; "
            f"headroom to the budget is {budget - size} characters"
        )
    return size
