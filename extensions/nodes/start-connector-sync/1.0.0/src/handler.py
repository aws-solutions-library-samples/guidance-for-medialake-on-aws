"""start-connector-sync 1.0.0: start a sync of one connector, and only start it.

``POST /connectors/{id}/sync``, or ``/connectors/{id}/sources/{ref}/sync`` with
``source_ref``, as the ``pipeline-node`` service identity (``connectors:sync``). The
node never waits for the sync.

Outcomes (``sync.outcome``) and the output each one routes to:

* ``started`` and ``dry_run``: ``sync``.
* ``already_running``: ``already_running``. The connector's sync lock was busy (409
  ``CONNECTOR_SYNC_RUNNING``). The step succeeds and nothing new started.
* ``SELF_SYNC``: ``refused``. The run was started by an ingest of the same connector;
  a sync would ingest again and start the pipeline again. Nothing is sent.

Any other refusal (``CONNECTOR_AWAITING_SETUP``, ``SyncModeInvalid``, a denial) fails the
step with the route's own message.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.connector_sync import (  # noqa: E402
    SYNC_MODES,
    SyncAlreadyRunning,
    start_connector_sync,
)
from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.trigger_origin import trigger_origin  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

STARTED = "started"
DRY_RUN = "dry_run"
ALREADY_RUNNING = "already_running"
SELF_SYNC = "SELF_SYNC"

JOURNAL_SYNC = "CONNECTOR_SYNC_REQUESTED"


def _sync_data(outcome: str, connector_id: str, mode: str, sync_id: str) -> dict[str, Any]:
    """The ``sync`` object every port carries. Each return names its port as a literal
    ``routing_key``, so the outcome registry test can read it."""
    return {
        "sync": {
            "outcome": outcome,
            "sync_id": sync_id,
            "connector_id": connector_id,
            "mode": mode,
        }
    }


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001
    """Start one sync, or report why it was not started."""
    log = ctx.logger if ctx.logger else logger
    config = ctx.config or {}
    connector_id = str(config.get("connector_id") or "").strip()
    if not connector_id:
        raise NodePermanentError("'connector_id' is empty; name the connector to sync.")
    mode = config.get("mode")
    if mode not in SYNC_MODES:
        raise NodePermanentError(
            f"'mode' must be one of {sorted(SYNC_MODES)} and has no default; got {mode!r}."
        )
    source_ref = str(config.get("source_ref") or "").strip() or None

    # Q27 A: a run started by an ingest of this same connector must not start its sync.
    # An unreadable trigger payload raises, so a denied read never reads as "no origin".
    origin = trigger_origin(ctx)
    if origin.kind == "connector" and origin.connector_id == connector_id:
        log.info(SELF_SYNC, extra={"journal_event": SELF_SYNC, "connector_id": connector_id})
        return NodeOutput(data=_sync_data(SELF_SYNC, connector_id, mode, ""), routing_key="refused")

    if read_flag(config, "dry_run", False):
        return NodeOutput(data=_sync_data(DRY_RUN, connector_id, mode, ""), routing_key="sync")

    try:
        answer: dict[str, Any] = start_connector_sync(
            ctx.http, connector_id, mode=mode, source_ref=source_ref
        )
    except SyncAlreadyRunning:
        return NodeOutput(
            data=_sync_data(ALREADY_RUNNING, connector_id, mode, ""),
            routing_key="already_running",
        )

    sync_id = str(answer.get("syncId") or "")
    log.info(
        JOURNAL_SYNC,
        extra={
            "journal_event": JOURNAL_SYNC,
            "connector_id": connector_id,
            "sync_id": sync_id,
            "mode": mode,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    return NodeOutput(data=_sync_data(STARTED, connector_id, mode, sync_id), routing_key="sync")
