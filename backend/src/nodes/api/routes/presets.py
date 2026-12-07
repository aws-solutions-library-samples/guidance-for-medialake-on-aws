"""Preset API routes for the Nodes Service.

Node-scoped preset CRUD plus the one cross-node read (the caller-scoped
library ``GET /nodes/presets`` — a static sub-resource resolved before
the dynamic ``/nodes/<node_id>`` route, same mechanism as
``field-options``).  v1.2.

Origin rules (enforced here, structurally backed by the repository):

- ``tenant`` — mutable; create/update/delete self-scope to the caller's
  tenant partition; edits bump ``revision`` (optimistic lock).
- ``platform`` — immutable + versioned; every write requires the
  identity-access platform capability (``platform.nodes:manage``,
  AR-P2-7 — never a pipelines-local check).
- ``system`` — rejects ALL API writes; the catalog seeder is the only
  writer.

Module-level imports MUST remain side-effect-free. All AWS SDK
constructors live inside the ``_get_*()`` factories so Lambda cold
starts complete before any first-use network call is made.

"""

from __future__ import annotations

import os
from typing import Any

from app import app, tracer
from aws_lambda_powertools import Logger
from domain.events import (
    NodePresetCreated,
    NodePresetDeleted,
    NodePresetDeprecated,
    NodePresetUpdated,
    NodePresetVersionPublished,
)
from domain.presets import (
    DEFAULT_PRESET_ID,
    CopyPresetRequest,
    CreatePresetRequest,
    NodePreset,
    NodePresetVersion,
    PresetOrigin,
    PublishPresetVersionRequest,
    SaveAsPresetRequest,
    UpdatePresetRequest,
    synthesize_default_preset,
)
from domain.validation import validate_config_against_schema, validate_config_partial
from domain.version_ranges import range_satisfies
from infra.preset_repository import (
    PresetConflictError,
    PresetRepository,
    generate_preset_id,
    preset_sk,
    system_partition,
    tenant_partition,
)
from infra.preset_search_gateway import (
    VALID_SCOPES,
    PresetSearchGateway,
    PresetSearchUnavailableError,
)
from infra.repositories import NodeRepository

from shared_utilities import (
    error_response,
    get_current_context,
    parse_request_body,
)
from shared_utilities import json_response as _base_json_response
from shared_utilities import paginated_response as _base_paginated_response
from shared_utilities.events import publish_event
from shared_utilities.pagination import decode_cursor, encode_cursor
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

# A preset's ``configuration`` is opaque user data keyed by the target node's
# manifest field names (snake_case, e.g. ``target_registration_id``). The
# default response serializer camelCases keys recursively, which would rename
# those required snake keys and make the builder report "1 validation error(s)".
# Preserve the ``configuration`` subtree verbatim on every preset response by
# wrapping the shared helpers so ``preserve_keys`` is always applied.
_CONFIG_PRESERVE_KEYS = frozenset({"configuration"})


def json_response(*args, **kwargs):
    """``shared_utilities.json_response`` with preset ``configuration`` preserved."""
    kwargs.setdefault("preserve_keys", _CONFIG_PRESERVE_KEYS)
    return _base_json_response(*args, **kwargs)


def paginated_response(*args, **kwargs):
    """``shared_utilities.paginated_response`` with preset ``configuration`` preserved."""
    kwargs.setdefault("preserve_keys", _CONFIG_PRESERVE_KEYS)
    return _base_paginated_response(*args, **kwargs)


# Explicit platform capability — a tenant ``*:*`` never satisfies these
# (platform carve-out); only the seeded platform admin qualifies (AR-P2-7).
_PLATFORM_PRESET_SCOPES = (
    "platform.nodes:manage",
    "platform.nodes:*",
    "platform:*",
)

_repo: PresetRepository | None = None
_node_repo: NodeRepository | None = None
_search_gateway: PresetSearchGateway | None = None


def _get_repo() -> PresetRepository:
    """Per-container PresetRepository singleton (lazy boto3)."""
    global _repo
    if _repo is None:
        _repo = PresetRepository()
    return _repo


def _get_node_repo() -> NodeRepository:
    """Per-container NodeRepository singleton (lazy boto3)."""
    global _node_repo
    if _node_repo is None:
        _node_repo = NodeRepository()
    return _node_repo


def _get_search_gateway() -> PresetSearchGateway:
    """Per-container preset search gateway (lazy OpenSearch client).

    No ``ensure_index`` here: this is the READ path, and schema convergence is the
    indexer's job on ITS cold start. A read that tried to create the index would need
    write permissions it should not have, and would turn a search outage into a
    slower search outage.
    """
    global _search_gateway
    if _search_gateway is None:
        _search_gateway = PresetSearchGateway()
    return _search_gateway


def _is_platform_admin() -> bool:
    ctx = get_current_context()
    return ctx.has_any_permission(*_PLATFORM_PRESET_SCOPES)


def _serialize(preset: NodePreset) -> dict[str, Any]:
    return preset.model_dump(mode="json")


def _validation_failed_response(result) -> Any:
    """422 contract with field-level errors."""
    return error_response(
        status_code=422,
        code="PRESET_003_INVALID_CONFIGURATION",
        message="Preset configuration does not validate against the node version's configSchema",
        details=[{"field": e.field, "message": e.message, "code": e.code} for e in result.errors],
    )


