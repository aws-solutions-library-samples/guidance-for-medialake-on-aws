"""remove-asset-relationship 1.0.0: remove relationship edges between assets.

An unattended step that deletes edges with no undo, so the guards come first:

* ``type`` and ``target_asset_id`` are required. There is no "remove every edge of a type".
* The cap is the tenant's ``maxItemsPerStateChange``; ``max_items`` can only lower it. It counts
  source-and-target pairs and is checked before the first call. A failed limit read fails the
  step.
* Each source asset's edges of the type are listed once (the route returns all outgoing edges,
  not paged), instead of reading the route's code-less 400 for several matches.
* Several edges to one target with no ``relationship_id`` are ``AMBIGUOUS`` and nothing is
  removed; the candidate ids are listed. A missing edge is ``unchanged``.
* An edge with a non-empty ``producer`` was written by a producer's set (today only
  ``edl:{id}`` from ``edl-parse``). It is ``PRODUCER_OWNED`` and refused unless
  ``allow_producer_owned`` is on. The route has no such guard itself.

Per-item refusals are results (``refused``), not exceptions. ``fail_on_refused`` fails the
step after every pair was tried. Other service errors (denied, throttled, 5xx) propagate.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.service_errors import ServiceRefusedError  # noqa: E402
from medialake_node_core.targets import resolve_targets, to_items  # noqa: E402
from medialake_node_core.tenant_settings import item_cap, read_pipeline_limits  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

PRESENTATION_KEYS = frozenset({"label"})


def _targets(raw: Any) -> list[str]:
    """The target asset ids: one string or a list of strings, de-duplicated, never empty."""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not all(isinstance(t, str) for t in raw):
        raise NodePermanentError("target_asset_id must be an asset id or a list of asset ids.")
    ids = list(dict.fromkeys(t.strip() for t in raw if t.strip()))
    if not ids:
        raise NodePermanentError("target_asset_id is required: the asset at the other end.")
    return ids


def _entry(asset_id: str, target: str, type_: str, code: str, reason: str, **more: Any):
    return {
        "asset_id": asset_id,
        "target_asset_id": target,
        "type": type_,
        "code": code,
        "reason": reason,
        **more,
    }


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Check the guards, remove each edge, and report every pair's outcome."""
    log = ctx.logger if ctx.logger else logger
    config = {k: v for k, v in (ctx.config or {}).items() if k not in PRESENTATION_KEYS}
    ctx.config = config
    data = inputs.data or {}

    type_ = str(config.get("type") or "").strip()
    if not type_:
        raise NodePermanentError("A relationship type is required.")
    targets = _targets(config.get("target_asset_id"))
    relationship_id = str(config.get("relationship_id") or "").strip() or None
    if relationship_id and len(targets) > 1:
        raise NodePermanentError("relationship_id picks one edge: use it with one target.")
    allow_producer = read_flag(config, "allow_producer_owned")
    dry_run = read_flag(config, "dry_run")
    fail_on_refused = read_flag(config, "fail_on_refused")
    if ctx.assets is None:
        raise NodePermanentError("Asset accessor is not configured on the node context.")

    # The tenant cap. A failed read raises and the step fails before anything is touched.
    limit = read_pipeline_limits(ctx.http, ctx.tenant_id).max_items_per_state_change
    cap = item_cap(config.get("max_items"), limit)

    sources = list(
        dict.fromkeys(
            t.asset_id for t in resolve_targets(config, data, ctx.assets, default_scope="asset")
        )
    )
    if not sources:
        if read_flag(config, "fail_when_empty", True):
            raise NodePermanentError("Nothing to act on: no asset was picked or found upstream.")
        return NodeOutput(data=_output([], [], [], type_, dry_run))
    pairs = len(sources) * len(targets)
    if pairs > cap:
        raise NodePermanentError(
            f"{pairs} edges is over the limit of {cap} per step (tenant limit {limit}). "
            "Nothing was changed."
        )

    changed: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    for source in sources:
        try:
            edges = ctx.assets.list_relationships(source, relationship_type=type_)
        except ServiceRefusedError as err:
            reason = (err.details or {}).get("reason") or err.message or err.code
            refused.extend(_entry(source, t, type_, err.code, str(reason)) for t in targets)
            continue
        for target in targets:
            matches = [
                e
                for e in edges
                if e.get("targetAssetId") == target
                and (relationship_id is None or e.get("relationshipId") == relationship_id)
            ]
            if not matches:
                unchanged.append(_entry(source, target, type_, "NO_SUCH_EDGE", "no such edge"))
                continue
            if len(matches) > 1:
                ids = sorted(str(e.get("relationshipId") or "") for e in matches)
                refused.append(
                    _entry(
                        source,
                        target,
                        type_,
                        "AMBIGUOUS",
                        f"{len(ids)} edges match; set relationship_id",
                        candidates=ids,
                    )
                )
                continue
            edge = matches[0]
            edge_id = str(edge.get("relationshipId") or "")
            producer = str(edge.get("producer") or "")
            if producer and not allow_producer:
                refused.append(
                    _entry(
                        source,
                        target,
                        type_,
                        "PRODUCER_OWNED",
                        f"written by {producer}",
                        relationship_id=edge_id,
                        producer=producer,
                    )
                )
                continue
            more = {"relationship_id": edge_id, "producer": producer}
            if dry_run:
                changed.append(_entry(source, target, type_, "WOULD_CHANGE", "remove", **more))
                continue
            try:
                removed = ctx.assets.remove_relationship(
                    source, target, relationship_type=type_, relationship_id=edge_id or None
                )
            except ServiceRefusedError as err:
                details = err.details or {}
                reason = details.get("reason") or details.get("state") or err.message or err.code
                refused.append(_entry(source, target, type_, err.code, str(reason), **more))
                continue
            if removed is None:
                unchanged.append(_entry(source, target, type_, "UNCHANGED", "already gone", **more))
            else:
                changed.append(_entry(source, target, type_, "CHANGED", "removed", **more))

    log.info(
        "ASSET_RELATIONSHIP_REMOVED",
        extra={
            "journal_event": "ASSET_RELATIONSHIP_REMOVED",
            "type": type_,
            "changed_count": len(changed),
            "unchanged_count": len(unchanged),
            "refused_count": len(refused),
            "dry_run": dry_run,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    if refused and fail_on_refused:
        codes = sorted({str(r["code"]) for r in refused})
        raise NodePermanentError(
            f"{len(refused)} of {pairs} edges were refused ({', '.join(codes)}); "
            f"{len(changed)} changed."
        )
    return NodeOutput(data=_output(changed, unchanged, refused, type_, dry_run))


def _output(changed, unchanged, refused, type_: str, dry_run: bool) -> dict[str, Any]:
    return {
        "changed": changed,
        "unchanged": unchanged,
        "refused": refused,
        "changed_count": len(changed),
        "unchanged_count": len(unchanged),
        "refused_count": len(refused),
        "type": type_,
        "dry_run": dry_run,
        "items": to_items([e["asset_id"] for e in (*changed, *unchanged)]),
    }
