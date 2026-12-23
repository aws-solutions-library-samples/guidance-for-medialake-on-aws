"""Apply one connector lifecycle detail to the assets-owned storage-root projection.

Shared by the event worker (``workers/project_storage_roots``), the reconciler
(``workers/reconcile_storage_roots``) and the read-repair in :mod:`infra.root_directory`:
all three hand over the same detail (an event's, or the connectors API's snapshot of it),
so one rule decides what changes. The write is conditioned on ``config_rev``, so a
snapshot can fill a gap or move a root forward, never back.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger
from domain.storage_roots import StorageRoot, project, roots_from_connector_event
from infra.storage_root_repository import StorageRootRepository

from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)


@dataclass(frozen=True)
class Applied:
    #: ``created`` / ``updated`` / ... (``Projection.outcome``), or ``stale`` when a newer
    #: revision landed between the read and the write.
    outcome: str
    #: The root now held.
    root: StorageRoot | None
    #: Whether this call wrote the row.
    written: bool
    #: Whether the connector event tried to change an immutable locator.
    locator_kept: bool = False


def apply_lifecycle(
    repository: StorageRootRepository, detail_type: str, detail: dict[str, Any]
) -> tuple[Applied, ...]:
    """Apply one lifecycle detail to every root it describes.

    One :class:`Applied` per root, the connector's own root first and its source root
    (``source:{connectorId}``) second; empty for a connector without storage. Each root
    is written on its own revision check, so one root being current never holds up the
    other.

    Raises:
        domain.storage_roots.RootEventRejected: not a valid lifecycle detail.
    """
    incoming = roots_from_connector_event(detail_type, detail, now_iso=utc_iso())
    return tuple(_apply_root(repository, root) for root in incoming)


def _apply_root(repository: StorageRootRepository, incoming: StorageRoot) -> Applied:
    current = repository.get(incoming.tenant_id, incoming.root_id)
    result = project(current, incoming)
    if result.root is None:
        return Applied(
            outcome=result.outcome, root=current, written=False, locator_kept=result.locator_kept
        )
    if not repository.put_if_newer(result.root):
        return Applied(
            outcome="stale",
            root=repository.get(incoming.tenant_id, incoming.root_id),
            written=False,
            locator_kept=result.locator_kept,
        )
    return Applied(
        outcome=result.outcome, root=result.root, written=True, locator_kept=result.locator_kept
    )
