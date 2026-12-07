"""set-storage-tier 1.0.0 — move the run's assets or representations to a storage tier.

``POST /assets/bulk/tier`` takes up to 10,000 items and a
target named either as a **storage tier** (``online`` / ``nearline`` / ``offline``, mapped
to an S3 class by each connector) or as an exact **storage class**. The service decides
every item (``queued`` / ``already_in_class`` / ``refused`` with a reason), queues the
Worker commands, and answers 202 with a bulk id the sweep later completes.

The node acts AS THE SERVICE: a scheduled "move offline 90 days after ingest" has no
user, and ``assets:tier`` is in the ``pipeline-node`` ceiling. The bulk ``requestId`` is
derived from the execution and instance ids, so a retried step hands back the bulk it
already created rather than queueing the same placement twice.

Items come from ``items`` (a ``{{…}}`` reference) or the upstream payload: a batch's
``params.batch.produced``, a ``representations[]`` output, or the trigger's own asset.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeTransientError,
    node_handler,
)
from node_middleware.assets import StorageTierRefusedError  # noqa: E402

__all__ = ["handler", "select_items", "bulk_request_id"]

logger = logging.getLogger(__name__)

PRESENTATION_KEYS = frozenset({"label"})
MAX_ITEMS = 10_000
TIERS = ("online", "nearline", "offline")

JOURNAL_PLACEMENT_REQUESTED = "STORAGE_PLACEMENT_REQUESTED"


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("produced", "representations", "items"):
            if isinstance(value.get(key), list):
                return value[key]
    return []


def select_items(raw_items: Any, *, purposes: list[str] | None) -> list[dict[str, Any]]:
    """Bulk items (``POST /assets/bulk/tier`` wire form) from produced / representation entries.

    An entry is ``{asset_id, representation_id?, purposes?}`` (snake or camel) or a bare
    asset id. With ``purposes``, entries that carry purposes are kept only when they share
    one; entries without purposes are kept. Deduplicated on (asset, representation).
    """
    wanted = {p for p in (purposes or []) if p}
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for entry in _as_list(raw_items):
        if isinstance(entry, str):
            entry = {"asset_id": entry}
        if not isinstance(entry, dict):
            continue
        asset_id = str(entry.get("asset_id") or entry.get("assetId") or "")
        if not asset_id:
            continue
        rep_id = entry.get("representation_id") or entry.get("representationId")
        entry_purposes = {str(p) for p in (entry.get("purposes") or [])}
        if wanted and entry_purposes and not (entry_purposes & wanted):
            continue
        key = (asset_id, str(rep_id or ""))
        if key in seen:
            continue
        seen.add(key)
        item: dict[str, Any] = {"assetId": asset_id}
        if rep_id:
            item["representationId"] = str(rep_id)
        out.append(item)
    return out


def bulk_request_id(execution_id: str, instance_id: str) -> str:
    """One id per step instance per execution: a retry re-presents the same request."""
    digest = hashlib.sha256(f"{execution_id}|{instance_id}".encode()).hexdigest()[:24]
    return f"sst-{digest}"


def _items_from_payload(data: dict[str, Any]) -> Any:
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    batch = params.get("batch") if isinstance(params.get("batch"), dict) else {}
    produced = batch.get("produced") or data.get("representations") or data.get("produced")
    if produced:
        return produced
    subject = data.get("subject") if isinstance(data.get("subject"), dict) else {}
    asset_id = data.get("assetId") or data.get("asset_id") or subject.get("assetId")
    if asset_id:
        rep_id = data.get("representationId") or subject.get("representationId")
        return [{"asset_id": asset_id, **({"representation_id": rep_id} if rep_id else {})}]
    return []


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Request the bulk placement as the service and report the per-item outcomes."""
    log = ctx.logger if ctx.logger else logger
    config = {k: v for k, v in (ctx.config or {}).items() if k not in PRESENTATION_KEYS}
    data = inputs.data or {}

    storage_class = str(config.get("storage_class") or "").strip().upper() or None
    tier = None if storage_class else str(config.get("tier") or "offline").strip().lower()
    if tier is not None and tier not in TIERS:
        raise NodePermanentError(f"'{tier}' is not a storage tier; expected one of {TIERS}.")

    purposes = config.get("purposes") or []
    if isinstance(purposes, str):
        purposes = [p.strip() for p in purposes.split(",") if p.strip()]
    raw_items = config.get("items")
    if raw_items in (None, ""):
        raw_items = _items_from_payload(data)
    items = select_items(raw_items, purposes=list(purposes))
    if not items:
        raise NodePermanentError(
            "Nothing to move: no items matched "
            f"(purposes {list(purposes)!r}), and the upstream payload names no asset."
        )
    if len(items) > MAX_ITEMS:
        raise NodePermanentError(
            f"A placement may hold at most {MAX_ITEMS} items; got {len(items)}."
        )

    assets = getattr(ctx, "assets", None)
    if assets is None:
        raise NodePermanentError("Asset accessor is not configured on the node context.")
    request_id = bulk_request_id(ctx.execution_id, ctx.instance_id)
    dry_run = bool(config.get("dry_run", False))
    try:
        result = assets.request_bulk_tier(
            request_id=request_id,
            items=items,
            tier=tier,
            storage_class=storage_class,
            include_derived=bool(config.get("include_derived", False)),
            dry_run=dry_run,
        )
    except StorageTierRefusedError as exc:
        raise NodePermanentError(f"The placement was refused ({exc.code}): {exc}") from exc
    except RuntimeError as exc:
        raise NodeTransientError(str(exc)) from exc

    outcomes = [i for i in (result.get("items") or []) if isinstance(i, dict)]
    summary = result.get("summary") if isinstance(result.get("summary"), dict) else {}
    refused = [
        {
            "asset_id": i.get("assetId"),
            "representation_id": i.get("representationId"),
            "reason": i.get("reason"),
            "message": i.get("message"),
        }
        for i in outcomes
        if i.get("outcome") == "refused"
    ]
    queued = int(summary.get("queued") or sum(1 for i in outcomes if i.get("outcome") == "queued"))
    in_class = int(
        summary.get("already_in_class")
        or summary.get("alreadyInClass")
        or sum(1 for i in outcomes if i.get("outcome") == "already_in_class")
    )
    log.info(
        JOURNAL_PLACEMENT_REQUESTED,
        extra={
            "journal_event": JOURNAL_PLACEMENT_REQUESTED,
            "bulk_id": result.get("bulkId"),
            "target_storage_class": result.get("targetStorageClass"),
            "item_count": len(items),
            "queued": queued,
            "refused_count": len(refused),
            "dry_run": dry_run,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    if refused and bool(config.get("fail_on_refused", False)):
        reasons = sorted({str(r.get("reason")) for r in refused})
        raise NodePermanentError(
            f"{len(refused)} of {len(items)} item(s) were refused ({', '.join(reasons)})."
        )
    return NodeOutput(
        data={
            "bulk_id": str(result.get("bulkId") or ""),
            "target_storage_class": str(result.get("targetStorageClass") or ""),
            "target_tier": str(result.get("targetTier") or ""),
            "item_count": len(items),
            "queued": queued,
            "already_in_class": in_class,
            "refused": refused,
            "refused_count": len(refused),
            "reused": bool(result.get("reused", False)),
            "dry_run": dry_run,
        }
    )
