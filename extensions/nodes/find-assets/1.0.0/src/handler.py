"""find-assets 1.0.0 — look assets up by checksum, storage location or identifier.

Each value is one lookup through ``ctx.assets``. The service answers what it holds: a 404 is
"nothing here" and goes to ``missing``; a quarantined duplicate has no asset yet and goes to
``pending_review``; every other refusal (an unknown root is a 422) fails the step, typed.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.targets import to_items  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

MODES = ("checksum", "location", "identifier")
ALGORITHM = "CRC64NVME"
# shortcut: one call per value, in sequence; a few hundred values fit the 300 s step,
# upgrade to a bulk route when the service offers one for checksums and locations.
MAX_VALUES = 500


def _values(raw: Any, label: str) -> list[str]:
    """A list (or newline-separated text) of values, trimmed and de-duplicated in order.

    Not set (missing, ``None`` or blank text) is a setup error. Given but empty (``[]``, a
    list of blanks) means nothing to look up: no item, routed ``not_found``, the same rule
    as an empty ``items``.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise NodePermanentError(f"No {label} to look up.")
    if isinstance(raw, str):
        raw = raw.splitlines()
    if not isinstance(raw, (list, tuple)):
        raise NodePermanentError(f"{label} must be a list of values.")
    values = list(dict.fromkeys(str(v).strip() for v in raw if v is not None and str(v).strip()))
    if len(values) > MAX_VALUES:
        raise NodePermanentError(f"At most {MAX_VALUES} {label} a step; got {len(values)}.")
    return values


def _hit(found: dict[str, Any]) -> dict[str, Any]:
    return {"assetId": found.get("assetId"), "representationId": found.get("representationId")}


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001
    """Run the lookups and route to ``found`` or ``not_found``."""
    config = ctx.config or {}
    assets = getattr(ctx, "assets", None)
    if assets is None:
        raise NodePermanentError("Asset accessor is not configured on the node context.")

    mode = str(config.get("mode") or "").strip().lower()
    if mode not in MODES:
        raise NodePermanentError(f"mode must be one of {MODES}; got {mode!r}.")

    found: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []

    if mode == "checksum":
        algorithm = str(config.get("algorithm") or ALGORITHM).strip()
        if algorithm != ALGORITHM:
            raise NodePermanentError(
                f"Only {ALGORITHM} checksums can be looked up; got {algorithm!r}."
            )
        for value in _values(config.get("checksums"), "checksums"):
            hit = assets.find_by_checksum(value, algorithm=algorithm)
            if hit and hit.get("assetId"):
                found.append(_hit(hit))
            else:
                missing.append({"mode": mode, "value": value})
    elif mode == "location":
        root_id = str(config.get("root_id") or "").strip()
        key = str(config.get("key") or "")
        if not root_id or not key:
            raise NodePermanentError("A location lookup needs both root_id and key.")
        hit = assets.find_by_location(root_id, key)
        if hit and hit.get("pendingReview"):
            pending.append({"root_id": root_id, "key": key, "candidate_id": hit.get("candidateId")})
        elif hit and hit.get("assetId"):
            found.append(_hit(hit))
        else:
            missing.append({"mode": mode, "value": key, "root_id": root_id, "key": key})
    else:
        scope = str(config.get("identifier_scope") or "").strip()
        if not scope:
            raise NodePermanentError("An identifier lookup needs identifier_scope.")
        for value in _values(config.get("identifiers"), "identifiers"):
            asset_ids = assets.find_by_identifier(scope, value)
            if asset_ids:
                found.extend({"assetId": a} for a in asset_ids)
            else:
                missing.append({"mode": mode, "value": value, "scope": scope})

    if (missing or pending) and read_flag(config, "fail_when_missing"):
        sample = [m.get("value") for m in missing[:5]] + [
            f"{p['root_id']}:{p['key']} (pending review)" for p in pending[:5]
        ]
        raise NodePermanentError(
            f"{len(missing) + len(pending)} lookup(s) found no asset: {', '.join(map(str, sample))}."
        )

    items = to_items(found)
    (ctx.logger or logger).info(
        "find-assets: %s lookups, %d found, %d missing, %d pending review",
        mode,
        len(items),
        len(missing),
        len(pending),
    )
    data = {"items": items, "missing": missing, "pending_review": pending}
    # Literal keys: the exclusive-output registry test reads them from the source.
    if items:
        return NodeOutput(data=data, routing_key="found")
    return NodeOutput(data=data, routing_key="not_found")
