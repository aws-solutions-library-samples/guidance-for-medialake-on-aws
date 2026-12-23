"""Starting a connector sync from a node.

``POST /connectors/{id}/sync`` (the whole connector) or
``POST /connectors/{id}/sources/{ref}/sync`` (one watched source), permission
``connectors:sync``. A node only starts a sync; it never waits for one.

``mode`` (``count`` or ``copy``) is required and has no default: a ``copy`` writes assets,
a ``count`` only lists, and a node must say which it means. Both routes read it.

A sync already running answers 409 ``CONNECTOR_SYNC_RUNNING``. That is a normal outcome
for a node (``already_running``), so it is raised as :class:`SyncAlreadyRunning`, which a
node catches by type. Any other 409 (``CONNECTOR_AWAITING_SETUP``) stays a plain
:class:`~medialake_node_core.service_errors.ServiceRefusedError`.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from medialake_node_core.errors import NodeContractError, NodePermanentError
from medialake_node_core.service_errors import ServiceRefusedError, error_for_response
from medialake_node_core.service_urls import ServicePaths, service_url

__all__ = ["SYNC_MODES", "SYNC_RUNNING_CODE", "SyncAlreadyRunning", "start_connector_sync"]

_SERVICE = "Connectors Service"

#: The error code of a sync refused because another sync of the connector holds the lock.
SYNC_RUNNING_CODE = "CONNECTOR_SYNC_RUNNING"

#: The modes a sync may be started in.
SYNC_MODES = frozenset({"count", "copy"})


class SyncAlreadyRunning(ServiceRefusedError):  # noqa: N818 — the plan's name; nodes catch it
    """409 ``CONNECTOR_SYNC_RUNNING``: another sync of this connector is running.

    A refusal, so a node that does not catch it fails the step once (never retried).
    """


def start_connector_sync(
    http: Any, connector_id: str, *, mode: str, source_ref: str | None = None
) -> dict[str, Any]:
    """Start a sync; the route's ``data`` back.

    The answer is ``{connectorId, syncId, status, type, mode, startedAt}`` plus
    ``sourceRef`` for a source sync.

    Raises:
        NodePermanentError: no ``http`` or ``connector_id``, or ``mode`` is not ``count``
            or ``copy`` (nothing is sent).
        SyncAlreadyRunning: 409 ``CONNECTOR_SYNC_RUNNING``.
        ServiceCallError: any other non-2xx answer.
        NodeContractError: the answer is not a JSON object.
    """
    if http is None:
        raise NodePermanentError("Starting a connector sync needs ctx.http; none is configured.")
    if not connector_id:
        raise NodePermanentError("Starting a connector sync needs a connector id.")
    if mode not in SYNC_MODES:
        raise NodePermanentError(f"Sync mode must be 'count' or 'copy'; got {mode!r}.")
    path = f"/{quote(connector_id, safe='')}"
    if source_ref:
        path += f"/sources/{quote(source_ref, safe='')}"
    response = http.post(service_url(ServicePaths.CONNECTORS, f"{path}/sync"), json={"mode": mode})
    status = int(getattr(response, "status_code", 0) or 0)
    if not 200 <= status < 300:
        error = error_for_response(response, service=_SERVICE, action="starting a sync")
        if status == 409 and error.code == SYNC_RUNNING_CODE:
            raise SyncAlreadyRunning(
                error.message, status_code=409, code=error.code, details=error.details
            )
        raise error
    payload = response.json()
    data = payload.get("data", payload) if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise NodeContractError("Connectors Service answered a sync start that is not an object.")
    return data
