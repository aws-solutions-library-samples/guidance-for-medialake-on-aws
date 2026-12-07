"""resolve-entity-location — attach a location to an entity automatically.

Triggered by ``EntityCreated`` (``service-event-trigger`` on ``media-lake.entities``,
narrowed with a detail filter such as ``{"entity_type": ["location"]}``), this node:

1. reads the entity to find what to look up (its ``name``, or an existing partial
   ``address``);
2. geocodes that through the entities API's own proxy
   (``GET /v1/entities/geo/geocode``), which is already the sanctioned, IAM-scoped path
   to Amazon Location — this node adds no new provider dependency;
3. decides whether the best candidate may be written UNATTENDED (``resolution.py``,
   pure and separately tested); and
4. writes it with ``PUT /v1/entities/{id}/location`` and ``source=place``, which runs
   the same governed metadata write, provenance rule and grant check a human's save
   does. There is no privileged path here.

## What happens below the confidence bar

Nothing is written, and the candidates are emitted on ``low_confidence`` so the run
records what it saw. That is the requested behaviour for now — discard rather than
guess — and it is deliberately shaped so that routing to a human review later is a new
edge off an already-populated output, not a rewrite of this node.

The node does NOT fail a run when it cannot resolve: an unresolved location is a normal
outcome of a fuzzy lookup, and failing would make a pipeline red for data reasons. It
fails only when something is actually broken (no entity, lookup unavailable, a rejected
write).

## Idempotence

Re-running is safe and, by default, a no-op on an entity that already has a coordinate:
``skipIfResolved`` (default true) exists because the trigger is at-least-once and
because a human's correction must not be silently overwritten by a later replay.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any
from urllib.parse import quote

# Add src to path for sibling module imports
sys.path.insert(0, os.path.dirname(__file__))

# Add node_middleware layer to path if not already available
_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from resolution import (  # noqa: E402
    DEFAULT_MIN_CONFIDENCE,
    DEFAULT_MIN_MARGIN,
    REASON_NO_QUERY,
    resolve,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_RESOLVED = "RESOLVE_ENTITY_LOCATION_RESOLVED"
JOURNAL_UNRESOLVED = "RESOLVE_ENTITY_LOCATION_UNRESOLVED"

#: The namespace-agnostic geo field the write route accepts (it maps this onto whatever
#: the entity type actually calls its geoPoint field).
_COORDINATES = "coordinates"


def _entities_base_url() -> str:
    """Entity Service base URL — ``ENTITY_SERVICE_URL`` falling back to
    ``ASSET_SERVICE_URL`` (both scope owners sit behind the shared API Gateway)."""
    base = os.environ.get("ENTITY_SERVICE_URL", "") or os.environ.get("ASSET_SERVICE_URL", "")
    if not base:
        raise RuntimeError(
            "resolve-entity-location requires ENTITY_SERVICE_URL or ASSET_SERVICE_URL "
            "in the environment."
        )
    return base.rstrip("/")


#: Cap on an unparseable refusal body quoted into the error. A structured refusal is
#: reported field by field instead, so this only bounds a proxy page or similar.
_MAX_RAW_REFUSAL_CHARS = 2000


def _refusal_detail(response: Any) -> str:
    """What the write route said, complete enough to act on.

    A 422 lists one entry per offending field, and every field name starts with the
    namespace id, so a cut at a fixed length showed the namespace and none of the
    field names. A structured error is therefore rendered as its code and message
    plus EVERY ``validationErrors`` entry; anything else falls back to the bounded
    raw text.
    """
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 — any unreadable body falls back to the raw text
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return str(getattr(response, "text", "") or "")[:_MAX_RAW_REFUSAL_CHARS]
    head = f"{error.get('code') or 'ERROR'}: {error.get('message') or ''}".rstrip(": ")
    issues = error.get("validationErrors")
    if not isinstance(issues, list) or not issues:
        return head
    lines = [
        f"{issue.get('field')} [{issue.get('rule')}] {issue.get('message')}"
        if isinstance(issue, dict)
        else str(issue)
        for issue in issues
    ]
    return f"{head} ({len(lines)} validation error(s): " + "; ".join(lines) + ")"


def _walk(data: Any, source_path: str | None) -> Any:
    """Dot-path walk into ``data``; returns the raw value or ``None``."""
    if not source_path:
        return None
    node = data
    for part in source_path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def _entity_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """The entity to resolve: explicit config, a configured path, or the trigger's own
    ``entity_id`` (what ``EntityCreated`` carries)."""
    for candidate in (
        str(config.get("entityId") or "").strip(),
        str(_walk(data, config.get("entityIdSourcePath")) or "").strip(),
        str(data.get("entity_id") or "").strip(),
        str(data.get("entityId") or "").strip(),
    ):
        if candidate:
            return candidate
    raise ValueError(
        "resolve-entity-location could not determine the entity id. Provide "
        "config.entityId, config.entityIdSourcePath, or trigger it from an entity event."
    )


def _float_config(config: dict[str, Any], key: str, default: float) -> float:
    raw = config.get(key)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"'{key}' must be a number between 0 and 1.") from exc


def _existing_coordinate(entity: dict[str, Any]) -> bool:
    """Whether the entity already has a plottable point in any namespace."""
    metadata = entity.get("metadata")
    if not isinstance(metadata, dict):
        return False
    for value in metadata.values():
        if not isinstance(value, dict):
            continue
        point = value.get(_COORDINATES)
        if (
            isinstance(point, dict)
            and point.get("lat") is not None
            and point.get("lon") is not None
        ):
            return True
    return False


def _lookup_query(entity: dict[str, Any], config: dict[str, Any]) -> str:
    """What to geocode. A configured path wins; else an existing address (more specific
    than a name); else the entity's name."""
    configured = _walk(entity, config.get("querySourcePath"))
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    metadata = entity.get("metadata")
    if isinstance(metadata, dict):
        for value in metadata.values():
            if isinstance(value, dict):
                address = value.get("address")
                if isinstance(address, str) and address.strip():
                    return address.strip()
    name = entity.get("name")
    return name.strip() if isinstance(name, str) else ""


