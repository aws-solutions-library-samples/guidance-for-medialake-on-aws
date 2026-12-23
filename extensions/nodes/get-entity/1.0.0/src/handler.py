"""get-entity 1.0.0 — read entities by id, with their metadata, links and key art on request.

One ``POST /entities/batch-get`` (1 to 100 ids) answers a summary per id with a typed
``result``: ``found``, ``not_found`` or ``no_access``. Only ``found`` ids are returned as
entities; the others are listed in ``missing`` with that result. A merged entity is
returned as its own row with ``merged_into`` set; it is never followed, so the node
reports what the service holds rather than a survivor it picked.

``include`` asks for more per found entity, through the detail routes:

- ``metadata``: ``GET /entities/{id}`` (the ``metadata`` object of the detail read).
- ``relationships``: ``GET /entities/{id}/relationships``, every page up to a cap.
- ``key_art``: ``GET /entities/{id}/key-art`` (the ``slots`` object).

With ``entity_ids`` empty the node reads the run's entity subject (``ctx.subject_inputs``
refs of kind ``entity``). The node acts as the ``pipeline-node`` service, which holds
``entities:read``.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.service_errors import error_for_response  # noqa: E402
from medialake_node_core.service_urls import ServicePaths, service_url  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler", "requested_ids"]

logger = logging.getLogger(__name__)

SERVICE = "entities"
#: The batch-get route's own limit (``MAX_READ_IDS``).
MAX_ENTITY_IDS = 100
INCLUDES = ("metadata", "relationships", "key_art")
#: The relationships route's largest page.
RELATIONSHIP_PAGE_SIZE = 500
# shortcut: at most 4 pages (2000 links) per entity, so 100 ids stay inside the step
# timeout; `relationships_complete` says when more exist. Upgrade to an artifact if a
# pipeline needs every link of a very large entity.
MAX_RELATIONSHIP_PAGES = 4


def _text_list(value: Any) -> list[str]:
    """A list of non-empty strings from a list, a JSON list string or a comma string."""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                value = json.loads(text)
            except json.JSONDecodeError as exc:
                raise NodePermanentError(f"entity_ids is not a JSON list: {exc}") from exc
        else:
            value = text.split(",")
    if not isinstance(value, list):
        raise NodePermanentError(f"entity_ids must be a list of ids, got {type(value).__name__}.")
    out: list[str] = []
    for raw in value:
        if not isinstance(raw, str):
            raise NodePermanentError(f"entity_ids holds a non-string value: {raw!r}.")
        if raw.strip():
            out.append(raw.strip())
    return out


def _given(value: Any) -> bool:
    """A setting is given unless it is missing, ``None`` or blank text."""
    return value is not None and not (isinstance(value, str) and not value.strip())


def requested_ids(config_ids: Any, subject_inputs: list[dict[str, Any]]) -> list[str]:
    """The ids to read: the configured ones, else the run's entity subjects. De-duplicated.

    Given but empty (``[]``) reads nothing, the same rule as an empty ``items``: it never
    falls back to the run's subject. Only a setting that is not set does.
    """
    ids = _text_list(config_ids)
    if not ids and not _given(config_ids):
        ids = [
            str(ref["entityId"])
            for ref in subject_inputs or []
            if isinstance(ref, dict) and ref.get("kind") == "entity" and ref.get("entityId")
        ]
    return list(dict.fromkeys(ids))


def _includes(value: Any) -> list[str]:
    wanted = _text_list(value) if not isinstance(value, list) else [str(v) for v in value]
    unknown = sorted(set(wanted) - set(INCLUDES))
    if unknown:
        raise NodePermanentError(f"include holds unknown values {unknown}; expected {INCLUDES}.")
    return [i for i in INCLUDES if i in wanted]


def _data(response: Any) -> Any:
    body = response.json()
    return body.get("data") if isinstance(body, dict) else None


def _batch_get(ctx: NodeContext, ids: list[str]) -> list[dict[str, Any]]:
    response = ctx.http.post(
        service_url(ServicePaths.ENTITIES, "batch-get"), json={"entityIds": ids}
    )
    if not 200 <= response.status_code < 300:
        raise error_for_response(response, service=SERVICE, action="batch-get")
    data = _data(response)
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        raise NodePermanentError("entities: batch-get answered without a results list.")
    return [r for r in results if isinstance(r, dict)]


def _get(ctx: NodeContext, sub_path: str, action: str, params: dict | None = None) -> Any:
    response = ctx.http.get(service_url(ServicePaths.ENTITIES, sub_path), params=params)
    if not 200 <= response.status_code < 300:
        raise error_for_response(response, service=SERVICE, action=action)
    return _data(response)


def _relationships(ctx: NodeContext, entity_id: str) -> tuple[list[dict[str, Any]], bool]:
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(MAX_RELATIONSHIP_PAGES):
        params: dict[str, Any] = {"pageSize": RELATIONSHIP_PAGE_SIZE}
        if cursor:
            params["cursor"] = cursor
        data = _get(ctx, f"{entity_id}/relationships", "list relationships", params) or {}
        rows.extend(i for i in (data.get("items") or []) if isinstance(i, dict))
        cursor = (data.get("pagination") or {}).get("nextCursor")
        if not cursor:
            return rows, True
    return rows, False


def _entity(summary: dict[str, Any]) -> dict[str, Any]:
    return {
        "entity_id": summary.get("entityId"),
        "entity_type_id": summary.get("entityTypeId"),
        "name": summary.get("name"),
        "status": summary.get("status"),
        "lifecycle_state": summary.get("lifecycleState"),
        "merged_into": summary.get("mergedInto"),
        "trashed": bool(summary.get("trashed")),
        "thumbnail": summary.get("thumbnail"),
        "thumbnail_asset_type": summary.get("thumbnailAssetType"),
    }


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001 — config-driven
    """Read the entities, add what ``include`` asks for, and route by what was found."""
    config = ctx.config or {}
    ids = requested_ids(config.get("entity_ids"), ctx.subject_inputs)
    if not ids and _given(config.get("entity_ids")):
        data = {"entities": [], "count": 0, "missing": [], "missing_count": 0}
        return NodeOutput(data=data, routing_key="not_found")
    if not ids:
        raise NodePermanentError(
            "No entity to read: entity_ids is empty and the run has no entity subject."
        )
    if len(ids) > MAX_ENTITY_IDS:
        raise NodePermanentError(
            f"At most {MAX_ENTITY_IDS} entity ids per step; got {len(ids)}. "
            "Use Map Items to read more."
        )
    include = _includes(config.get("include"))

    by_id = {str(r.get("entityId")): r for r in _batch_get(ctx, ids)}
    entities: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for entity_id in ids:
        summary = by_id.get(entity_id)
        result = str((summary or {}).get("result") or "not_found")
        if result != "found":
            missing.append({"entity_id": entity_id, "result": result})
            continue
        entity = _entity(summary)
        if "metadata" in include:
            detail = _get(ctx, entity_id, "get entity") or {}
            entity["metadata"] = detail.get("metadata") or {}
        if "relationships" in include:
            rows, complete = _relationships(ctx, entity_id)
            entity["relationships"] = rows
            entity["relationships_complete"] = complete
        if "key_art" in include:
            art = _get(ctx, f"{entity_id}/key-art", "get key art") or {}
            entity["key_art"] = art.get("slots") or {}
        entities.append(entity)

    if missing and read_flag(config, "fail_when_missing"):
        listed = ", ".join(f"{m['entity_id']} ({m['result']})" for m in missing)
        raise NodePermanentError(f"{len(missing)} of {len(ids)} entities not read: {listed}.")

    (ctx.logger or logger).info(
        "ENTITIES_READ",
        extra={
            "requested": len(ids),
            "found": len(entities),
            "missing_count": len(missing),
            "include": include,
        },
    )
    data = {
        "entities": entities,
        "count": len(entities),
        "missing": missing,
        "missing_count": len(missing),
    }
    # Literal keys: the exclusive-output registry test reads them from the source.
    if entities:
        return NodeOutput(data=data, routing_key="entity")
    return NodeOutput(data=data, routing_key="not_found")
