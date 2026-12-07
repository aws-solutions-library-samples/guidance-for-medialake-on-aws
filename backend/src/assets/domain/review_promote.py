"""Approved review → publish the lane version it reviewed.

When a review is approved, every lane held for that review moves ``production`` to the
version the hold names (the version the review pinned), and the hold is cleared. A lane
whose hold names another review (it was sent for review again since) is left alone, so a
late approval of an older review cannot publish over a newer one.

Shared by the review-decision worker; the promote route keeps its own copy of the repoint
because it also carries the HTTP-only gates (four-eyes, namespace degradation).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger
from domain.events import KEEP_NULL, make_metadata_event

__all__ = ["PromotedLane", "promote_held_lanes"]

logger = Logger()


@dataclass(frozen=True)
class PromotedLane:
    asset_id: str
    namespace: str
    version: int


def promote_held_lanes(
    *,
    lanes: Any,
    repository: Any,
    tenant_id: str,
    review_id: str,
    asset_ids: tuple[str, ...],
    namespaces: dict[str, int],
    decided_by: str,
    now: str,
    publish: Callable[[Any], Any],
    keep_hold_errors: tuple[type[Exception], ...] = (),
    already_applied_errors: tuple[type[Exception], ...] = (),
) -> list[PromotedLane]:
    """Promote each held lane of ``asset_ids`` × ``namespaces`` whose hold is ``review_id``.

    ``lanes`` is the chunk-keyed lane store (``infra.lane_repository.LaneRepository``):
    the hold lives on the lane's ``STATE`` and the reviewed version is a pending version
    on it. ``repository`` reads the asset's core for its analysis retention.

    The store's exceptions come from the caller so this module imports no adapter:
    ``keep_hold_errors`` (the rows moved, or the version is too large for one
    transaction: a retry cannot succeed, so the hold stays for a person) and
    ``already_applied_errors`` (the version is no longer pending: clear the hold only).
    """

    promoted: list[PromotedLane] = []
    for asset_id in asset_ids:
        for namespace in namespaces:
            state = lanes.get_state(tenant_id, asset_id, namespace)
            hold = getattr(state, "review_hold", None) if state is not None else None
            if not isinstance(hold, dict) or str(hold.get("review_id") or "") != review_id:
                continue
            version = int(hold.get("version") or 0)
            if not version:
                continue
            record = lanes.get_version(tenant_id, asset_id, namespace, version)
            if record is None:
                continue
            author = {"id": decided_by or f"review:{review_id}", "type": "user"}
            to_version: int | None = None
            if record.get("outcome") in ("pending", "open"):
                try:
                    result = lanes.promote(
                        tenant_id, asset_id, namespace, version, author=author, now=now
                    )
                except keep_hold_errors:
                    logger.warning(
                        "Reviewed version could not be promoted; the hold stays",
                        extra={
                            "review_id": review_id,
                            "asset_id": asset_id,
                            "namespace": namespace,
                            "version": version,
                        },
                    )
                    continue
                except already_applied_errors:
                    result = None
                if result is not None and result.changed:
                    core = repository.find_meta_core(tenant_id, asset_id) or {}
                    seconds = core.get("analysis_retention_seconds")
                    lanes.after_production_change(
                        tenant_id,
                        asset_id,
                        namespace,
                        result.chunks,
                        retention_ms=int(seconds) * 1000 if seconds else None,
                    )
                    to_version = result.version
            lanes.clear_review_hold(tenant_id, asset_id, namespace, review_id)
            if to_version is not None:
                publish(
                    make_metadata_event(
                        "alias_moved",
                        {
                            "tenant_id": tenant_id,
                            "scope": "asset",
                            "grain": "segment",
                            "resource_id": namespace,
                            "asset_id": asset_id,
                            "namespace": namespace,
                            "alias": "production",
                            "action": "promoted",
                            # Required by the contract; a lane's production is per chunk,
                            # so there is no single version it pointed at before.
                            "from_version": KEEP_NULL,
                            "to_version": to_version,
                            "actor": {
                                "type": "human",
                                "id": decided_by or f"review:{review_id}",
                                "principal_type": "user",
                            },
                            "reason": f"review {review_id} approved",
                            "at": now,
                        },
                    )
                )
                promoted.append(PromotedLane(asset_id, namespace, to_version))
    return promoted
