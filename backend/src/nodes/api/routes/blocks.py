"""Block API routes for the Nodes Service.

A block is a saved subgraph — see ``domain.blocks``. Four routes:

    GET    /nodes/blocks             caller-scoped list (system + own tenant)
    GET    /nodes/blocks/<block_id>  one block, tombstones readable for provenance
    POST   /nodes/blocks             save a selection as a tenant block
    DELETE /nodes/blocks/<block_id>  tombstone a tenant block

``/nodes/blocks`` is a static sub-resource and MUST be imported before the
dynamic ``/nodes/<node_id>`` route, exactly as ``/nodes/presets`` is — see the
import order in ``handler.py``.

System blocks reject every API write; the catalog seeder is their only writer,
as with system presets.

Module-level imports MUST remain side-effect-free; SDK constructors live inside
``_get_*()`` factories so cold starts finish before the first network call.
"""

from __future__ import annotations

from typing import Any

from app import app, tracer
from aws_lambda_powertools import Logger
from domain.blocks import (
    Block,
    BlockMember,
    BlockOrigin,
    SaveBlockRequest,
    UpdateBlockRequest,
    derive_ports,
    rebase_positions,
)
from domain.events import BlockCreated, BlockDeleted
from infra.block_repository import BlockConflictError, BlockRepository, generate_block_id
from infra.repositories import NodeRepository

from shared_utilities import (
    error_response,
    get_current_context,
    parse_request_body,
)
from shared_utilities import json_response as _base_json_response
from shared_utilities.events import publish_event

logger = Logger(child=True)

# Member `configuration` is opaque user data keyed by manifest field names, which
# the default serializer would camelCase. Same guard as presets. `translations` maps
# locales to text paths that hold member and preset ids.
_PRESERVE = frozenset({"configuration", "faceOverrides", "face_overrides", "translations"})


def json_response(*args: Any, **kwargs: Any):
    kwargs.setdefault("preserve_keys", _PRESERVE)
    return _base_json_response(*args, **kwargs)


_repo: BlockRepository | None = None
_nodes: NodeRepository | None = None


def _get_repo() -> BlockRepository:
    global _repo  # noqa: PLW0603
    if _repo is None:
        _repo = BlockRepository()
    return _repo


def _get_nodes() -> NodeRepository:
    global _nodes  # noqa: PLW0603
    if _nodes is None:
        _nodes = NodeRepository()
    return _nodes


def _handles_for(node_type: str, version: str) -> tuple[list[dict], list[dict]]:
    """Input/output handles of a catalog node version, for ``derive_ports``."""
    nv = _get_nodes().get_version(node_type, version)
    if nv is None:
        return [], []
    conns = nv.connections if isinstance(nv.connections, dict) else nv.connections.model_dump()
    ins = [
        {"name": h["name"], "kinds": h.get("kinds") or [], "label": h.get("label", "")}
        for h in (conns.get("inputs") or [])
    ]
    outs = [
        {"name": h["name"], "kinds": h.get("kinds") or [], "label": h.get("label", "")}
        for h in (conns.get("outputs") or [])
    ]
    return ins, outs


def _publish_event_safe(event: Any) -> None:
    try:
        publish_event(event)
    except Exception:  # noqa: BLE001 — never fail the write on the bus
        logger.warning("block event publish failed", extra={"detail_type": event.detail_type})


def _unknown_members(members: list[BlockMember]) -> list[str]:
    """Member node versions the catalog cannot resolve. A block naming one would
    fail on every canvas it is dropped on, so save and update both refuse it."""
    return [
        f"{m.node_type}@{m.version}"
        for m in members
        if _get_nodes().get_version(m.node_type, m.version) is None
    ]


def _unknown_members_response(missing: list[str]):
    return error_response(
        status_code=422,
        code="BLOCK_002_UNKNOWN_MEMBER",
        message=f"Member node version(s) not in the catalog: {', '.join(missing)}",
    )