def _validate_preset_config(
    node_id: str,
    target_node_version: str,
    configuration: dict[str, Any],
    partial: bool,
):
    """Validate a preset configuration against the target node version's schema.

    Returns ``(error_response | None, node_version | None)``. A
    validation failure persists nothing — the caller returns the error
    before any repository write.
    """
    node_repo = _get_node_repo()
    version = node_repo.get_version(node_id, target_node_version)
    if version is None:
        return (
            error_response(
                status_code=404,
                code="NODE_002_VERSION_NOT_FOUND",
                message=f"Version '{target_node_version}' not found for node '{node_id}'",
            ),
            None,
        )
    if partial:
        result = validate_config_partial(configuration, version.config_schema)
    else:
        result = validate_config_against_schema(configuration, version.config_schema)
    if not result.valid:
        return (_validation_failed_response(result), version)
    return (None, version)


def _pointer_vanished(node_id: str, preset_id: str) -> Any:
    """404 for a pointer that disappeared between the read and the write.

    ``set_deprecated`` returns ``None`` when its conditional write finds no item.
    Both PATCH branches used to hand that straight to ``_serialize``, which raised
    ``AttributeError`` and surfaced as a 500 — a server fault reported for what is
    simply a preset that is no longer there.
    """
    return error_response(
        status_code=404,
        code="PRESET_002_NOT_FOUND",
        message=f"Preset '{preset_id}' not found for node '{node_id}'",
    )


def _apply_governance_patch(
    repo,
    node_id: str,
    preset_id: str,
    preset: NodePreset,
    body: UpdatePresetRequest,
    tenant_id: str,
) -> tuple[Any | None, NodePreset, bool]:
    """Apply the two metadata-governance fields to a shared-plane preset.

    Shared by the ``system`` and ``platform`` branches because the WRITE is identical
    on both — only the answer to "you asked for nothing mutable" differs, which is why
    that decision stays with the caller via ``touched``.

    The sunset is applied BEFORE the deprecated toggle so one PATCH can do both
    ("withdraw it, and say when support ends"), which is the realistic call. The two
    are otherwise independent: a sunset is useful precisely while the preset is still
    selectable, so it is not derived from ``deprecated`` and does not imply it.

    Returns ``(terminal_response_or_None, preset, touched)``. The response is only
    ever a 404 for a pointer that vanished between the read and the write.
    """
    updated = preset
    touched = False
    if body.sunset_at is not None:
        result = repo.set_sunset(
            node_id,
            preset_id,
            sunset_at=body.sunset_at,
            sunset_note=body.sunset_note,
        )
        if result is None:
            return _pointer_vanished(node_id, preset_id), updated, False
        updated, touched = result, True
    if body.deprecated is not None:
        result = repo.set_deprecated(node_id, preset_id, body.deprecated)
        if result is None:
            return _pointer_vanished(node_id, preset_id), updated, False
        updated, touched = result, True
        if body.deprecated:
            _publish_event_safe(
                NodePresetDeprecated(
                    preset_id=preset_id,
                    node_id=node_id,
                    origin=preset.origin.value,
                    tenant_id=tenant_id,
                )
            )
    return None, updated, touched


def _publish_event_safe(event) -> None:
    """Publish a preset domain event without letting telemetry fail the request.

    ``publish_event`` returns ``None`` when the bus name is unset and swallows every
    publish exception internally, so the ``except`` below can effectively never fire
    and the RETURN VALUE is the only signal there is. Reading it makes a suppressed
    event visible in logs rather than indistinguishable from a successful one
    — which matters here because these events are the only record that a
    preset changed: nothing else writes an audit row for preset mutations.
    """
    try:
        event_id = publish_event(event)
    except Exception:
        logger.exception("Failed to publish preset event")
        return

    if event_id is None:
        logger.warning(
            "Preset event suppressed — no event published",
            extra={
                "detail_type": getattr(event, "detail_type", "unknown"),
                "preset_id": getattr(event, "preset_id", None),
                "node_id": getattr(event, "node_id", None),
                # An unset EVENT_BUS_NAME makes publish_event a no-op; naming the
                # likely cause saves the next reader a trip through the layer.
                "event_bus_configured": bool(os.environ.get("EVENT_BUS_NAME", "")),
            },
        )


# ---------------------------------------------------------------------------
# Cross-node library (the ONE cross-node read — static route, resolved
# before the dynamic /nodes/<node_id> routes)
# ---------------------------------------------------------------------------


