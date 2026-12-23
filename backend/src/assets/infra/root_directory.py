"""Storage roots as routes read them: the projection, repaired from the source on a miss.

A Location names a root by id. A managed root is built from the deployment; a connector
root is read from the projection the lifecycle events maintain. When the projection has no
row for a connector id (its creation event was published before this domain subscribed, or
was lost), :meth:`RootDirectory.get` asks the connectors API for the connector's snapshot,
applies it exactly like the event and answers with the result. A root the connectors domain
does not know stays missing, and the route refuses the Location as before.

A miss is remembered for a short time per warm Lambda, so a client repeating an unknown id
costs one connectors call per window, not one per request.
"""

from __future__ import annotations

import time

from aws_lambda_powertools import Logger, Metrics
from aws_lambda_powertools.metrics import MetricUnit
from domain.storage_roots import (
    MANAGED_ROOT_IDS,
    SOURCE_ROOT_PREFIX,
    RootEventRejected,
    StorageRoot,
    is_source_root_id,
)
from infra import connector_roots
from infra.root_projection import apply_lifecycle
from infra.storage_root_repository import StorageRootRepository

logger = Logger(child=True)
metrics = Metrics()

#: How long a connector id the connectors API does not know is not asked about again.
MISS_TTL_SECONDS = 60.0
#: Bound on remembered misses per warm Lambda.
_MAX_MISSES = 1024


class RootDirectory:
    def __init__(self, repository: StorageRootRepository, *, snapshots=connector_roots) -> None:
        self._repository = repository
        self._snapshots = snapshots
        self._misses: dict[tuple[str, str], float] = {}

    def get(self, tenant_id: str, root_id: str) -> StorageRoot | None:
        root = self._repository.get(tenant_id, root_id)
        if root is not None or root_id in MANAGED_ROOT_IDS or not root_id:
            return root
        return self._repair(tenant_id, root_id)

    def _missed_recently(self, key: tuple[str, str]) -> bool:
        at = self._misses.get(key)
        return at is not None and time.monotonic() - at < MISS_TTL_SECONDS

    def _remember_miss(self, key: tuple[str, str]) -> None:
        if len(self._misses) >= _MAX_MISSES:
            self._misses.clear()
        self._misses[key] = time.monotonic()

    def _repair(self, tenant_id: str, root_id: str) -> StorageRoot | None:
        key = (tenant_id, root_id)
        if self._missed_recently(key):
            return None
        # A source root (``source:{connectorId}``) comes from its connector's snapshot.
        connector_id = root_id[len(SOURCE_ROOT_PREFIX) :] if is_source_root_id(root_id) else root_id
        if not connector_id:
            return None
        try:
            snapshot = self._snapshots.get_snapshot(tenant_id, connector_id)
        except connector_roots.ConnectorsUnavailable as exc:
            # Fail closed: the Location is refused as unknown, and the next request asks
            # again (an outage is not remembered as a miss).
            logger.warning(
                "Storage-root repair unavailable", extra={"root_id": root_id, "error": str(exc)}
            )
            metrics.add_metric(name="RootRepairUnavailable", unit=MetricUnit.Count, value=1)
            return None
        if snapshot is None:
            self._remember_miss(key)
            return None
        if str(snapshot.detail.get("tenant_id") or "") != tenant_id:
            logger.error(
                "Storage-root snapshot for another tenant ignored", extra={"root_id": root_id}
            )
            self._remember_miss(key)
            return None
        try:
            applied = apply_lifecycle(self._repository, snapshot.detail_type, snapshot.detail)
        except RootEventRejected as exc:
            logger.error(
                "Storage-root snapshot rejected", extra={"root_id": root_id, "reason": str(exc)}
            )
            self._remember_miss(key)
            return None
        found: StorageRoot | None = None
        for one in applied:
            if one.written:
                logger.info(
                    "Storage root repaired from the connectors API",
                    extra={
                        "root_id": one.root.root_id if one.root else None,
                        "tenant_id": tenant_id,
                        "outcome": one.outcome,
                    },
                )
                metrics.add_metric(name="RootReadRepaired", unit=MetricUnit.Count, value=1)
            if one.root is not None and one.root.root_id == root_id:
                found = one.root
        if found is None:
            self._remember_miss(key)
        return found