@app.get("/nodes/blocks")
@tracer.capture_method
def list_blocks():
    """System blocks plus the caller tenant's own, system first then by name."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    include_deprecated = params.get("includeDeprecated", "false").lower() == "true"
    blocks = _get_repo().list_blocks(tenant_id=ctx.tenant_id, include_deprecated=include_deprecated)
    return json_response(data={"items": [b.model_dump(mode="json") for b in blocks]})


@app.get("/nodes/blocks/<block_id>")
@tracer.capture_method
def get_block(block_id: str):
    """One block. A tombstone IS returned, flagged, so provenance can say
    "Async transcode (deleted)" rather than "source no longer available"."""
    ctx = get_current_context()
    block = _get_repo().get_block(block_id, tenant_id=ctx.tenant_id, include_deleted=True)
    if block is None:
        return error_response(
            status_code=404, code="BLOCK_001_NOT_FOUND", message=f"Block '{block_id}' not found"
        )
    return json_response(data=block.model_dump(mode="json"))


@app.post("/nodes/blocks")
@tracer.capture_method
def save_block():
    """Save a selection as a tenant block.

    Every member must name a node version that exists in the catalog — a block
    that references a node nobody can resolve would drop as an error on every
    canvas. Positions are re-based to the selection's top-left; Needs/Gives are
    derived against the catalog, never trusted from the client.
    """
    ctx = get_current_context()
    body = parse_request_body(app, SaveBlockRequest)

    missing = _unknown_members(body.members)
    if missing:
        return _unknown_members_response(missing)

    members = rebase_positions(body.members)
    inputs, outputs = derive_ports(members, body.edges, _handles_for)
    block = Block(
        block_id=generate_block_id(body.name),
        name=body.name,
        description=body.description,
        icon=body.icon,
        tags=body.tags,
        category=body.category,
        members=members,
        edges=body.edges,
        inputs=inputs,
        outputs=outputs,
        origin=BlockOrigin.TENANT,
        created_by=ctx.user_id,
    )
    try:
        saved = _get_repo().create_tenant_block(block, tenant_id=ctx.tenant_id)
    except BlockConflictError as exc:
        return error_response(status_code=409, code="BLOCK_003_CONFLICT", message=str(exc))

    _publish_event_safe(
        BlockCreated(
            block_id=saved.block_id,
            origin=saved.origin.value,
            name=saved.name,
            member_count=len(saved.members),
            tenant_id=ctx.tenant_id,
        )
    )
    return json_response(data=saved.model_dump(mode="json"), status_code=201)


@app.delete("/nodes/blocks/<block_id>")
@tracer.capture_method
def delete_block(block_id: str):
    """Tombstone a tenant block. System blocks are not deletable through the API."""
    ctx = get_current_context()
    repo = _get_repo()
    existing = repo.get_block(block_id, tenant_id=ctx.tenant_id)
    if existing is None:
        return error_response(
            status_code=404, code="BLOCK_001_NOT_FOUND", message=f"Block '{block_id}' not found"
        )
    if existing.origin != BlockOrigin.TENANT:
        return error_response(
            status_code=403,
            code="BLOCK_004_IMMUTABLE",
            message="System blocks are managed by the catalog and cannot be deleted here",
        )
    if not repo.delete_tenant_block(block_id, tenant_id=ctx.tenant_id):
        return error_response(
            status_code=404, code="BLOCK_001_NOT_FOUND", message=f"Block '{block_id}' not found"
        )
    _publish_event_safe(BlockDeleted(block_id=block_id, tenant_id=ctx.tenant_id))
    return json_response(data={"blockId": block_id, "deleted": True})


@app.patch("/nodes/blocks/<block_id>")
@tracer.capture_method
def update_block(block_id: str):
    """Rename, re-describe, re-tag, set presets, or save a new selection over a
    tenant block. System blocks refuse, as for delete.

    Replacing members re-runs everything save does — the catalog check, the
    re-base, the Needs/Gives derivation — so an update can never produce a block
    that save would have refused. Existing presets are kept only when every
    member they name still exists; a preset naming a member the new selection
    dropped would apply to nothing.
    """
    ctx = get_current_context()
    body = parse_request_body(app, UpdateBlockRequest)
    repo = _get_repo()
    existing = repo.get_block(block_id, tenant_id=ctx.tenant_id)
    if existing is None:
        return error_response(
            status_code=404, code="BLOCK_001_NOT_FOUND", message=f"Block '{block_id}' not found"
        )
    if existing.origin != BlockOrigin.TENANT:
        return error_response(
            status_code=403,
            code="BLOCK_004_IMMUTABLE",
            message="System blocks are managed by the catalog and cannot be edited here",
        )

    data = existing.model_dump()
    for field in ("name", "description", "icon", "tags", "category"):
        value = getattr(body, field)
        if value is not None:
            data[field] = value
    if body.members is not None:
        missing = _unknown_members(body.members)
        if missing:
            return _unknown_members_response(missing)
        members = rebase_positions(body.members)
        edges = body.edges or []
        inputs, outputs = derive_ports(members, edges, _handles_for)
        member_ids = {m.member_id for m in members}
        data.update(
            members=[m.model_dump() for m in members],
            edges=[e.model_dump() for e in edges],
            inputs=[p.model_dump() for p in inputs],
            outputs=[p.model_dump() for p in outputs],
            presets=[p for p in data.get("presets", []) if set(p.get("members", {})) <= member_ids],
        )
    if body.presets is not None:
        data["presets"] = [p.model_dump() for p in body.presets]

    try:
        block = Block.model_validate(data)
    except ValueError as exc:
        return error_response(status_code=422, code="BLOCK_005_INVALID", message=str(exc))
    try:
        saved = repo.update_tenant_block(
            block, tenant_id=ctx.tenant_id, expected_revision=body.expected_revision
        )
    except BlockConflictError as exc:
        return error_response(status_code=409, code="BLOCK_003_CONFLICT", message=str(exc))
    if saved is None:
        return error_response(
            status_code=404, code="BLOCK_001_NOT_FOUND", message=f"Block '{block_id}' not found"
        )
    return json_response(data=saved.model_dump(mode="json"))