@app.get("/nodes/presets")
@tracer.capture_method
def list_preset_library():
    """Caller-scoped cross-node preset library.

    Served by OpenSearch (``nodes-presets``), which is what makes search, sort and
    the ``scope=all`` merge possible at all — the DynamoDB path could do none of the
    three, because one partition query cannot span a tenant partition and the shared
    catalog, ``Limit`` applies before the filter, and there is no text index.

    Params:
      ``scope``     ``mine`` (default) | ``shared`` | ``all``
      ``search``    relevance over name^3 / tags^2 / description / node_id
      ``origin``    comma-separated ``system,platform,tenant``
      ``nodeId``    comma-separated node types (OR-ed)
      ``tags``      comma-separated, AND-ed
      ``sort_by``   ``name`` (default) | ``updated_at`` | ``created_at`` | ``origin``
                    | ``node_id`` | ``revision``
      ``sort_order`` ``asc`` (default) | ``desc``
      ``includeDeprecated``, ``pageSize`` (1-100), ``cursor`` (``page_size`` / ``next_cursor`` accepted as aliases)

    DEGRADATION: when search is unavailable this falls back to the DynamoDB
    partition read — unsorted, unsearched and scope-limited, but a listing rather
    than an empty page. Losing search must not read as "you have no presets".
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    include_deprecated = params.get("includeDeprecated", "false").lower() == "true"
    # `pageSize` / `cursor` are the API-wide names; `page_size` / `next_cursor`
    # stay as aliases (see list_nodes.py).
    page_size = min(max(int(params.get("pageSize") or params.get("page_size") or "50"), 1), 100)
    next_cursor = params.get("cursor") or params.get("next_cursor")
    search = (params.get("search") or "").strip() or None
    node_id_filter = _csv(params.get("nodeId"))
    origins = _csv(params.get("origin"))
    tags = _csv(params.get("tags"))
    sort_by = params.get("sort_by") or "name"
    sort_order = params.get("sort_order") or "asc"

    # `scope` NARROWS the mandatory visibility predicate; it can never widen it.
    # A non-admin asking for the shared catalog is fine — system/platform presets
    # are visible to every tenant — so this is no longer gated on platform admin
    # the way the old single-partition read had to be.
    scope = _normalize_scope(params.get("scope"))

    try:
        gateway = _get_search_gateway()
        presets, cursor = gateway.search_presets(
            tenant_id=ctx.tenant_id,
            scope=scope,
            search=search,
            origin=origins,
            node_id=node_id_filter,
            tags=tags,
            include_deprecated=include_deprecated,
            sort_by=sort_by,
            sort_order=sort_order,
            page_size=page_size,
            next_cursor=next_cursor,
        )
    except PresetSearchUnavailableError:
        logger.warning("Preset search unavailable — falling back to the DynamoDB read")
        return _library_from_dynamo(
            tenant_id=ctx.tenant_id,
            scope=scope,
            include_deprecated=include_deprecated,
            page_size=page_size,
            next_cursor=next_cursor,
        )

    return paginated_response(
        items=[_serialize(p) for p in presets],
        next_cursor=cursor,
        has_more=cursor is not None,
        page_size=page_size,
    )


def _normalize_scope(raw: str | None) -> str:
    """Resolve a request's ``scope`` to one the gateway recognises.

    The contract is exactly ``mine | shared | all``. Anything else — a typo, an
    origin name, a comma-joined pair — collapses to the DEFAULT (``mine``), never to
    the widest scope, and that is the whole reason this helper exists: the gateway's
    ``_scope_filter`` treats an unrecognised scope as the ``mine ∪ shared`` UNION, so
    without normalising here a malformed value silently returns MORE than was asked
    for. Not a visibility hole (both halves are readable by the caller either way),
    but "unknown input means show the most" is the wrong direction to fail in for a
    filter, and it makes a client-side bug look like a server-side one.
    """
    scope = (raw or "").strip() or "mine"
    return scope if scope in VALID_SCOPES else "mine"


def _csv(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    values = [part.strip() for part in raw.split(",") if part.strip()]
    return values or None


def _library_from_dynamo(
    *,
    tenant_id: str,
    scope: str,
    include_deprecated: bool,
    page_size: int,
    next_cursor: str | None,
):
    """The pre-search library read, kept as the search-outage fallback.

    Deliberately narrower than the search path and honest about it: one partition, no
    text search, no sort. ``scope=all`` cannot be served here — a single DynamoDB
    query cannot span two partitions — so it degrades to the caller's own presets,
    which is the subset they are most likely to be looking for.

    Still drains short filtered pages and mints its cursor from the last row it
    actually RETURNED: `Limit` applies to items scanned, before the filter, so
    trusting the scan's own key both under-fills pages and skips the surplus.
    """
    library_tenant = "" if scope == "shared" else tenant_id
    exclusive_start = None
    if next_cursor:
        try:
            exclusive_start = decode_cursor(next_cursor)
        except ValueError:
            return error_response(
                status_code=400,
                code="PRESET_004_INVALID_CURSOR",
                message="Invalid pagination cursor",
            )

    repo = _get_repo()
    presets, last_key = repo.list_library(
        tenant_id=library_tenant,
        include_deprecated=include_deprecated,
        limit=page_size,
        exclusive_start_key=exclusive_start,
    )
    while last_key is not None and len(presets) < page_size:
        more, last_key = repo.list_library(
            tenant_id=library_tenant,
            include_deprecated=include_deprecated,
            limit=page_size,
            exclusive_start_key=last_key,
        )
        presets.extend(more)

    if len(presets) > page_size:
        presets = presets[:page_size]
        pk = system_partition() if not library_tenant else tenant_partition(library_tenant)
        last_key = {"PK": pk, "SK": preset_sk(presets[-1].node_id, presets[-1].preset_id)}

    cursor = encode_cursor(last_key)
    return paginated_response(
        items=[_serialize(p) for p in presets],
        next_cursor=cursor,
        has_more=cursor is not None,
        page_size=page_size,
        # Surfaced in `meta.summary` so the client can SAY the list is degraded —
        # unsorted, unsearched, and `scope=all` collapsed to the caller's own
        # presets. Silently serving a narrower list than was asked for is how a
        # search outage gets mistaken for missing data.
        summary={"degraded": True, "reason": "SEARCH_UNAVAILABLE"},
    )


@app.get("/nodes/presets/facets")
@tracer.capture_method
def preset_facets():
    """Distinct nodes / origins / tags across the caller's visible presets.

    Powers the library's filter controls with the real value space instead of
    whatever happened to be on the loaded page. Same mandatory scope predicate as
    the list — a facet computed over a wider scope would disclose the existence of
    presets the caller cannot read.

    Registered ahead of ``/nodes/presets/<preset_id>``-shaped routes is not a
    concern: there is no such route (preset reads are node-scoped), so ``facets``
    cannot be captured as an id.
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    scope = _normalize_scope(params.get("scope"))

    try:
        facets = _get_search_gateway().preset_facets(tenant_id=ctx.tenant_id, scope=scope)
    except PresetSearchUnavailableError:
        # An empty facet list degrades the filter controls to "no options yet",
        # which the client already renders; failing the request would take the
        # whole page down for a filter affordance.
        logger.warning("Preset facets unavailable — returning empty axes")
        facets = {"nodes": [], "origins": [], "tags": []}

    return json_response(data=facets)


