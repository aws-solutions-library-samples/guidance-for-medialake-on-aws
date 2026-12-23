"""get-asset 1.0.0 — read assets and hand their details to the next step.

Targets come from ``resolve_targets`` (scope asset by default). Per asset, the base read
(``GET /assets/{id}``) gives name, type, lifecycle, ``rev``, representations and relationships.
``include`` only chooses what to put in the output and which extra reads to make: metadata is
``read_asset_metadata``, storage is the accessor's ``get_storage``. ``include`` is never sent to
the route, which accepts a different list.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.service_errors import ServiceRefusedError  # noqa: E402
from medialake_node_core.targets import Target, resolve_targets, to_items  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeTransientError,
    node_handler,
)
from node_middleware.assets import StorageTierRefusedError  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

#: Fixed on purpose: each asset costs one to three sequential service calls in one Lambda.
MAX_ASSETS = 100
INCLUDES = ("metadata", "representations", "relationships", "lifecycle", "storage")


def _text_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = raw.replace("\n", ",").split(",")
    if not isinstance(raw, (list, tuple)):
        return []
    return [s for s in (str(v).strip() for v in raw if v is not None) if s]


def _rep_id(rep: dict[str, Any]) -> str:
    return str(rep.get("representationId") or rep.get("representation_id") or "")


def _read_storage(assets: Any, asset_id: str) -> dict[str, Any]:
    """The accessor's storage read raises plain classes; give them a retry meaning."""
    try:
        return assets.get_storage(asset_id)
    except StorageTierRefusedError as exc:
        raise NodePermanentError(
            f"Storage of asset {asset_id} was refused ({exc.code}): {exc}"
        ) from exc
    except RuntimeError as exc:
        raise NodeTransientError(str(exc)) from exc


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Read each target asset once and return its details."""
    config = ctx.config or {}
    assets = getattr(ctx, "assets", None)
    if assets is None:
        raise NodePermanentError("Asset accessor is not configured on the node context.")

    include = _text_list(config.get("include", ["metadata", "representations"]))
    unknown = [i for i in include if i not in INCLUDES]
    if unknown:
        raise NodePermanentError(f"include must be from {INCLUDES}; got {unknown}.")
    namespaces = _text_list(config.get("namespaces"))
    fail_when_missing = read_flag(config, "fail_when_missing")
    by_representation = str(config.get("scope") or "asset").strip().lower() == "representations"

    targets = resolve_targets(config, inputs.data or {}, assets)
    if not targets:
        if read_flag(config, "fail_when_empty", True):
            raise NodePermanentError(
                "Nothing to read: no items given and the payload names no asset."
            )
        return NodeOutput(data={"assets": [], "items": [], "missing": []})
    by_asset: dict[str, list[Target]] = {}
    for target in targets:
        by_asset.setdefault(target.asset_id, []).append(target)
    if len(by_asset) > MAX_ASSETS:
        raise NodePermanentError(
            f"A step reads at most {MAX_ASSETS} assets; got {len(by_asset)}. Split the items."
        )

    rows: list[dict[str, Any]] = []
    present: list[Target] = []
    missing: list[dict[str, Any]] = []
    for asset_id, asset_targets in by_asset.items():
        try:
            asset = assets.read_asset(asset_id)
        except ServiceRefusedError as exc:
            # shortcut: with scope representations a deleted asset already failed in
            # resolve_targets (it reads the tree to pick); lift that when the layer can skip one.
            if exc.status_code != 404:
                raise
            missing.append({"asset_id": asset_id})
            continue

        held = [r for r in (asset.get("representations") or []) if isinstance(r, dict)]
        held_ids = {_rep_id(r) for r in held}
        picked: set[str] = set()
        if by_representation:
            for target in asset_targets:
                gone = [i for i in target.representation_ids if i not in held_ids]
                missing.extend({"asset_id": asset_id, "representation_id": i} for i in gone)
                kept = tuple(i for i in target.representation_ids if i in held_ids)
                picked.update(kept)
                if kept:
                    present.append(
                        Target(asset_id, kept, target.version_id if len(kept) == 1 else None)
                    )
            held = [r for r in held if _rep_id(r) in picked]
        else:
            present.append(Target(asset_id))

        lifecycle = asset.get("lifecycle") if isinstance(asset.get("lifecycle"), dict) else None
        row: dict[str, Any] = {
            "asset_id": asset_id,
            "name": asset.get("title"),
            "media_type": asset.get("assetType"),
            "lifecycle_state": lifecycle.get("state") if lifecycle else None,
            "rev": asset.get("rev"),
        }
        if "metadata" in include:
            metadata = assets.read_asset_metadata(asset_id).get("metadata") or {}
            if namespaces:
                metadata = {k: v for k, v in metadata.items() if k in namespaces}
            row["metadata"] = metadata
        if "representations" in include:
            row["representations"] = held
        if "relationships" in include:
            row["relationships"] = asset.get("relationships") or []
        if "lifecycle" in include:
            row["lifecycle"] = lifecycle
        if "storage" in include:
            storage = _read_storage(assets, asset_id)
            if by_representation:
                storage = {
                    **storage,
                    "representations": [
                        r
                        for r in (storage.get("representations") or [])
                        if isinstance(r, dict) and _rep_id(r) in picked
                    ],
                }
            row["storage"] = storage
        # An asset with no picked representation left has nothing to report.
        if not by_representation or picked:
            rows.append(row)

    if missing and fail_when_missing:
        sample = ", ".join(
            m["asset_id"] + (f"/{m['representation_id']}" if "representation_id" in m else "")
            for m in missing[:10]
        )
        raise NodePermanentError(
            f"{len(missing)} asset(s) or representation(s) not found: {sample}."
        )

    (ctx.logger or logger).info("get-asset: %d read, %d missing", len(rows), len(missing))
    return NodeOutput(data={"assets": rows, "items": to_items(present), "missing": missing})
