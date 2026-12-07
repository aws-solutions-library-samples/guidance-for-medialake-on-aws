"""GET /entities — list (browse) or attribute-search a tenant's entities.

Two modes on one endpoint (avoids a `/entities/search` vs `/entities/<id>`
route collision):

- **Browse** (no ``q``): reads the entity search projection, most recently updated
  first (``updated_at`` descending, then ``entity_id`` ascending; the cursor carries
  both) and paged with a signed cursor bound to the caller and filters. DynamoDB is entity-rooted and
  has no tenant-wide listing, so browse is eventually
  consistent with writes, like search.
- **Search** (``?q=`` present): reads the entity search projection's read alias
  (tenant-filtered) for free-text matches over name / aliases / external
  ids — relevance-ranked and eventually consistent. Optional ``type`` / ``status``
  filters apply in both modes.

``?relationshipType=`` (the ＋ Link entity picker) resolves the
relationship-type contract server-side and constrains results to its
``target_types`` AND its target kind constraint (``endpoint_constraints.target
.fields.identityKind``) — one source of truth with
link-time enforcement; an unknown type is a 404, NEVER a silent unfiltered
search (a broken constraint that returns everything is the worst outcome for a
picker). Unconstrained contracts (empty ``target_types``, no constraint block)
apply no filter. The kind half matters as much as the type half: ``portrays``
declares ``target_types=["person"]``, so filtering on types alone would offer
every person in the tenant as a character to portray.
"""

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.events import PROJECTION_GONE, projection_state
from domain.identity import VISIBLE_LIFECYCLE_STATES
from handler import app, logger, tracer
from infra.repositories import EntityRepository
from infra.search_gateway import (
    SearchUnavailableError,
    browse_entities,
    link_totals_many,
    search_entities,
)
from routes.browse_cursor import (
    CursorError,
    browse_binding,
    decode_browse_cursor,
    encode_browse_cursor,
)
from routes.entity_query import (
    SchemaUnavailableError,
    all_params,
    binding_extras,
    parse_field_query,
    query_fields_for,
    wants_fields,
)
from routes.relationship_linker import resolve_relationship_type
from routes.thumbnail_resolution import resolve_entity_art

from models import EntityDetailResponse, PrimaryAssetEdge
from shared_utilities import error_response, get_current_context, paginated_response

_repository = EntityRepository()

_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 100

#: The browse order, folded into the cursor binding so a cursor minted under another
#: order (the name-sorted one) is refused rather than fed to a different sort.
_BROWSE_ORDER = "updated_at:desc,entity_id:asc"
#: ``search_after`` carries one value per sort key: ``updated_at`` and ``entity_id``.
_CURSOR_WIDTH = 2

#: Every query parameter this endpoint reads. Anything else is REFUSED rather than ignored.
#:
#: Ignoring an unrecognised filter is the failure this route already refuses to commit for an
#: unknown ``relationshipType`` — "a broken constraint that returns everything is the worst
#: outcome for a picker" — and the same reasoning applies to a key the route never looks at.
#: Found live: ``GET /entities?assetId=<id>`` returned the tenant's whole entity list, and so
#: did ``?assetId=does-not-exist``. Both looked like a per-asset answer and were not, which is
#: indistinguishable from a correct response at the call site. There is no per-asset entity
#: filter on this endpoint; a caller that wants one needs the relationship routes.
#:
#: The frontend's ``entityListParams`` sends ``type``/``q``/``identityKind``/
#: ``verificationState``/``lifecycleState``, ``sort``, ``field.<name>`` and paging, so this
#: refuses nothing it sends. A ``field.<name>`` filter or a ``field.<name>`` sort needs one
#: ``type``, and the field must be filterable (or sortable) in that type's schema; anything
#: else is a 400 naming the field.
_RECOGNISED_PARAMS = frozenset(
    {
        "pageSize",
        "cursor",
        "q",
        "type",
        "status",
        "identityKind",
        "verificationState",
        "lifecycleState",
        "relationshipType",
        "sort",
    }
)
#: Plus any ``field.<name>`` metadata filter (validated against the type's schema).
_FIELD_PARAM = "field."


