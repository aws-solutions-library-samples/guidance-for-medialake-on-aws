"""Which connector, if any, started this run.

The trigger worker writes ``{execution_prefix}trigger/payload.json`` for every run: the
normalized trigger output (``subject``, ``subjects``, ``params``, ``origin``) plus the
untouched incoming event under ``_raw``. Only the normalized part is read here. ``_raw``
exists for Re-run, and a node that reads it rebuilds the coupling normalization removes.

The node reads the file with its own credentials, as ``node_variable_resolver`` does for
``{{nodes.<trigger>.output.*}}``: the pipeline role holds ``s3:GetObject`` on
``executions/{tenant}/*``.

Used by ``start-connector-sync`` to refuse a sync of the connector whose ingest started
the run (outcome ``SELF_SYNC``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from medialake_node_core.s3_helpers import is_missing_object

__all__ = ["TriggerOrigin", "trigger_origin"]


@dataclass(frozen=True)
class TriggerOrigin:
    """The run's origin. Empty (falsy) unless a connector started the run."""

    kind: str = ""
    connector_id: str = ""

    def __bool__(self) -> bool:
        return bool(self.kind)


def trigger_origin(ctx: Any) -> TriggerOrigin:
    """Read the run's trigger origin from ``trigger/payload.json``.

    Returns:
        ``TriggerOrigin(kind="connector", connector_id=...)`` when the normalized
        ``origin.kind`` is ``connector`` and ``params.connectorId`` is a non-empty
        string. Otherwise an empty ``TriggerOrigin()``: a manual, schedule or other
        run, a missing file, or a body of the wrong shape.

    Raises:
        RuntimeError: The context has no ``s3`` helper.
        Exception: Any S3 read error other than a missing object. An access error
            must not read as "no connector", or a self-sync would go through.
    """
    s3 = getattr(ctx, "s3", None)
    if s3 is None:
        raise RuntimeError("NodeContext.s3 is not configured; cannot read the trigger payload.")
    uri = f"s3://{s3.bucket}/{s3.execution_prefix}trigger/payload.json"
    try:
        payload = s3.get_json(uri)
    except Exception as exc:
        if is_missing_object(exc):
            return TriggerOrigin()
        raise
    if not isinstance(payload, dict):
        return TriggerOrigin()
    origin = payload.get("origin")
    params = payload.get("params")
    if not isinstance(origin, dict) or not isinstance(params, dict):
        return TriggerOrigin()
    connector_id = params.get("connectorId")
    if origin.get("kind") != "connector" or not isinstance(connector_id, str) or not connector_id:
        return TriggerOrigin()
    return TriggerOrigin(kind="connector", connector_id=connector_id)
