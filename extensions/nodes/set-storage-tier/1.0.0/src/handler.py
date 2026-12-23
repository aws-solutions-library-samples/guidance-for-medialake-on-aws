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

What to move is picked by the shared ``items`` / ``scope`` / ``purposes`` /
``representation_ids`` settings (``medialake_node_core.targets``). By default only the
source file moves; ``scope: asset`` expands to every representation, proxies included, and
the node sends explicit representation entries.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.step_keys import step_key  # noqa: E402
from medialake_node_core.targets import resolve_targets  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeTransientError,
    node_handler,
)
from node_middleware.assets import StorageTierRefusedError  # noqa: E402

__all__ = ["handler", "bulk_request_id"]

logger = logging.getLogger(__name__)

PRESENTATION_KEYS = frozenset({"label"})
MAX_ITEMS = 10_000
TIERS = ("online", "nearline", "offline")

JOURNAL_PLACEMENT_REQUESTED = "STORAGE_PLACEMENT_REQUESTED"


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def _refusal(item: dict[str, Any], reason: str, message: str) -> dict[str, Any]:
    return {
        "asset_id": item["assetId"],
        "representation_id": item["representationId"],
        "reason": reason,
        "message": message,
    }


class _OneReadPerAsset:
    """The asset accessor, reading each asset's representations once per step.

    ``resolve_targets`` and the not-on-its-asset check both read them; without this memo a
    step would read every asset twice. Everything else passes through.
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self._reps: dict[str, Any] = {}

    def list_representations(self, asset_id: str) -> Any:
        if asset_id not in self._reps:
            self._reps[asset_id] = self._inner.list_representations(asset_id)
        return self._reps[asset_id]

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _count(summary: dict[str, Any], name: str) -> int:
    """One count from the route's ``summary``, in either key spelling (snake or camel)."""
    camel = name.split("_")[0] + "".join(w.title() for w in name.split("_")[1:])
    value = summary.get(name, summary.get(camel, 0))
    return int(value or 0)