# ---------------------------------------------------------------------------
# Per-node reads
# ---------------------------------------------------------------------------


def _list_presets_for_node(
    node_id: str,
    *,
    node_version: str | None,
    include_deprecated: bool,
) -> list[dict[str, Any]]:
    """Shared listing core: merge origins, filter applicability, synthesize Default."""
    ctx = get_current_context()
    repo = _get_repo()

    presets = repo.list_presets_for_node(
        node_id,
        tenant_id=ctx.tenant_id,
        include_deprecated=include_deprecated,
    )

    if node_version:
        presets = [p for p in presets if range_satisfies(p.node_version_range, node_version)]
        # Synthesized read-only "Default" from the node version's
        # default_values — never persisted, always listed first.
        version = _get_node_repo().get_version(node_id, node_version)
        if version is not None:
            default = synthesize_default_preset(node_id, node_version, version.default_values or {})
            presets.insert(0, default)

    return [_serialize(p) for p in presets]


@app.get("/nodes/<node_id>/presets")
@tracer.capture_method
def list_presets(node_id: str):
    """List all presets for a node.

    Optional ``nodeVersion`` filters by range satisfaction and adds the
    synthesized Default; ``includeDeprecated`` opts into deprecated rows
    (deprecated presets are excluded by default).
    """
    params = app.current_event.query_string_parameters or {}
    node_version = params.get("nodeVersion")
    include_deprecated = params.get("includeDeprecated", "false").lower() == "true"

    items = _list_presets_for_node(
        node_id, node_version=node_version, include_deprecated=include_deprecated
    )
    return paginated_response(items=items, page_size=len(items))


@app.get("/nodes/<node_id>/versions/<version>/presets")
@tracer.capture_method
def list_presets_for_version(node_id: str, version: str):
    """Primary builder path — presets applicable to an exact node version."""
    params = app.current_event.query_string_parameters or {}
    include_deprecated = params.get("includeDeprecated", "false").lower() == "true"

    items = _list_presets_for_node(
        node_id, node_version=version, include_deprecated=include_deprecated
    )
    return paginated_response(items=items, page_size=len(items))


@app.get("/nodes/<node_id>/presets/<preset_id>")
@tracer.capture_method
def get_preset(node_id: str, preset_id: str):
    """Get a preset's current record (resolved configuration).

    Soft-deleted presets ARE returned here, carrying ``deleted: true``, and this is
    the one read where that is right: the caller named a specific id, and "it exists
    but was deleted" is a different and more useful answer than "not found". It is
    what lets a pipeline instance's provenance chip say "Transcode HD (deleted)"
    rather than "source no longer available" — which was the whole reason delete
    became a tombstone. Every LIST path still hides them, so a deleted preset can
    never be picked or applied.
    """
    ctx = get_current_context()
    repo = _get_repo()
    preset = repo.get_preset(node_id, preset_id, tenant_id=ctx.tenant_id, include_deleted=True)
    if preset is None:
        return error_response(
            status_code=404,
            code="PRESET_002_NOT_FOUND",
            message=f"Preset '{preset_id}' not found for node '{node_id}'",
        )
    return json_response(data=_serialize(preset))


@app.get("/nodes/<node_id>/presets/<preset_id>/versions")
@tracer.capture_method
def list_preset_versions(node_id: str, preset_id: str):
    """Version history — system/platform only (tenant presets are mutable)."""
    ctx = get_current_context()
    repo = _get_repo()
    preset = repo.get_preset(node_id, preset_id, tenant_id=ctx.tenant_id)
    if preset is None:
        return error_response(
            status_code=404,
            code="PRESET_002_NOT_FOUND",
            message=f"Preset '{preset_id}' not found for node '{node_id}'",
        )
    if preset.origin == PresetOrigin.TENANT:
        return error_response(
            status_code=400,
            code="PRESET_005_NOT_VERSIONED",
            message="Tenant presets are mutable and carry no version history",
        )
    versions = repo.list_versions(node_id, preset_id)
    items = [v.model_dump(mode="json") for v in versions]
    return paginated_response(items=items, page_size=len(items))


@app.get("/nodes/<node_id>/presets/<preset_id>/versions/<version>")
@tracer.capture_method
def get_preset_version(node_id: str, preset_id: str, version: str):
    """A specific immutable version (system/platform)."""
    repo = _get_repo()
    record = repo.get_version(node_id, preset_id, version)
    if record is None:
        return error_response(
            status_code=404,
            code="PRESET_006_VERSION_NOT_FOUND",
            message=f"Version '{version}' of preset '{preset_id}' not found",
        )
    return json_response(data=record.model_dump(mode="json"))


