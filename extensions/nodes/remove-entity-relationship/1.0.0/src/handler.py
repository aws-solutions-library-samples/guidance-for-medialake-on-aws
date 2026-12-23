"""remove-entity-relationship 1.0.0: delete relationships of one entity.

Two ways to name what goes, exactly one per step:

* ``relationship_ids``: the ids, for example wired from Get Entity's relationships.
* ``type`` plus ``target_entity_id``: every relationship of that type between the entity and
  that other end (an entity or an asset). They are listed first
  (``GET /entities/{id}/relationships``), then deleted one by one.

Each id is deleted with ``DELETE /entities/{id}/relationships/{rid}``, which removes both
copies of the link. A 404 means the link is already gone: ``unchanged``, so a second run of
the same step writes nothing. The cap is the tenant's ``maxItemsPerStateChange``;
``max_items`` can only lower it. Over it, the step fails before any delete.

A link listed from an entity merged into this one lives under that entity, so it is deleted
through its own entity endpoint.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.entity_state import (  # noqa: E402
    delete_entity_relationship,
    list_entity_relationships,
)
from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.service_errors import ServiceRefusedError  # noqa: E402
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

ASSET_KIND = "asset"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _id_list(value: Any) -> list[str] | None:
    """The ids, de-duplicated; ``None`` when the setting is not given at all."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                value = json.loads(text)
            except json.JSONDecodeError as exc:
                raise NodePermanentError(f"relationship_ids is not a JSON list: {exc}") from exc
        else:
            value = text.split(",")
    if not isinstance(value, list):
        raise NodePermanentError(
            f"relationship_ids must be a list of ids, got {type(value).__name__}."
        )
    out: list[str] = []
    for raw in value:
        if not isinstance(raw, str):
            raise NodePermanentError(f"relationship_ids holds a non-string value: {raw!r}.")
        if raw.strip():
            out.append(raw.strip())
    return list(dict.fromkeys(out))


def _entity_id(config: dict[str, Any], subjects: list[dict[str, Any]]) -> str:
    given = _text(config.get("entity_id"))
    if given:
        return given
    ids = list(
        dict.fromkeys(
            str(ref["entityId"])
            for ref in subjects or []
            if isinstance(ref, dict) and ref.get("kind") == "entity" and ref.get("entityId")
        )
    )
    if len(ids) == 1:
        return ids[0]
    if not ids:
        raise NodePermanentError("No entity: entity_id is empty and the run has no entity subject.")
    raise NodePermanentError(f"entity_id is empty and the run has {len(ids)} entity subjects.")


def _endpoint(entity_id: str, row: dict[str, Any]) -> str:
    """The entity to delete a listed link through: this one, or the merged one it came from."""
    ends = [
        str(row.get(f"{role}Id") or "")
        for role in ("source", "target")
        if row.get(f"{role}Type") != ASSET_KIND
    ]
    if entity_id in ends or not any(ends):
        return entity_id
    return next(e for e in ends if e)


def _entry(rel_id: str, code: str, reason: str) -> dict[str, Any]:
    return {"relationship_id": rel_id, "code": code, "reason": reason}


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001 — config-driven
    """Resolve the links to remove, check the cap, delete each, report each outcome."""
    log = ctx.logger if ctx.logger else logger
    config = ctx.config or {}
    if ctx.http is None:
        raise NodePermanentError("remove-entity-relationship needs ctx.http; none is configured.")
    dry_run = read_flag(config, "dry_run")
    fail_on_refused = read_flag(config, "fail_on_refused")

    entity_id = _entity_id(config, ctx.subject_inputs)
    ids = _id_list(config.get("relationship_ids"))
    rel_type = _text(config.get("type"))
    target = _text(config.get("target_entity_id"))
    if ids is not None and (rel_type or target):
        raise NodePermanentError("Give relationship_ids, or type with target_entity_id, not both.")
    if ids is None and not (rel_type and target):
        raise NodePermanentError(
            "Name what to remove: relationship_ids, or both type and target_entity_id."
        )

    limit = read_pipeline_limits(ctx.http, ctx.tenant_id).max_items_per_state_change
    cap = item_cap(config.get("max_items"), limit)

    changed: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    # rel id -> the entity to delete it through
    plan: dict[str, str] = {}
    if ids is not None:
        if len(ids) > cap:
            raise NodePermanentError(
                f"{len(ids)} relationships is over the limit of {cap} per step "
                f"(tenant limit {limit}). Nothing was changed."
            )
        plan = dict.fromkeys(ids, entity_id)
    else:
        try:
            rows = list_entity_relationships(
                ctx.http, entity_id, relationship_type=rel_type, counterpart_id=target, limit=cap
            )
        except ServiceRefusedError as err:
            if err.status_code != 404:
                raise
            rows = None
            refused.append(_entry("", "NOT_FOUND", f"entity {entity_id} not found"))
        for row in rows or []:
            rel_id = str(row.get("relationshipId") or "")
            if rel_id:
                plan.setdefault(rel_id, _endpoint(entity_id, row))
        if rows is not None and not plan:
            unchanged.append(_entry("", "UNCHANGED", f"no {rel_type} relationship to {target}"))

    if not (plan or refused or unchanged) and read_flag(config, "fail_when_empty", True):
        raise NodePermanentError("Nothing to remove: relationship_ids is empty.")

    for rel_id, through in plan.items():
        if dry_run:
            reason = "listed" if ids is None else "not checked on a dry run"
            changed.append(_entry(rel_id, "WOULD_CHANGE", reason))
            continue
        try:
            deleted = delete_entity_relationship(ctx.http, through, rel_id)
        except ServiceRefusedError as err:
            refused.append(_entry(rel_id, err.code, err.message))
            continue
        if deleted:
            changed.append(_entry(rel_id, "CHANGED", "removed"))
        else:
            unchanged.append(_entry(rel_id, "UNCHANGED", "already gone"))

    log.info(
        "ENTITY_RELATIONSHIPS_REMOVED",
        extra={
            "journal_event": "ENTITY_RELATIONSHIPS_REMOVED",
            "entity_id": entity_id,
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
            f"{len(refused)} relationships were refused ({', '.join(codes)}); "
            f"{len(changed)} removed."
        )
    return NodeOutput(
        data={
            "changed": changed,
            "unchanged": unchanged,
            "refused": refused,
            "changed_count": len(changed),
            "unchanged_count": len(unchanged),
            "refused_count": len(refused),
            "entity_id": entity_id,
            "dry_run": dry_run,
            "relationship_ids": [
                e["relationship_id"] for e in (*changed, *unchanged) if e["relationship_id"]
            ],
        }
    )
