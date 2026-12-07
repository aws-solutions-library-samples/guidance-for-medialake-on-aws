"""State Once node handler (1.0.0).

Lets a pipeline do something once per group: the first run of a group routes
``first``, every later run of the same group routes ``duplicate`` (pipeline state, use case 1). Examples: one "new live source" notification per TAMS
source, an expensive enrichment once per entity.

**How.** The node writes the pipeline-state document mapped to its ``once`` slot
with ``expected_revision=0``, which DynamoDB applies only when the document does
not exist. That conditional put is atomic across concurrent executions, so two
runs of one group racing each other produce exactly one ``first``; no lease is
needed. The loser's ``StateRevisionConflict`` is the ``duplicate`` signal, and it
reads the marker back to report which execution was first.

**Group.** The run's state group (``settings.state.groupKey``), or the ``group``
setting when it is set. The dedupe window is the pipeline scope's ``ttlDays``:
once the marker expires the next run is ``first`` again. Deleting the pipeline,
or raising ``settings.state.epoch``, resets it.

The node is never reused by step replay: a reused output would skip the write and
could report ``first`` for a duplicate (the compiler drops the replay block for
every node that declares state).
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from medialake_node_core.state import StateRevisionConflict  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodeTransientError,
    node_handler,
)

__all__ = ["SLOT", "handler"]

#: The manifest's ``state.pipeline`` slot; a pipeline maps it to a document name
#: with ``state_documents: {"once": "<name>"}``.
SLOT = "once"


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _group(ctx: NodeContext) -> str | None:
    """The ``group`` setting, or ``None`` for the run's own state group."""
    value = (ctx.config or {}).get("group")
    if value is None:
        return None
    text = str(value).strip()
    return text or None


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001
    """Route ``first`` the first time a group is seen, ``duplicate`` afterwards."""
    group = _group(ctx)
    scope = ctx.state.pipeline(group=group) if group else ctx.state.pipeline()
    marker = {"first_execution_id": ctx.execution_id, "first_at": _now()}
    try:
        written = scope.put(SLOT, marker, expected_revision=0)
    except StateRevisionConflict:
        existing = scope.get(SLOT)
        if existing is None:
            # The marker was deleted (or expired) between the put and this read:
            # a retry will either win the put or see the new marker.
            raise NodeTransientError(
                "state-once: the marker changed while it was read; retrying"
            ) from None
        ctx.logger.info(
            "state-once: duplicate",
            extra={"first_execution_id": existing.value.get("first_execution_id")},
        )
        return NodeOutput(
            data={
                "outcome": "duplicate",
                "group": group or "",
                "first_execution_id": existing.value.get("first_execution_id", ""),
                "first_at": existing.value.get("first_at", ""),
                "revision": existing.revision,
            },
            routing_key="duplicate",
        )

    ctx.logger.info("state-once: first", extra={"execution_id": ctx.execution_id})
    return NodeOutput(
        data={
            "outcome": "first",
            "group": group or "",
            "first_execution_id": ctx.execution_id,
            "first_at": marker["first_at"],
            "revision": written.revision,
        },
        routing_key="first",
    )