# ---------------------------------------------------------------------------
# Authoring — create (tenant or platform)
# ---------------------------------------------------------------------------


@app.post("/nodes/<node_id>/presets")
@tracer.capture_method
def create_preset(node_id: str):
    """Create a preset.

    ``scope=tenant`` (default) creates a mutable tenant preset;
    ``scope=platform`` publishes v1.0.0 of an immutable platform preset
    (platform admin only). ``scope=system`` is rejected by the request
    model — seeding is the only system writer.
    """
    ctx = get_current_context()
    body = parse_request_body(app, CreatePresetRequest)

    if body.scope == PresetOrigin.PLATFORM and not _is_platform_admin():
        return error_response(
            status_code=403,
            code="PRESET_001_PLATFORM_ADMIN_REQUIRED",
            message="Publishing platform presets requires the platform.nodes capability",
        )

    err, _version = _validate_preset_config(
        node_id, body.target_node_version, body.configuration, body.partial
    )
    if err is not None:
        return err

    now = utc_iso()
    preset_id = generate_preset_id(body.name)
    node_version_range = body.node_version_range or f"^{body.target_node_version}"
    preset = NodePreset(
        preset_id=preset_id,
        node_id=node_id,
        node_version_range=node_version_range,
        target_node_version=body.target_node_version,
        name=body.name,
        description=body.description,
        icon=body.icon,
        origin=body.scope,
        tags=body.tags,
        partial=body.partial,
        configuration=body.configuration,
        created_by=ctx.user_id,
        created_at=now,
        updated_at=now,
    )

    repo = _get_repo()
    if body.scope == PresetOrigin.TENANT:
        try:
            preset = repo.create_tenant_preset(preset, tenant_id=ctx.tenant_id)
        except PresetConflictError:
            return error_response(
                status_code=409,
                code="PRESET_007_ALREADY_EXISTS",
                message=f"Preset '{preset_id}' already exists",
            )
    else:  # platform — immutable v1.0.0 + latest pointer
        version_record = NodePresetVersion(
            preset_id=preset_id,
            node_id=node_id,
            node_version_range=node_version_range,
            target_node_version=body.target_node_version,
            version="1.0.0",
            origin=PresetOrigin.PLATFORM,
            partial=body.partial,
            configuration=body.configuration,
            created_at=now,
            created_by=ctx.user_id,
        )
        try:
            repo.publish_version(preset, version_record)
        except PresetConflictError:
            return error_response(
                status_code=409,
                code="PRESET_007_ALREADY_EXISTS",
                message=f"Preset '{preset_id}' version 1.0.0 already exists",
            )

    _publish_event_safe(
        NodePresetCreated(
            preset_id=preset.preset_id,
            node_id=node_id,
            origin=preset.origin.value,
            name=preset.name,
            tenant_id=ctx.tenant_id,
        )
    )
    return json_response(data=_serialize(preset), status_code=201)


# ---------------------------------------------------------------------------
# Save as preset (from a configured node instance)
# ---------------------------------------------------------------------------


@app.post("/nodes/<node_id>/presets/from-instance")
@tracer.capture_method
def save_as_preset(node_id: str):
    """Save a configured node instance as a tenant preset.

    ``node_version_range`` defaults to ``^{target_node_version}``.
    ``overwrite_preset_id`` routes an explicit save-over to the
    mutable-update path (revision bump) instead of a create.
    """
    ctx = get_current_context()
    body = parse_request_body(app, SaveAsPresetRequest)

    err, _version = _validate_preset_config(
        node_id, body.target_node_version, body.configuration, body.partial
    )
    if err is not None:
        return err

    repo = _get_repo()
    node_version_range = body.node_version_range or f"^{body.target_node_version}"

    if body.overwrite_preset_id:
        existing = repo.get_preset(node_id, body.overwrite_preset_id, tenant_id=ctx.tenant_id)
        if existing is None or existing.origin != PresetOrigin.TENANT:
            return error_response(
                status_code=404,
                code="PRESET_002_NOT_FOUND",
                message=f"Tenant preset '{body.overwrite_preset_id}' not found",
            )
        try:
            updated = repo.update_tenant_preset(
                node_id,
                body.overwrite_preset_id,
                {
                    "name": body.name,
                    "description": body.description,
                    "icon": body.icon,
                    "node_version_range": node_version_range,
                    "tags": body.tags,
                    "configuration": body.configuration,
                    "partial": body.partial,
                },
                tenant_id=ctx.tenant_id,
                # Save-over used to be last-write-wins: two people with the same
                # preset open in the canvas would silently overwrite each other, and
                # the loser had no signal at all. The create path already had the
                # lock; the overwrite path just never passed it.
                expected_revision=body.expected_revision,
            )
        except PresetConflictError:
            return error_response(
                status_code=409,
                code="PRESET_008_REVISION_CONFLICT",
                message="The preset changed since it was loaded — reload and retry",
            )
        if updated is None:
            # The preset was deleted between the read above and this write. A
            # narrow race, but `_serialize(None)` is a 500 that reads as a server
            # fault when the honest answer is 404.
            return error_response(
                status_code=404,
                code="PRESET_002_NOT_FOUND",
                message=f"Tenant preset '{body.overwrite_preset_id}' not found",
            )
        _publish_event_safe(
            NodePresetUpdated(
                preset_id=body.overwrite_preset_id,
                node_id=node_id,
                origin=PresetOrigin.TENANT.value,
                revision=updated.revision,
                tenant_id=ctx.tenant_id,
            )
        )
        return json_response(data=_serialize(updated))

    now = utc_iso()
    preset = NodePreset(
        preset_id=generate_preset_id(body.name),
        node_id=node_id,
        node_version_range=node_version_range,
        target_node_version=body.target_node_version,
        name=body.name,
        description=body.description,
        icon=body.icon,
        origin=PresetOrigin.TENANT,
        tags=body.tags,
        partial=body.partial,
        configuration=body.configuration,
        created_by=ctx.user_id,
        created_at=now,
        updated_at=now,
    )
    try:
        preset = repo.create_tenant_preset(preset, tenant_id=ctx.tenant_id)
    except PresetConflictError:
        return error_response(
            status_code=409,
            code="PRESET_007_ALREADY_EXISTS",
            message=f"Preset '{preset.preset_id}' already exists",
        )

    _publish_event_safe(
        NodePresetCreated(
            preset_id=preset.preset_id,
            node_id=node_id,
            origin=PresetOrigin.TENANT.value,
            name=preset.name,
            tenant_id=ctx.tenant_id,
        )
    )
    return json_response(data=_serialize(preset), status_code=201)