def _not_on_their_asset(assets: Any, items: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    """Items whose representation is not one of their asset's, with the message to give.

    An item can carry another asset's representation id (a wired list built by hand).
    ``list_representations`` is read once per asset; resolve_targets has usually read it
    already for the same assets.
    """
    held: dict[str, set[str]] = {}
    found: dict[tuple[str, str], str] = {}
    for item in items:
        asset_id, rep_id = item["assetId"], item["representationId"]
        if asset_id not in held:
            held[asset_id] = {
                str(r.get("representationId") or r.get("representation_id") or "")
                for r in assets.list_representations(asset_id) or []
                if isinstance(r, dict)
            }
        if rep_id not in held[asset_id]:
            found[(asset_id, rep_id)] = (
                f"Representation {rep_id} is not on asset {asset_id}; it was not sent."
            )
    return found


def bulk_request_id(execution_id: str, instance_id: str, iteration: str = "") -> str:
    """One id per step instance, Map iteration and execution: a retry re-presents the request.

    ``iteration`` is the Map chunk index, empty outside a Map.
    """
    return step_key("sst-", [execution_id, instance_id, iteration], 24)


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

    assets = getattr(ctx, "assets", None)
    if assets is None:
        raise NodePermanentError("Asset accessor is not configured on the node context.")
    assets = _OneReadPerAsset(assets)
    targets = resolve_targets(
        config,
        data,
        assets,
        default_scope="representations",
        default_purposes=["source/original"],
        expand=True,
    )
    items = [
        {"assetId": e["asset_id"], "representationId": e["representation_id"]}
        for t in targets
        for e in t.entries()
    ]
    if not items:
        if read_flag(config, "fail_when_empty", True):
            raise NodePermanentError(
                "Nothing to move: no items given, and the upstream payload names no asset."
            )
        return NodeOutput(
            data={
                "bulk_id": "",
                "target_storage_class": "",
                "target_tier": "",
                "item_count": 0,
                "queued": 0,
                "already_in_class": 0,
                "already_readable": 0,
                "pending": 0,
                "refused": [],
                "refused_count": 0,
                "reused": False,
                "dry_run": read_flag(config, "dry_run"),
            }
        )
    if len(items) > MAX_ITEMS:
        raise NodePermanentError(
            f"A placement may hold at most {MAX_ITEMS} items; got {len(items)}."
        )

    # No item vanishes. A representation that is not on its item's asset is refused here,
    # with its reason, and not sent: the route answers no outcome for it at all.
    not_on_asset = _not_on_their_asset(assets, items)
    sent = [i for i in items if (i["assetId"], i["representationId"]) not in not_on_asset]

    request_id = bulk_request_id(
        ctx.execution_id, ctx.instance_id, "" if ctx.chunk_index is None else str(ctx.chunk_index)
    )
    dry_run = read_flag(config, "dry_run")
    result: dict[str, Any] = {}
    if sent:
        try:
            result = assets.request_bulk_tier(
                request_id=request_id,
                items=sent,
                tier=tier,
                storage_class=storage_class,
                dry_run=dry_run,
            )
        except StorageTierRefusedError as exc:
            raise NodePermanentError(f"The placement was refused ({exc.code}): {exc}") from exc
        except RuntimeError as exc:
            raise NodeTransientError(str(exc)) from exc

    # No item vanishes: item_count = queued + already_in_class + already_readable + pending
    # + refused_count. A dry run answers per item (``items``); a real run or a reused bulk
    # answers only the bulk's ``summary`` by item status, because a worker decides each item
    # later. Its service-side refusals are a count only (GET /assets/bulk/tier/{id} lists them).
    summary = result.get("summary") if isinstance(result.get("summary"), dict) else {}
    queued = in_class = readable = pending = 0
    refused: list[dict[str, Any]] = [
        _refusal(
            item,
            "REPRESENTATION_NOT_ON_ASSET",
            not_on_asset[(item["assetId"], item["representationId"])],
        )
        for item in items
        if (item["assetId"], item["representationId"]) in not_on_asset
    ]
    service_refused = 0
    if sent and isinstance(result.get("items"), list):
        by_item: dict[tuple[Any, Any], dict[str, Any]] = {}
        for outcome in result["items"]:
            if isinstance(outcome, dict):
                by_item.setdefault(
                    (outcome.get("assetId"), outcome.get("representationId")), outcome
                )
        for item in sent:
            # An outcome that names no representation answers for its asset's item.
            outcome = by_item.get((item["assetId"], item["representationId"])) or by_item.get(
                (item["assetId"], None)
            )
            kind = outcome.get("outcome") if outcome else None
            if kind == "queued":
                queued += 1
            elif kind == "already_in_class":
                in_class += 1
            elif kind == "already_readable":
                readable += 1
            elif kind == "refused":
                refused.append(
                    _refusal(
                        item, str(outcome.get("reason") or ""), str(outcome.get("message") or "")
                    )
                )
            else:
                refused.append(
                    _refusal(
                        item,
                        "NO_OUTCOME",
                        f"The dry run answered no outcome ({kind!r}) for this item.",
                    )
                )
    elif sent:
        # Status mapping (backend tier_bulk): a queued item later turns completed, failed or
        # stalled. completed counts with queued (it was accepted and moved); failed and
        # stalled are refusals; pending is taken and not yet decided.
        queued = _count(summary, "queued") + _count(summary, "completed")
        in_class = _count(summary, "already_in_class")
        readable = _count(summary, "already_readable")
        pending = _count(summary, "pending")
        service_refused = (
            _count(summary, "refused") + _count(summary, "failed") + _count(summary, "stalled")
        )
        counted = queued + in_class + readable + pending + service_refused
        if counted < len(sent) and result.get("reused"):
            # A reused bulk's item rows are read without a consistent read right after they
            # were written, so its counts can lag. The service holds the bulk; retry the step.
            raise NodeTransientError(
                f"The reused bulk counted {counted} of {len(sent)} item(s) so far; retrying."
            )
        if counted != len(sent):
            raise NodeContractError(
                f"The storage tier service counted {counted} item(s) for a placement of "
                f"{len(sent)}; nothing is assumed about the rest."
            )
    refused_count = len(refused) + service_refused
    log.info(
        JOURNAL_PLACEMENT_REQUESTED,
        extra={
            "journal_event": JOURNAL_PLACEMENT_REQUESTED,
            "bulk_id": result.get("bulkId"),
            "target_storage_class": result.get("targetStorageClass"),
            "item_count": len(items),
            "queued": queued,
            "pending": pending,
            "refused_count": refused_count,
            "dry_run": dry_run,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    if refused_count and read_flag(config, "fail_on_refused"):
        reasons = sorted(
            {str(r.get("reason")) for r in refused} | ({"service"} if service_refused else set())
        )
        raise NodePermanentError(
            f"{refused_count} of {len(items)} item(s) were refused ({', '.join(reasons)})."
        )
    return NodeOutput(
        data={
            "bulk_id": str(result.get("bulkId") or ""),
            "target_storage_class": str(result.get("targetStorageClass") or ""),
            "target_tier": str(result.get("targetTier") or ""),
            "item_count": len(items),
            "queued": queued,
            "already_in_class": in_class,
            "already_readable": readable,
            "pending": pending,
            "refused": refused,
            "refused_count": refused_count,
            "reused": bool(result.get("reused", False)),
            "dry_run": dry_run,
        }
    )
