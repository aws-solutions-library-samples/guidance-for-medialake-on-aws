"""Main handler for the create-entity pipeline node (1.2.0).

Creates a canonical entity through the Entity Service (``POST /v1/entities``) via the
middleware ``HttpClient``. The Entity Service validates the entity type, persists the
item and emits ``EntityCreated``.

## 1.2.0: one entity per identity, and an outcome flag.

Every create now sends a ``mintKey``. The Entity Service derives the entity id from it,
so a second create with the same key returns the first entity (200) instead of a
duplicate: across parallel Map iterations, retries and other pipelines. A keyed create
that lands on a merged entity returns its survivor (``resolvedFrom``).

The key comes from :func:`medialake_node_core.entity_identity.choose_identity` under
the type's **resolution policy**:

* ``resolve`` (default for non-person types): the external id, else the name.
* ``corroborate`` (default for person types): the external id, else the name plus the
  first Corroborate With field that has a value. With neither, the mention is created
  under a run-scoped key and flagged ``uncorroborated``, so two people who share a name
  are never merged on the name alone.
* ``create``: never matches; a run-scoped key only.

A **run-scoped key** (``run:{execution}:{step}:{fingerprint}``) still makes a retry of
the same step converge on the entity it already created, which is what makes the node
``item_isolated`` and so allowed inside Map Items. It never converges across runs.

Every result carries ``resolution``: ``outcome`` (``created``, ``converged``,
``merged_redirect``, ``uncorroborated`` or ``skipped``), ``resolved`` (true when the
mention landed on an entity that already existed), ``basis`` and ``identityKey``.

## Map Items

As a Map Items processor the node receives a chunk (``{items: [...], ...}``) and creates
one entity per item, with every source path read relative to the item. It returns
``results`` (one per item, in order) so a ``concat`` reduce lines them up with the
input. An item with no usable name is ``skipped`` rather than failing the chunk.

The ``metadata`` this node carries is the loose V1 entity field, not the versioned
namespace surface (``update-entity-metadata``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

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

from medialake_node_core.entity_identity import (  # noqa: E402
    POLICIES,
    choose_identity,
    default_policy,
    is_resolved,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)
from node_middleware.provenance import produced_by  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_ENTITY_CREATED = "CREATE_ENTITY_ENTITY_CREATED"

#: Most items one chunk may carry. Each is one HTTP call inside the step's timeout.
MAX_CHUNK_ITEMS = 50


def _entities_base_url() -> str:
    """Entity Service base URL — ``ENTITY_SERVICE_URL`` falling back to
    ``ASSET_SERVICE_URL`` (both scope owners sit behind the shared API Gateway)."""
    base = os.environ.get("ENTITY_SERVICE_URL", "") or os.environ.get("ASSET_SERVICE_URL", "")
    if not base:
        raise RuntimeError(
            "create-entity requires ENTITY_SERVICE_URL or ASSET_SERVICE_URL in the environment."
        )
    return base.rstrip("/")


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


def _extract_dict(data: Any, source_path: str | None) -> dict[str, Any]:
    value = _walk(data, source_path)
    return value if isinstance(value, dict) else {}


def _extract_str(data: Any, source_path: str | None) -> str | None:
    value = _walk(data, source_path)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _string_list(value: Any, name: str) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    if not isinstance(value, list):
        raise NodeContractError(f"create-entity: '{name}' must be a list of strings")
    return [str(v).strip() for v in value if str(v).strip()]


def _settings(config: dict[str, Any]) -> dict[str, Any]:
    entity_type_id = config.get("entityTypeId")
    if not entity_type_id:
        raise ValueError("Missing 'entityTypeId' in config.")
    policy = str(config.get("resolution") or "auto")
    if policy == "auto":
        policy = default_policy(entity_type_id)
    if policy not in POLICIES:
        raise NodeContractError(
            f"create-entity: resolution must be auto or one of {POLICIES}, not {policy!r}"
        )
    aliases = config.get("aliases") or []
    if not isinstance(aliases, list):
        raise ValueError("'aliases' must be a JSON array of strings.")
    return {
        "entity_type_id": str(entity_type_id),
        "policy": policy,
        "corroborate_with": _string_list(config.get("corroborateWith"), "corroborateWith"),
        "fields_path": config.get("corroborateSourcePath") or "",
        "external_id_key": str(config.get("externalIdKey") or "").strip() or None,
        "aliases_path": config.get("aliasesSourcePath") or "",
        "aliases": [str(a) for a in aliases],
    }


def _run_key(ctx: NodeContext, item: Any) -> str:
    """A key unique to this step in this run and this item: a retry converges, nothing else."""
    fingerprint = hashlib.sha256(
        json.dumps(item, sort_keys=True, default=str).encode()
    ).hexdigest()[:32]
    return f"run:{ctx.execution_id}:{ctx.instance_id}:{fingerprint}"


def _create_one(
    ctx: NodeContext,
    inputs: NodeInput,
    config: dict[str, Any],
    s: dict[str, Any],
    item: Any,
    *,
    require_name: bool,
) -> dict[str, Any]:
    """Create (or converge on) the entity for one item; return its result row."""
    log = ctx.logger if ctx.logger else logger
    name = _extract_str(item, config.get("nameSourcePath"))
    if not name:
        static_name = config.get("name")
        name = static_name.strip() if isinstance(static_name, str) and static_name.strip() else None
    if not name:
        if require_name:
            raise ValueError(
                "Missing entity name: provide 'name' in config, or a 'nameSourcePath' "
                "that resolves to a non-empty string in inputs.data."
            )
        return {
            "entity_id": "",
            "name": "",
            "resolution": {"outcome": "skipped", "resolved": False, "basis": "unkeyed"},
        }

    external_ids: dict[str, Any] = {
        **(config.get("externalIds") or {}),
        **_extract_dict(item, config.get("externalIdsSourcePath")),
    }
    external_ids = {str(k): str(v) for k, v in external_ids.items() if str(v or "").strip()}
    metadata: dict[str, Any] = {
        **(config.get("metadata") or {}),
        **_extract_dict(item, config.get("sourcePath")),
    }
    aliases = list(s["aliases"])
    extracted_aliases = _walk(item, s["aliases_path"]) if s["aliases_path"] else None
    if isinstance(extracted_aliases, list):
        aliases.extend(str(a) for a in extracted_aliases if str(a or "").strip())
    aliases = list(dict.fromkeys(a for a in aliases if a != name))

    fields_source = _walk(item, s["fields_path"]) if s["fields_path"] else item
    fields = fields_source if isinstance(fields_source, dict) else {}
    choice = choose_identity(
        s["entity_type_id"],
        name,
        policy=s["policy"],
        external_ids=external_ids,
        external_id_key=s["external_id_key"],
        corroborate_with=s["corroborate_with"],
        fields=fields,
    )
    run_scoped = choice.key is None
    mint_key = choice.key or _run_key(ctx, {"name": name, "item": item})

    body: dict[str, Any] = {
        "entityTypeId": s["entity_type_id"],
        "name": name,
        "aliases": aliases,
        "externalIds": external_ids,
        "metadata": metadata,
        "mintKey": mint_key,
        "producedBy": produced_by(ctx, inputs, item if isinstance(item, dict) else None),
    }
    response = ctx.http.post(f"{_entities_base_url()}/v1/entities", json=body)
    if not 200 <= response.status_code < 300:
        try:
            detail = (response.json().get("error") or {}).get("message", "")
        except Exception:  # noqa: BLE001 - the status alone is the error
            detail = ""
        msg = f"Entity create failed with status {response.status_code}."
        raise RuntimeError(f"{msg} {detail}" if detail else msg)

    entity = (response.json() or {}).get("data") or {}
    entity_id = entity.get("entityId") or ""
    if response.status_code == 201 or run_scoped:
        # A run-scoped key converging (200) is this step's own earlier create on retry.
        outcome = "uncorroborated" if choice.uncorroborated else "created"
    elif entity.get("resolvedFrom"):
        outcome = "merged_redirect"
    else:
        outcome = "converged"
    resolution: dict[str, Any] = {
        "outcome": outcome,
        "resolved": is_resolved(outcome),
        "basis": choice.basis,
        "identityKey": choice.key,
    }
    if entity.get("resolvedFrom"):
        resolution["resolvedFrom"] = entity["resolvedFrom"]

    log.info(
        JOURNAL_ENTITY_CREATED,
        extra={
            "journal_event": JOURNAL_ENTITY_CREATED,
            "entity_id": entity_id,
            "entity_type_id": s["entity_type_id"],
            "outcome": outcome,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    return {
        "entity_id": entity_id,
        "entity_type_id": entity.get("entityTypeId") or s["entity_type_id"],
        "name": entity.get("name") or name,
        "entity": entity,
        "resolution": resolution,
    }


def _is_chunk(ctx: NodeContext, data: Any) -> bool:
    return (
        getattr(ctx, "map_block", None) is not None
        and getattr(ctx, "chunk_index", None) is not None
        and isinstance(data, dict)
        and isinstance(data.get("items"), list)
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Create the entity (or, as a Map processor, one entity per chunk item)."""
    config = ctx.config
    s = _settings(config)
    data_payload = inputs.data or {}

    if _is_chunk(ctx, data_payload):
        items = data_payload["items"]
        if len(items) > MAX_CHUNK_ITEMS:
            raise NodeContractError(
                f"create-entity: a chunk of {len(items)} items is more than "
                f"{MAX_CHUNK_ITEMS}; lower Map Items' items per chunk"
            )
        results = [_create_one(ctx, inputs, config, s, item, require_name=False) for item in items]
        counts: dict[str, int] = {}
        for row in results:
            outcome = row["resolution"]["outcome"]
            counts[outcome] = counts.get(outcome, 0) + 1
        return NodeOutput(data={"results": results, "counts": counts})

    row = _create_one(ctx, inputs, config, s, data_payload, require_name=True)
    # entity_id rides top-level so downstream entity nodes resolve it via their
    # inputs.data.entity_id fallback without any sourcePath configuration.
    return NodeOutput(
        data={
            "entity_id": row["entity_id"],
            "entity_created": {
                "entity_id": row["entity_id"],
                "entity_type_id": row["entity_type_id"],
                "name": row["name"],
                "entity": row["entity"],
            },
            "resolution": row["resolution"],
        }
    )