# ---------------------------------------------------------------------------
# Copy-to-tenant (customize a shared preset)
# ---------------------------------------------------------------------------


@app.post("/nodes/<node_id>/presets/<preset_id>/copy")
@tracer.capture_method
def copy_preset_to_tenant(node_id: str, preset_id: str):
    """Copy a system/platform preset into a new mutable tenant preset.

    Records ``copied_from`` provenance; subsequent edits touch only the
    copy.
    """
    ctx = get_current_context()
    body = parse_request_body(app, CopyPresetRequest)

    repo = _get_repo()
    source = repo.get_preset(node_id, preset_id, tenant_id="")
    if source is None or source.preset_id == DEFAULT_PRESET_ID:
        return error_response(
            status_code=404,
            code="PRESET_002_NOT_FOUND",
            message=f"Preset '{preset_id}' not found for node '{node_id}'",
        )
    if source.origin == PresetOrigin.TENANT:
        return error_response(
            status_code=400,
            code="PRESET_009_NOT_COPYABLE",
            message="Only system/platform presets can be copied to a tenant preset",
        )

    now = utc_iso()
    copy_name = body.name or f"{source.name} (copy)"
    preset = NodePreset(
        preset_id=generate_preset_id(copy_name),
        node_id=node_id,
        node_version_range=source.node_version_range,
        target_node_version=source.target_node_version,
        name=copy_name,
        description=body.description if body.description is not None else source.description,
        icon=source.icon,
        origin=PresetOrigin.TENANT,
        tags=list(source.tags),
        partial=source.partial,
        configuration=dict(source.configuration),
        copied_from={
            "origin": source.origin.value,
            "preset_id": source.preset_id,
            "version": source.latest_version,
        },
        created_by=ctx.user_id,
        created_at=now,
        updated_at=now,
    )
    try:
        preset = repo.create_tenant_preset(preset, tenant_id=ctx.tenant_id)
    except PresetConflictError:
        # `generate_preset_id` appends a uuid suffix so a natural collision is
        # vanishingly unlikely — but the create and save-as routes both handle this
        # and copy did not, so the one path that could collide answered 500 where
        # its siblings answered 409.
        return error_response(
            status_code=409,
            code="PRESET_007_ALREADY_EXISTS",
            message=f"Preset '{preset.preset_id}' already exists",
        )

    _publish_event_safe(
        NodePresetCreated(
            preset_id=preset.preset_id,
            node_id=node_id,
            origin=PresetOrigin.TENANT.value,
            name=preset.name,
            tenant_id=ctx.tenant_id,
        )
    )
    return json_response(data=_serialize(preset), status_code=201)


# ---------------------------------------------------------------------------
# Update (tenant: metadata + configuration; system/platform: deprecate only)
# ---------------------------------------------------------------------------


