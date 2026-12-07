"""The derived Model aggregate status and the catalog row.

``aggregate_status`` is never written by a driver: it is computed from the Model's
Deployments, its open Rollout and ``minReady``. Pure Python: no AWS, no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .entities import Deployment, Model, Rollout
from .enums import DeploymentStatus, ModelStatus, RolloutOperation, RolloutStatus

__all__ = ["catalog_rows", "derive_model_status", "open_rollout"]


def open_rollout(rollouts: Iterable[Rollout]) -> Rollout | None:
    """The Model's open Rollout, if any. At most one is open at a time."""
    opened = [r for r in rollouts if r.is_open]
    if len(opened) > 1:
        raise ValueError(f"more than one open Rollout: {[r.rollout_id for r in opened]}")
    return opened[0] if opened else None


def _by_min_ready(ready: int, min_ready: int) -> ModelStatus:
    if ready >= max(min_ready, 1):
        return ModelStatus.READY
    return ModelStatus.DEGRADED if ready > 0 else ModelStatus.UNAVAILABLE


def derive_model_status(
    *,
    model_status: ModelStatus,
    min_ready: int,
    deployments: Iterable[Deployment],
    rollouts: Iterable[Rollout],
) -> ModelStatus:
    """Aggregate status.

    * ``removing``/``removed`` are set by uninstall and stick.
    * ``rollback_failed`` forces ``degraded`` or ``unavailable``, never ``ready`` or
      ``upgrading``: the same ``minReady`` rule with ``ready`` capped below the threshold.
    * An open ``upgrade`` is ``upgrading``; an open ``install`` that has not yet reached
      ``minReady`` is ``installing``.
    * Otherwise: ``ready`` at ``minReady`` or more ready Deployments, ``degraded`` with some
      but fewer, ``unavailable`` with none.
    """
    if model_status in (ModelStatus.REMOVING, ModelStatus.REMOVED):
        return model_status
    ready = sum(1 for d in deployments if d.status == DeploymentStatus.READY)
    rollout = open_rollout(rollouts)
    if rollout is not None and rollout.status == RolloutStatus.ROLLBACK_FAILED:
        return ModelStatus.DEGRADED if ready > 0 else ModelStatus.UNAVAILABLE
    if rollout is not None and rollout.operation == RolloutOperation.UPGRADE:
        return ModelStatus.UPGRADING
    by_rule = _by_min_ready(ready, min_ready)
    if (
        rollout is not None
        and rollout.operation == RolloutOperation.INSTALL
        and by_rule != ModelStatus.READY
    ):
        return ModelStatus.INSTALLING
    return by_rule


def catalog_rows(
    models: Iterable[Model], deployments: Iterable[Deployment]
) -> list[dict[str, Any]]:
    """One catalog row per Model, however many Deployments it has.

    The row lists the locations and image keys of the live Deployments as metadata; the
    provider ID stays the stable ``provider_model_id``.
    """
    live: dict[str, list[Deployment]] = {}
    for d in deployments:
        if d.is_live:
            live.setdefault(d.installation_id, []).append(d)
    rows = []
    for m in sorted(models, key=lambda m: m.installation_id):
        ds = sorted(live.get(m.installation_id, []), key=lambda d: d.deployment_id)
        rows.append(
            {
                "installation_id": m.installation_id,
                "provider_model_id": m.provider_model_id,
                "source_key": m.source_key,
                "version": m.desired_version,
                "status": m.aggregate_status.value,
                "locations": sorted({d.location_id for d in ds}),
                "deployments": [
                    {
                        "deployment_id": d.deployment_id,
                        "location_id": d.location_id,
                        "driver_id": d.driver_id,
                        "image_key": d.image_key,
                        "status": d.status.value,
                    }
                    for d in ds
                ],
            }
        )
    return rows