@app.get("/entities")
@tracer.capture_method
def list_entities():
    """Browse (DynamoDB) or attribute-search (OpenSearch) the tenant's entities."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    unknown = sorted(p for p in set(params) - _RECOGNISED_PARAMS if not p.startswith(_FIELD_PARAM))
    if unknown:
        raise BadRequestError(
            f"unrecognised query parameter(s): {', '.join(unknown)}. This endpoint accepts "
            f"{', '.join(sorted(_RECOGNISED_PARAMS))}. Returning an unfiltered list for a "
            "filter it does not implement would be indistinguishable from a filtered one — "
            "note there is no per-asset entity filter here; use the relationship routes."
        )

    try:
        page_size = int(params.get("pageSize", _DEFAULT_PAGE_SIZE))
    except (TypeError, ValueError):
        page_size = _DEFAULT_PAGE_SIZE
    page_size = max(1, min(page_size, _MAX_PAGE_SIZE))

    query = (params.get("q") or "").strip()
    entity_type = params.get("type")
    status = params.get("status")

    # Identity filters.
    #
    # ``lifecycleState`` defaults to EXCLUDING ``draft`` and ``merged``: a merged
    # entity's content moved elsewhere, and a draft is an unnamed machine mint. In
    # an unattended deployment drafts are the majority of rows, so showing them by
    # default would bury everything a person curated. Both stay reachable under an
    # explicit filter — present and linkable, just not shown.
    identity_kind = params.get("identityKind")
    verification_state = params.get("verificationState")
    lifecycle_state = params.get("lifecycleState")
    lifecycle_filter = _resolve_lifecycle_filter(lifecycle_state)

    # Link-target constraint: resolve the contract's target_types, and
    # its target KIND constraint. The second is not
    # optional polish: `portrays` declares `target_types=["person"]`, so types
    # alone narrow nothing — every person in the tenant would be offered as a
    # character to portray, and the link would 422 on submit.
    allowed_types: list[str] | None = None
    allowed_identity_kinds: list[str] | None = None
    relationship_type = params.get("relationshipType")
    if relationship_type:
        rel_type = resolve_relationship_type(ctx.tenant_id, relationship_type)  # 404 unknown
        allowed_types = list(rel_type.target_types) or None  # empty = unconstrained
        allowed_identity_kinds = (
            list(
                ((rel_type.endpoint_constraints.get("target") or {}).get("fields") or {}).get(
                    "identityKind"
                )
                or []
            )
            or None
        )

    # Metadata field filters and sort (``field.<name>``, ``sort``), validated against the
    # one entity type's compiled schema. Built-in sorts (name, dates) need no type.
    multi = all_params()
    try:
        fields = query_fields_for(ctx.tenant_id, entity_type) if wants_fields(multi) else None
    except SchemaUnavailableError:
        logger.warning("entity type schema unavailable", extra={"type": entity_type})
        return error_response(
            status_code=503,
            code="SCHEMA_UNAVAILABLE",
            message="The entity type's schema is temporarily unavailable; retry shortly",
        )
    field_filters, sort = parse_field_query(multi, fields)

    try:
        return _list(
            ctx,
            params,
            field_filters=field_filters,
            fields=fields,
            sort=sort,
            query=query,
            entity_type=entity_type,
            status=status,
            identity_kind=identity_kind,
            verification_state=verification_state,
            lifecycle_filter=lifecycle_filter,
            allowed_types=allowed_types,
            allowed_identity_kinds=allowed_identity_kinds,
            page_size=page_size,
        )
    except SearchUnavailableError:
        # An unanswerable index is not "no entities"; by-id reads still work.
        logger.warning("entity list unavailable", extra={"tenant_id": ctx.tenant_id}, exc_info=True)
        return error_response(
            status_code=503,
            code="SEARCH_UNAVAILABLE",
            message="Entity search is temporarily unavailable; retry shortly",
        )


def _list(
    ctx,
    params: dict,
    *,
    query: str,
    entity_type: str | None,
    status: str | None,
    identity_kind: str | None,
    verification_state: str | None,
    lifecycle_filter: frozenset[str] | None,
    allowed_types: list[str] | None,
    allowed_identity_kinds: list[str] | None,
    page_size: int,
    field_filters: dict | None = None,
    fields: dict | None = None,
    sort=None,
):
    if query:
        # Search mode → OpenSearch (relevance-ranked; top page only in V1).
        hits = search_entities(
            ctx.tenant_id,
            query=query,
            entity_type=entity_type,
            entity_types=allowed_types,
            status=status,
            identity_kind=identity_kind,
            identity_kinds=allowed_identity_kinds,
            verification_state=verification_state,
            lifecycle_states=lifecycle_filter,
            limit=page_size,
            **_field_query(field_filters, fields, sort),
        )
        mapped = _map_with_thumbnails(ctx.tenant_id, hits)
        return paginated_response(mapped, next_cursor=None, page_size=page_size, convert_case=False)

    # Browse mode → the search projection, newest update first and paged with a signed
    # search_after cursor. Every filter is applied by OpenSearch before paging, so a
    # page is never short because hidden rows were dropped afterwards.
    binding = browse_binding(
        ctx.tenant_id,
        str(ctx.user_id or ""),
        {
            **{k: v for k, v in params.items() if not k.startswith(_FIELD_PARAM)},
            "_order": _BROWSE_ORDER,
            **binding_extras(field_filters or {}, sort),
        },
    )
    try:
        search_after = decode_browse_cursor(params.get("cursor"), binding=binding)
    except CursorError as exc:
        raise BadRequestError("invalid cursor") from exc
    if search_after is not None and len(search_after) != _CURSOR_WIDTH:
        raise BadRequestError("invalid cursor")
    items, next_after = browse_entities(
        ctx.tenant_id,
        entity_type=entity_type,
        entity_types=allowed_types,
        status=status,
        identity_kind=identity_kind,
        identity_kinds=allowed_identity_kinds,
        verification_state=verification_state,
        lifecycle_states=lifecycle_filter,
        limit=page_size,
        cursor=search_after,
        **_field_query(field_filters, fields, sort),
    )
    next_cursor = encode_browse_cursor(next_after, binding=binding)
    mapped = _map_with_thumbnails(ctx.tenant_id, items)
    return paginated_response(
        mapped, next_cursor=next_cursor, page_size=page_size, convert_case=False
    )


def _field_query(field_filters: dict | None, fields: dict | None, sort) -> dict:
    """The gateway keyword arguments for a field query; empty when there is none."""
    out: dict = {}
    if field_filters:
        out["field_filters"] = field_filters
        out["fields"] = fields
    if sort is not None:
        out["sort"] = sort
    return out


def _map_with_thumbnails(tenant_id: str, items: list[dict]) -> list[dict]:
    """Map raw items to response dicts, with the resolved display art.

    One batch resolution for the page (key-art binding → primary-asset
    projection art → nothing); see ``routes/thumbnail_resolution.py``.

    That same resolution carries the asset -> entity EDGE the art came through, so a card
    can cue its inline player to where this entity sits inside its primary asset. It
    costs no extra request: ``asset_link_art`` already reads the projection document that
    holds the link's type and metadata. The edge is reported for the same page-bounded
    pair set as the art, so this stays ONE query per page rather than one per row —
    which is the whole reason it is resolved here and not per item.

    ``GET /entities/{id}`` resolves the same edge from DynamoDB instead, because a detail
    read is authoritative and single-entity; this path is the read plane's, and is
    eventually consistent with it exactly as the list's own rows are.
    Search-mode caveat: entities-index documents carry ``primary_asset_id``
    only from their next reindex after assignment, so a just-assigned primary
    may lag in ``?q=`` results while browse (DynamoDB) is always current.
    """
    items = _without_gone(tenant_id, items)
    items = _with_metadata(tenant_id, items)
    art_by_entity = resolve_entity_art(_repository, tenant_id, items)
    counts = _page_link_counts(tenant_id, items)
    mapped: list[dict] = []
    for item in items:
        response = EntityDetailResponse.from_item(item)
        _carry_index_analysis_status(item, response)
        response.relationship_count, response.asset_count = counts.get(response.entity_id, (0, 0))
        art = art_by_entity.get(response.entity_id)
        if art:
            response.thumbnail = art.thumbnail
            response.thumbnail_asset_type = art.asset_type
            if art.edge_relationship_id:
                response.primary_asset_edge = PrimaryAssetEdge(
                    relationship_id=art.edge_relationship_id,
                    relationship_type=art.edge_relationship_type or "",
                    start_time=art.edge_start_time,
                    end_time=art.edge_end_time,
                    guest_start_time=art.edge_guest_start_time,
                    parts=list(art.edge_parts) if art.edge_parts else None,
                )
        mapped.append(response.model_dump(by_alias=True))
    return mapped


def _without_gone(tenant_id: str, items: list[dict]) -> list[dict]:
    """The page's rows whose entity still exists.

    Rows come from the search projection, which can outlive its entity: an entity whose
    ``CORE`` row was removed without an ``EntityPurged`` event keeps its document. Such a
    row reads as an active entity here and answers 404 on ``GET /entities/{id}``, so the
    search page rendered a card that failed to load, and a pipeline resolving a name
    through ``?q=`` linked to an id that its batch write then refused (``NOT_FOUND``,
    which failed the whole batch). One consistent BatchGetItem for the page decides, by
    the same rule the indexer applies (``projection_state``): a gone entity is dropped,
    a trashed one is kept (Trash lists and searches it).

    Decoration-grade on failure: an unreadable page keeps its rows, as before.
    """
    ids = [str(i.get("entity_id") or "") for i in items]
    if not any(ids):
        return items
    try:
        cores = _repository.batch_get(tenant_id, ids)
    except Exception:  # noqa: BLE001 - the page still renders; the detail read decides
        logger.warning("entity list: existence check unavailable", exc_info=True)
        return items
    kept = [
        i
        for i in items
        if projection_state(cores.get(str(i.get("entity_id") or ""))) != PROJECTION_GONE
    ]
    if len(kept) != len(items):
        gone = sorted(
            {str(i.get("entity_id") or "") for i in items}
            - {str(i.get("entity_id") or "") for i in kept}
        )
        logger.warning(
            "entity list: dropped index rows whose entity no longer exists",
            extra={"tenant_id": tenant_id, "entity_ids": gone[:20], "count": len(gone)},
        )
    return kept


def _carry_index_analysis_status(item: dict, response: EntityDetailResponse) -> None:
    """Put an index document's ``analysis_status`` into the response metadata.

    A ``?q=`` row is an entities-index document, which carries no ``metadata`` (it is
    not indexed wholesale) but does carry the projected ``analysis_status`` keyword.
    Without this the entity browse page showed no live/final badge on search results
    while browse rows did. The badge reads ``metadata.analysisStatus``. The index has
    no ``closedReason``, so a force-closed interview reads "Final" here and "Final,
    closed early" on its page. A DynamoDB row has no ``analysis_status`` attribute and
    keeps its own metadata untouched.
    """
    status = item.get("analysis_status")
    if isinstance(status, str) and status and "analysisStatus" not in response.metadata:
        response.metadata = {**response.metadata, "analysisStatus": status}


def _with_metadata(tenant_id: str, items: list[dict]) -> list[dict]:
    """The page's items with their production metadata from DynamoDB.

    Rows come from the search projection, which carries no metadata (the design keeps
    metadata only in the alias rows). Cards read their list columns (a location's
    Location Type and Country), key art and map point from it, so without this every
    column read "—". Decoration only: an unreadable entity keeps empty metadata.
    """
    ids = [str(i.get("entity_id") or "") for i in items]
    try:
        metadata = _repository.metadata_many(tenant_id, ids)
    except Exception:  # noqa: BLE001 - the page still renders without columns
        logger.warning("list metadata unavailable", exc_info=True)
        return items
    if not isinstance(metadata, dict):
        return items
    out = []
    for item in items:
        values = metadata.get(str(item.get("entity_id") or ""))
        out.append({**item, "metadata": values} if isinstance(values, dict) else item)
    return out


def _page_link_counts(tenant_id: str, items: list[dict]) -> dict[str, tuple[int, int]]:
    """Live link counts for the page, one aggregation request.

    Decoration only: if the link indexes cannot answer, the page still renders,
    with zero counts, rather than failing the list.
    """
    ids = [str(i.get("entity_id") or i.get("entityId") or "") for i in items]
    try:
        return link_totals_many(tenant_id, ids)
    except Exception:  # noqa: BLE001
        logger.warning("entity list: link counts unavailable", extra={"count": len(ids)})
        return {}


def _resolve_lifecycle_filter(requested: str | None) -> frozenset[str] | None:
    """Return the allowed ``lifecycleState`` set, or ``None`` for "no restriction".

    An explicit ``?lifecycleState=`` wins outright, including when it asks for
    ``draft`` or ``merged`` — the point of the default is that those are noisy, not
    that they are secret. ``all`` opts out of filtering entirely.
    """
    if requested is None or not requested.strip():
        return VISIBLE_LIFECYCLE_STATES
    value = requested.strip()
    if value.lower() == "all":
        return None
    return frozenset(part.strip() for part in value.split(",") if part.strip())