@app.patch("/nodes/<node_id>/presets/<preset_id>")
@tracer.capture_method
def update_preset(node_id: str, preset_id: str):
    """Update a preset per origin-driven mutability."""
    ctx = get_current_context()
    body = parse_request_body(app, UpdatePresetRequest)

    repo = _get_repo()
    preset = repo.get_preset(node_id, preset_id, tenant_id=ctx.tenant_id)
    if preset is None:
        return error_response(
            status_code=404,
            code="PRESET_002_NOT_FOUND",
            message=f"Preset '{preset_id}' not found for node '{node_id}'",
        )

    if preset.origin == PresetOrigin.SYSTEM:
        # System presets reject every API write except the two GOVERNANCE fields —
        # the deprecated toggle and the dated sunset. Neither touches the seeded body
        # (both are attribute-level writes on the pointer), and both are exactly the
        # "this is going away" statement a catalog owner has to be able to make about
        # a shipped preset. Refusing the sunset here while allowing it one plane over
        # would mean the shipped catalog — the presets with the most pipelines built
        # on them — is the one thing that can only vanish without notice.
        if not _is_platform_admin() or (body.deprecated is None and body.sunset_at is None):
            return error_response(
                status_code=403,
                code="PRESET_010_SYSTEM_READ_ONLY",
                message="System presets are seeded read-only; copy to a tenant preset to customize",
            )
        err, updated, _touched = _apply_governance_patch(
            repo, node_id, preset_id, preset, body, ctx.tenant_id
        )
        if err is not None:
            return err
        return json_response(data=_serialize(updated))

    if preset.origin == PresetOrigin.PLATFORM:
        if not _is_platform_admin():
            return error_response(
                status_code=403,
                code="PRESET_001_PLATFORM_ADMIN_REQUIRED",
                message="Updating platform presets requires the platform.nodes capability",
            )
        if body.configuration is not None:
            return error_response(
                status_code=400,
                code="PRESET_011_IMMUTABLE_CONFIGURATION",
                message="Platform preset configuration is immutable — publish a new version",
            )
        err, updated, touched = _apply_governance_patch(
            repo, node_id, preset_id, preset, body, ctx.tenant_id
        )
        if err is not None:
            return err
        if touched:
            return json_response(data=_serialize(updated))
        return error_response(
            status_code=400,
            code="PRESET_011_IMMUTABLE_CONFIGURATION",
            message="Only the deprecated flag and the sunset date are mutable on a "
            "platform preset via PATCH",
        )

    # Tenant preset — full mutable update, revision bump.
    #
    # A sunset is shared-plane governance: it announces to OTHER tenants that a
    # cross-tenant preset is going away. On a tenant's own preset the equivalent act
    # is deprecate-then-delete, both of which are already here. The repository's
    # field allowlist has never included the sunset attributes, so a request
    # carrying them used to return 200 having silently dropped them — an API that
    # reports success for a write it did not perform. Say no instead.
    if body.sunset_at is not None or body.sunset_note is not None:
        return error_response(
            status_code=400,
            code="PRESET_015_SUNSET_NOT_APPLICABLE",
            message="A sunset date can only be announced on a system or platform "
            "preset — deprecate or delete a tenant preset instead",
        )
    if body.configuration is not None:
        partial = body.partial if body.partial is not None else preset.partial
        err, _version = _validate_preset_config(
            node_id, preset.target_node_version, body.configuration, partial
        )
        if err is not None:
            return err

    try:
        updated = repo.update_tenant_preset(
            node_id,
            preset_id,
            body.model_dump(exclude={"expected_revision"}, exclude_none=True),
            tenant_id=ctx.tenant_id,
            expected_revision=body.expected_revision,
        )
    except PresetConflictError:
        return error_response(
            status_code=409,
            code="PRESET_008_REVISION_CONFLICT",
            message="The preset changed since it was loaded — reload and retry",
        )
    if updated is None:
        return error_response(
            status_code=404,
            code="PRESET_002_NOT_FOUND",
            message=f"Preset '{preset_id}' not found",
        )

    _publish_event_safe(
        NodePresetUpdated(
            preset_id=preset_id,
            node_id=node_id,
            origin=PresetOrigin.TENANT.value,
            revision=updated.revision,
            tenant_id=ctx.tenant_id,
        )
    )
    return json_response(data=_serialize(updated))


# ---------------------------------------------------------------------------
# Publish a new immutable version (platform admin only)
# ---------------------------------------------------------------------------


@app.post("/nodes/<node_id>/presets/<preset_id>/versions")
@tracer.capture_method
def publish_preset_version(node_id: str, preset_id: str):
    """Publish an immutable platform preset version + move the latest pointer.

    Gated by the identity-access platform capability (AR-P2-7).
    Re-publishing an existing version fails conditionally (409).
    """
    ctx = get_current_context()
    if not _is_platform_admin():
        return error_response(
            status_code=403,
            code="PRESET_001_PLATFORM_ADMIN_REQUIRED",
            message="Publishing preset versions requires the platform.nodes capability",
        )

    body = parse_request_body(app, PublishPresetVersionRequest)

    repo = _get_repo()
    preset = repo.get_preset(node_id, preset_id, tenant_id="")
    if preset is None:
        return error_response(
            status_code=404,
            code="PRESET_002_NOT_FOUND",
            message=f"Preset '{preset_id}' not found for node '{node_id}'",
        )
    if preset.origin == PresetOrigin.SYSTEM:
        return error_response(
            status_code=403,
            code="PRESET_010_SYSTEM_READ_ONLY",
            message="System preset versions are published by the catalog seeder only",
        )
    if preset.origin == PresetOrigin.TENANT:
        return error_response(
            status_code=400,
            code="PRESET_005_NOT_VERSIONED",
            message="Tenant presets are mutable and are not versioned",
        )

    target_node_version = body.target_node_version or preset.target_node_version
    partial = body.partial if body.partial is not None else preset.partial
    err, _version = _validate_preset_config(
        node_id, target_node_version, body.configuration, partial
    )
    if err is not None:
        return err

    now = utc_iso()
    node_version_range = body.node_version_range or preset.node_version_range
    version_record = NodePresetVersion(
        preset_id=preset_id,
        node_id=node_id,
        node_version_range=node_version_range,
        target_node_version=target_node_version,
        version=body.version,
        origin=PresetOrigin.PLATFORM,
        partial=partial,
        configuration=body.configuration,
        created_at=now,
        created_by=ctx.user_id,
    )

    # Refresh the latest pointer with the newly published body
    preset.configuration = body.configuration
    preset.node_version_range = node_version_range
    preset.target_node_version = target_node_version
    preset.partial = partial

    try:
        repo.publish_version(preset, version_record)
    except PresetConflictError:
        return error_response(
            status_code=409,
            code="PRESET_012_VERSION_EXISTS",
            message=f"Version '{body.version}' of preset '{preset_id}' already exists (immutable)",
        )

    _publish_event_safe(
        NodePresetVersionPublished(
            preset_id=preset_id,
            node_id=node_id,
            origin=PresetOrigin.PLATFORM.value,
            version=body.version,
            tenant_id=ctx.tenant_id,
        )
    )
    return json_response(data=version_record.model_dump(mode="json"), status_code=201)