def _journal(ctx: NodeContext, log: Any, event: str, **fields: Any) -> None:
    """Emit a journal event the way every other node does — a structured log line with
    ``journal_event`` in ``extra`` (there is no journal API on the context)."""
    log.info(
        event,
        extra={
            "journal_event": event,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
            **fields,
        },
    )


def _unresolved(ctx: NodeContext, entity_id: str, reason: str, resolution: Any) -> NodeOutput:
    """A run that resolved nothing. Not a failure — see the module doc."""
    candidates = [
        {
            "confidence": c.confidence,
            "placeType": c.place_type,
            "address": c.title,
        }
        for c in getattr(resolution, "candidates", ())
    ]
    _journal(
        ctx,
        ctx.logger or logger,
        JOURNAL_UNRESOLVED,
        entity_id=entity_id,
        reason=reason,
        candidate_count=len(candidates),
    )
    logger.info(
        "resolve-entity-location: no write (%s) for %s with %d candidate(s)",
        reason,
        entity_id,
        len(candidates),
    )
    return NodeOutput(
        data={
            "entity_id": entity_id,
            "resolved": False,
            "reason": reason,
            "confidence": getattr(resolution, "confidence", None),
            # Carried so a future "route to review" edge has the options without
            # re-querying the provider.
            "candidates": candidates,
        }
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Resolve and attach an entity's location; emit the outcome either way."""
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}
    base = _entities_base_url()

    entity_id = _entity_id(config, data)
    min_confidence = _float_config(config, "minConfidence", DEFAULT_MIN_CONFIDENCE)
    min_margin = _float_config(config, "minMargin", DEFAULT_MIN_MARGIN)
    skip_if_resolved = config.get("skipIfResolved", True) is not False
    require_name_agreement = config.get("requireNameAgreement", True) is not False
    allowed = config.get("allowedPlaceTypes") or []
    allowed_types = (
        tuple(str(t) for t in allowed if str(t).strip()) if isinstance(allowed, list) else ()
    )

    entity_response = ctx.http.get(f"{base}/v1/entities/{quote(entity_id, safe='')}")
    if entity_response.status_code == 404:
        raise RuntimeError(f"resolve-entity-location: entity '{entity_id}' not found.")
    if not 200 <= entity_response.status_code < 300:
        raise RuntimeError(
            f"resolve-entity-location: reading entity '{entity_id}' returned "
            f"{entity_response.status_code}."
        )
    entity = (entity_response.json() or {}).get("data") or {}

    if skip_if_resolved and _existing_coordinate(entity):
        # At-least-once delivery and human corrections both land here.
        _journal(
            ctx,
            ctx.logger or logger,
            JOURNAL_UNRESOLVED,
            entity_id=entity_id,
            reason="already_resolved",
        )
        return NodeOutput(
            data={
                "entity_id": entity_id,
                "resolved": False,
                "reason": "already_resolved",
                "candidates": [],
            }
        )

    query = _lookup_query(entity, config)
    if not query:
        return _unresolved(ctx, entity_id, REASON_NO_QUERY, None)

    lookup = ctx.http.get(
        f"{base}/v1/entities/geo/geocode",
        params={"q": query, "limit": 5},
    )
    if lookup.status_code in (404, 503):
        # GEO-001/GEO-002: lookup is not deployed or not permitted. That is an
        # environment fault, not a data outcome, so it fails loudly.
        raise RuntimeError(
            f"resolve-entity-location: location lookup unavailable "
            f"({lookup.status_code}) — check the geo-places grant."
        )
    if not 200 <= lookup.status_code < 300:
        raise RuntimeError(f"resolve-entity-location: geocode returned {lookup.status_code}.")
    items = ((lookup.json() or {}).get("data") or {}).get("items") or []

    resolution = resolve(
        query,
        items,
        min_confidence=min_confidence,
        min_margin=min_margin,
        allowed_place_types=allowed_types,
        require_name_agreement=require_name_agreement,
    )
    if not resolution.resolved:
        return _unresolved(ctx, entity_id, resolution.reason, resolution)

    # ``createdByRunId`` is what makes this an UNATTENDED write rather than a
    # human's save: the route verifies the run against the pipelines domain and
    # then writes on the PIPELINE's authority (its declared write targets were
    # grant-checked when the pipeline was saved), instead of demanding that this
    # node's service principal hold a broad location-namespace grant. Naming the
    # run is a claim; the route does the verifying.
    write = ctx.http.put(
        f"{base}/v1/entities/{quote(entity_id, safe='')}/location",
        json={**resolution.write, "createdByRunId": ctx.node_run_id},
    )
    if not 200 <= write.status_code < 300:
        # A refused write is a real failure: the node was confident, and the platform
        # said no (a missing grant, a type with no geoPoint field, a validation error).
        # Swallowing it would leave a pipeline green with nothing written.
        raise RuntimeError(
            f"resolve-entity-location: writing the location returned "
            f"{write.status_code}: {_refusal_detail(write)}"
        )

    written = ((write.json() or {}).get("data") or {}).get("location") or {}
    _journal(
        ctx,
        ctx.logger or logger,
        JOURNAL_RESOLVED,
        entity_id=entity_id,
        confidence=resolution.confidence,
        place_type=(resolution.candidates[0].place_type if resolution.candidates else None),
    )
    logger.info(
        "resolve-entity-location: wrote a location for %s (confidence %.3f)",
        entity_id,
        resolution.confidence or 0.0,
    )
    return NodeOutput(
        data={
            "entity_id": entity_id,
            "resolved": True,
            "reason": "resolved",
            "confidence": resolution.confidence,
            "query": query,
            "location": written,
        }
    )