# ---------------------------------------------------------------------------
# Delete (tenant only)
# ---------------------------------------------------------------------------


@app.delete("/nodes/<node_id>/presets/<preset_id>")
@tracer.capture_method
def delete_preset(node_id: str, preset_id: str):
    """Soft-delete a tenant preset (tombstone).

    System presets are undeletable via API; platform presets are deprecated, not
    deleted (immutable catalog). Existing pipeline instances keep their
    configuration (snapshot semantics) AND keep a resolvable provenance target,
    because the record is tombstoned rather than removed — see
    ``NodePreset.deleted``.

    AUTHORIZATION IS TWO-LAYER, deliberately (a deliberate design choice). The edge
    gates this path on the update-tier capability (``nodes:update``), not the delete
    tier, because the authorizer matches on PATH and can never see the record's
    ``origin`` — and no system permission set below Admin grants ``nodes:delete``,
    so gating there would have made preset deletion Admin-only and left an Editor
    able to create a preset from the canvas but not remove it. The origin
    restriction that actually matters is enforced here, on the loaded record,
    exactly like ``_PLATFORM_PRESET_SCOPES`` guards the platform plane a few routes
    up.
    """
    ctx = get_current_context()
    repo = _get_repo()
    preset = repo.get_preset(node_id, preset_id, tenant_id=ctx.tenant_id)
    if preset is None:
        return error_response(
            status_code=404,
            code="PRESET_002_NOT_FOUND",
            message=f"Preset '{preset_id}' not found for node '{node_id}'",
        )
    if preset.origin != PresetOrigin.TENANT:
        return error_response(
            status_code=403,
            code="PRESET_013_NOT_DELETABLE",
            message="System/platform presets cannot be deleted — deprecate instead",
        )
    # Layer two: the caller must own the partition the preset lives in. Reaching
    # here already means the read resolved it from the caller's own tenant
    # partition, so a cross-tenant delete is unrepresentable rather than merely
    # forbidden — asserted so a future change to `get_preset`'s fallback order
    # cannot quietly widen it.
    if preset.owner_tenant_id and preset.owner_tenant_id != ctx.tenant_id:
        return error_response(
            status_code=403,
            code="PRESET_013_NOT_DELETABLE",
            message="A preset can only be deleted by the tenant that owns it",
        )

    deleted = repo.delete_tenant_preset(node_id, preset_id, tenant_id=ctx.tenant_id)
    if not deleted:
        return error_response(
            status_code=404,
            code="PRESET_002_NOT_FOUND",
            message=f"Preset '{preset_id}' not found",
        )

    _publish_event_safe(
        NodePresetDeleted(
            preset_id=preset_id,
            node_id=node_id,
            origin=PresetOrigin.TENANT.value,
            tenant_id=ctx.tenant_id,
        )
    )
    return json_response(data={"preset_id": preset_id, "deleted": True})


@app.post("/nodes/<node_id>/presets/<preset_id>/restore")
@tracer.capture_method
def restore_preset(node_id: str, preset_id: str):
    """Clear a tenant preset's tombstone.

    Ships with the soft delete rather than waiting for a lifecycle phase: a delete
    that cannot be undone is a hard delete with extra storage, and the recoverability
    is the reason gating delete at the update tier (decision 3a) is defensible.

    Reads with ``include_deleted`` because the whole point is to act on a tombstone —
    every other write path deliberately reads them as absent.
    """
    ctx = get_current_context()
    repo = _get_repo()
    preset = repo.get_preset(node_id, preset_id, tenant_id=ctx.tenant_id, include_deleted=True)
    if preset is None:
        return error_response(
            status_code=404,
            code="PRESET_002_NOT_FOUND",
            message=f"Preset '{preset_id}' not found for node '{node_id}'",
        )
    if preset.origin != PresetOrigin.TENANT:
        return error_response(
            status_code=403,
            code="PRESET_013_NOT_DELETABLE",
            message="Only tenant presets are deletable, so only they can be restored",
        )
    if not repo.restore_tenant_preset(node_id, preset_id, tenant_id=ctx.tenant_id):
        return error_response(
            status_code=409,
            code="PRESET_014_NOT_DELETED",
            message=f"Preset '{preset_id}' is not deleted",
        )

    restored = repo.get_preset(node_id, preset_id, tenant_id=ctx.tenant_id)
    _publish_event_safe(
        NodePresetUpdated(
            preset_id=preset_id,
            node_id=node_id,
            origin=PresetOrigin.TENANT.value,
            revision=restored.revision if restored else 0,
            tenant_id=ctx.tenant_id,
        )
    )
    return json_response(data=_serialize(restored) if restored else {"preset_id": preset_id})
