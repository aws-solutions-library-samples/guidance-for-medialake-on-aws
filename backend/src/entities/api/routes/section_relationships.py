"""GET /entities/<entity_id>/sections/relationships — grouped one-hop rows.

One relationship section = one (relationshipType, direction) group (the
sections are grouped by type), server-paginated straight off the
read-plane relationship projection — ONE OpenSearch query, never Neptune
(the only infra surfaces this module imports are the entity repository
existence read and the OpenSearch section gateway).

A section whose profile carries ``via`` passes
``viaRelationshipType`` + ``viaDirection`` and gets the SECOND hop's edges instead:
two bounded OpenSearch queries in the gateway (the first hop's counterparts, then
one ``terms`` read of the second contract from them), still never Neptune. Each
such row names the first-hop entity it was reached through as ``via``, and the
cursor, ``total`` and ``counterpartTypes`` are the second hop's.

Each row carries everything a Relationship Profile can bind client-side
(the "shaped by Relationship Profile" rule — the profile itself lives in the
view definition): the counterpart display block (renderer fields — the
target side for outgoing rows, the source side for incoming), the edge
``metadata`` dict verbatim (the edge-metadata columns substrate), and the
link's provenance (``createdAt`` + ``createdBy``, the relationship table's
optional "linked" column). A table that draws columns from the COUNTERPART's own
fields names them in ``targetFields``; each row then carries the ones that have a
value as ``counterpart.fields``.

Shared 1.6 semantics (mirrored by section_assets):
- Typed-400 validation first, then the existence gate (404 absent or
  soft-deleted — context_summary precedent), then the ONE gateway read.
- ``pageSize`` default 25, max 100 — out of range is a typed 400,
  never a silent clamp. ``previewSize`` is a client concern: previews call
  with ``pageSize=<previewSize>``; nothing server-side beyond honoring it.
- Cursor = opaque urlsafe-base64 JSON of the OpenSearch ``search_after``
  array (bad cursor → typed 400); the gateway appends a ``relationship_id
  asc`` tiebreak so pagination is deterministic.
- Tombstones pass through UNFILTERED: the counterpart block carries
  the projection's ``tombstone`` flag + retained display snapshot, so a
  dangling target renders as a tombstone row, never a live 404 link.
- Zero instances → 200 with ``items: []``, total 0, no cursor (honest empty).
- ``total`` = the section query's own ``hits.total`` (count=list: the
  SAME filters as the context summary's counts halves), carried on the
  envelope via ``meta.summary.total``.
- ``Cache-Control: private`` on 200s: rows are permission-scoped per
  principal (1.3/1.5 pattern — set post-envelope). The route permission is
  edge-only (``entities:read`` in the authorizer table); the entities API
  has no in-Lambda permission check, consistent with the domain precedent.
"""

from decimal import Decimal

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from handler import app, logger, tracer
from infra import people_directory
from infra.repositories import EntityRepository
from infra.search_gateway import section_relationship_rows, section_via_rows
from routes.section_common import (
    decode_search_after_cursor,
    encode_search_after_cursor,
    parse_counterpart_types,
    parse_page_size,
    parse_sort,
    parse_target_fields,
)
from routes.thumbnail_resolution import resolve_entity_art

from shared_utilities import get_current_context, paginated_response

_repository = EntityRepository()

_DIRECTIONS = ("incoming", "outgoing")

#: Direction → (counterpart display block, counterpart id field) in the 1.4
#: projection doc (which carries BOTH sides): outgoing rows face the target,
#: incoming rows face the source.
_COUNTERPART_KEYS = {
    "outgoing": ("target_display", "target_id"),
    "incoming": ("source_display", "source_id"),
}

#: Direction → the row's NEAR endpoint id: on a two-hop row, the first hop's counterpart
#: the second hop was read from.
_NEAR_ID_KEYS = {"outgoing": "source_id", "incoming": "target_id"}


def _geo_of(value: object) -> dict[str, float] | None:
    """The projected ``{lat, lon}`` as plain floats, or ``None``.

    Re-checked at the edge rather than trusted, because the projection is a
    document store and a hand-patched or legacy document must not put a pin at
    a coordinate that is not one.
    """
    if not isinstance(value, dict):
        return None
    try:
        lat = float(value.get("lat"))  # type: ignore[arg-type]
        lon = float(value.get("lon"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return {"lat": lat, "lon": lon}


def _linked_by(block: object) -> dict[str, str] | None:
    """The read plane's ``linked_by`` block as the row's ``linkedBy``, or ``None``."""
    if not isinstance(block, dict) or not block.get("type"):
        return None
    return {
        "type": str(block.get("type") or ""),
        "id": str(block.get("id") or ""),
        "name": str(block.get("name") or ""),
        "executionId": str(block.get("execution_id") or ""),
    }


@app.get("/entities/<entity_id>/sections/relationships")
@tracer.capture_method
def get_section_relationships(entity_id: str):
    """Return one server-paginated (relationshipType, direction) section page.

    Raises:
        BadRequestError: 400 on missing/invalid ``relationshipType`` or
            ``direction``, non-whitelisted ``sort``/``order``, out-of-range
            ``pageSize``, or a malformed ``cursor`` (validation-first).
        NotFoundError: 404 when the entity does not exist for the caller's
            tenant (a Trash entry still opens, read-only).
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    relationship_type = (params.get("relationshipType") or "").strip()
    if not relationship_type:
        raise BadRequestError("relationshipType is required")
    direction = params.get("direction")
    if direction not in _DIRECTIONS:
        raise BadRequestError(f"direction must be one of: {', '.join(_DIRECTIONS)}")
    sort_field, sort_order = parse_sort(params)
    page_size = parse_page_size(params)
    search_after = decode_search_after_cursor(params)
    # Optional: restrict rows to counterparts of these entity types. The View
    # Definition's `relationshipProfile.counterpartTypes` — a section bound to
    # `mentions` on an interview wants the PEOPLE mentioned, not the places.
    counterpart_types = parse_counterpart_types(params)
    # Optional: fields of each COUNTERPART a relationship table draws as columns
    # (`relationshipProfile.tableColumns`, sources `target` and `length`).
    target_fields = parse_target_fields(params)
    # Optional: one further hop (`relationshipProfile.via`). Both halves or neither — a
    # direction with no type, or a type with no direction, is a typed 400 rather than a
    # guess, because the first hop's counterpart may sit at either end of the second.
    via_type = (params.get("viaRelationshipType") or "").strip()
    via_direction = params.get("viaDirection")
    if via_type or via_direction:
        if not via_type:
            raise BadRequestError("viaRelationshipType is required with viaDirection")
        if via_direction not in _DIRECTIONS:
            raise BadRequestError(f"viaDirection must be one of: {', '.join(_DIRECTIONS)}")

    item = _repository.get(ctx.tenant_id, entity_id)
    # A Trash entry (or one being purged) still opens, read-only;
    # only an absent or purged entity is 404.
    if item is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")

    summary: dict = {}
    if via_type:
        page = section_via_rows(
            ctx.tenant_id,
            entity_id,
            relationship_type,
            direction,
            via_type,
            via_direction,
            sort_field=sort_field,
            sort_order=sort_order,
            page_size=page_size,
            search_after=search_after,
            counterpart_types=counterpart_types,
        )
        rows, next_search_after, total = page.rows, page.next_search_after, page.total
        row_direction = via_direction
        if page.first_hop_truncated:
            # Said, not hidden: the second hop started from the oldest
            # VIA_FIRST_HOP_LIMIT first-hop counterparts only.
            summary["firstHopTruncated"] = True
    else:
        rows, next_search_after, total = section_relationship_rows(
            ctx.tenant_id,
            entity_id,
            relationship_type,
            direction,
            sort_field=sort_field,
            sort_order=sort_order,
            page_size=page_size,
            search_after=search_after,
            counterpart_types=counterpart_types,
        )
        row_direction = direction

    display_key, counterpart_id_key = _COUNTERPART_KEYS[row_direction]
    items = []
    for row in rows:
        display = row.get(display_key) or {}
        shaped = {
            "relationshipId": row.get("relationship_id"),
            "relationshipType": row.get("relationship_type"),
            "direction": row_direction,
            "counterpart": {
                "entityId": row.get(counterpart_id_key),
                "title": display.get("title"),
                "subtitle": display.get("subtitle"),
                "thumbnail": display.get("thumbnail"),
                # Filled by _attach_counterpart_art when the thumbnail
                # resolves from the counterpart's primary asset; None for a
                # binding thumbnail (a curated image) or no art at all.
                # thumbnailAssetId is the playback-resolve target for typed
                # art (the client asks /assets/{id}/resolve lazily).
                "thumbnailAssetType": None,
                "thumbnailAssetId": None,
                # The counterpart's OWN asset -> entity edge, when its art came through
                # one: the row's card cues its poster and its inline player to where
                # that counterpart sits inside its own primary asset. Filled by
                # _attach_counterpart_art; None for curated key art or a positionless
                # link. NOTE whose edge this is — the row's own metadata says where the
                # counterpart sits inside the PAGE entity's asset, which is a different
                # claim and the wrong cue for a card that stands for the counterpart.
                "primaryAssetEdge": None,
                "entityTypeId": display.get("type"),
                # The flag rides the row — tombstones render, never 404.
                "tombstone": bool(display.get("tombstone", False)),
                # ``active`` | ``trashed`` | ``gone`` (read-plane ``display.status``): a
                # link to Trash reads "In trash". ``None`` on a doc projected before
                # the field existed; the client treats that as active.
                "status": display.get("status"),
                # The counterpart's geo display role ({lat, lon}), projected from
                # its type's `geo_field`. Absent → nothing to plot; a `map` section
                # bound to this relationship draws one pin per row that has it.
                "geo": _geo_of(display.get("geo")),
            },
            # Edge metadata verbatim (convert_case=False keeps keys intact).
            "metadata": row.get("edge_metadata") or {},
            "createdAt": row.get("created_at"),
            # Who made the link — the relationship table's trailing
            # provenance column. Already carried by the 1.4
            # projection (``build_relationship_doc``, mapped ``keyword``, so
            # it rides ``_source``); only the row shaping was missing.
            # ``modelId`` / ``confidence`` / run ids are metadata-VERSION
            # fields and do not exist on an edge, so nothing else is added.
            "createdBy": row.get("created_by"),
            # WHO that id is: the actor's type and, for a pipeline or an agent, its name
            # when the link was written, plus the run to open. ``None`` on a document
            # projected before the read plane carried it; the client then shows no name
            # rather than the raw id.
            "linkedBy": _linked_by(row.get("linked_by")),
        }
        if via_type:
            # The first-hop counterpart this row was reached THROUGH: the second hop's
            # NEAR endpoint, named from the first hop's own display block.
            near_id = str(row.get(_NEAR_ID_KEYS[row_direction]) or "")
            intermediate = page.intermediates.get(near_id) or {}
            shaped["via"] = {
                "entityId": near_id,
                "title": intermediate.get("title"),
                "entityTypeId": intermediate.get("type"),
            }
        items.append(shaped)

    # The projection's counterpart thumbnail is only the type's BINDING (key
    # art); most entities have none and their relationship cards rendered
    # monograms even when a primary asset gave them a face everywhere else.
    # Fill the gap through the same resolver every other surface uses.
    _attach_counterpart_art(ctx.tenant_id, items)
    _attach_counterpart_analysis_status(ctx.tenant_id, items, target_fields)
    _name_people_who_linked(ctx.tenant_id, items)

    logger.info(
        "Section relationships read",
        extra={
            "entity_id": entity_id,
            "section": "relationships",
            "relationship_type": relationship_type,
            "direction": direction,
            "via_relationship_type": via_type or None,
            "via_direction": via_direction if via_type else None,
            "counterpart_types": counterpart_types,
            "target_fields": target_fields,
            "sort": sort_field,
            "order": sort_order,
            "page_size": page_size,
            "returned": len(items),
            "total": total,
        },
    )

    # Per-principal rows: private caching only (1.3/1.5 pattern).
    response = paginated_response(
        items,
        next_cursor=encode_search_after_cursor(next_search_after),
        page_size=page_size,
        convert_case=False,
        summary={"total": total, **summary},
    )
    response.headers["Cache-Control"] = "private"
    return response


#: The entity types whose counterparts carry a live or final analysis status
#: (``interview-entity-type`` 2.0.0, ``story-entity-type`` 2.0.0: a story's proposal row
#: shows whether the other story is live or final). Named so the point reads below stay
#: bounded to the rows that can have one: every other counterpart costs nothing.
_ANALYSED_TYPES = frozenset({"interview", "story"})

#: The entity types whose counterparts carry their own-type ``description``: the parts of
#: a story, whose list shows each part's summary clamped to
#: two lines. The projection's display snapshot carries no description.
_DESCRIBED_TYPES = frozenset({"interview", "monologue"})

#: The values the badge can word; anything else is not shown (same closed set the entity
#: indexer projects into ``analysis_status``).
_ANALYSIS_STATUSES = frozenset({"live", "final"})
_CLOSED_REASONS = frozenset({"complete", "stalled", "finalize_failed"})


def _analysis_status_of(row: dict) -> tuple[str | None, str | None]:
    """``(analysisStatus, closedReason)`` from an entity row's metadata.

    Any schema-keyed sub-document (what the governed metadata route writes, the later
    write: how a live interview is closed) first, then the flat metadata a pipeline mints
    with: the same two reads, in the same order, as the entity indexer. The reason is
    read from the document the status came from.
    """
    metadata = row.get("metadata")
    if not isinstance(metadata, dict):
        return None, None
    documents = [*(v for v in metadata.values() if isinstance(v, dict)), metadata]
    for doc in documents:
        status = doc.get("analysisStatus")
        if isinstance(status, str) and status.strip() in _ANALYSIS_STATUSES:
            reason = doc.get("closedReason")
            final_reason = (
                reason.strip()
                if status.strip() == "final"
                and isinstance(reason, str)
                and reason.strip() in _CLOSED_REASONS
                else None
            )
            return status.strip(), final_reason
    return None, None


def _description_of(row: dict) -> str | None:
    """The counterpart's own-type ``description``, else its flat or CORE one.

    A summarised interview or monologue keeps its summary in its own-type sub-document
    (``metadata[<schema id>]["description"]``), so the schema-keyed documents are read
    first, then the flat metadata a pipeline mints with, then the CORE ``description``.
    """
    metadata = row.get("metadata")
    documents = []
    if isinstance(metadata, dict):
        documents = [*(v for v in metadata.values() if isinstance(v, dict)), metadata]
    for doc in [*documents, row]:
        description = doc.get("description")
        if isinstance(description, str) and description.strip():
            return description.strip()
    return None


def _name_people_who_linked(tenant_id: str, items: list[dict]) -> None:
    """Fill ``linkedBy.name`` for links a PERSON made.

    A pipeline's or an agent's name is on the link already. A person's is not (the stamp
    holds an id), and the page cannot look it up for a reader without ``users:list``, who
    then saw "A person" on every row. So the service names them here, on its own identity
    (``infra.people_directory``). Only rows on this page are named, one directory read at
    most, and a failed lookup leaves ``name`` empty: the row still renders.
    """
    unnamed = [
        item["linkedBy"]
        for item in items
        if isinstance(item.get("linkedBy"), dict)
        and item["linkedBy"].get("type") == "user"
        and not item["linkedBy"].get("name")
        and item["linkedBy"].get("id")
    ]
    if not unnamed:
        return
    names = people_directory.names_of(tenant_id, (block["id"] for block in unnamed))
    for block in unnamed:
        block["name"] = names.get(block["id"], "")


#: The longest text value a table cell carries. A column is a cell, not a document: a
#: summary belongs in the row's description, which has its own channel.
_MAX_FIELD_CHARS = 512


def _field_value(value: object) -> str | int | float | bool | None:
    """One counterpart field as a table cell can draw it, else ``None``.

    Scalars only. A list or an object is not a cell, and the table would print it as
    nothing; a blank string is no value. DynamoDB hands numbers back as ``Decimal``.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (int, float)):
        return value if value == value and abs(value) != float("inf") else None
    if isinstance(value, str):
        text = value.strip()
        return text[:_MAX_FIELD_CHARS] or None
    return None


def _fields_of(row: dict, names: list[str]) -> dict[str, str | int | float | bool]:
    """The named fields of an entity row that have a value a cell can draw.

    Read like the description and the status: the schema-keyed sub-documents first (what
    the governed metadata route writes), then the flat metadata a pipeline mints with.
    Only ``metadata`` is read, never the row's own attributes, so a name cannot reach a
    key the entity page does not already show.
    """
    metadata = row.get("metadata")
    if not isinstance(metadata, dict):
        return {}
    documents = [*(v for v in metadata.values() if isinstance(v, dict)), metadata]
    found: dict[str, str | int | float | bool] = {}
    for name in names:
        for doc in documents:
            value = _field_value(doc.get(name))
            if value is not None:
                found[name] = value
                break
    return found


def _attach_counterpart_analysis_status(
    tenant_id: str, items: list[dict], target_fields: list[str] | None = None
) -> None:
    """Put a counterpart's ``analysisStatus``/``closedReason`` and ``description`` on its row.

    A person's or organization's interview list shows each interview's live or final badge, a story's proposal list shows the other story's badge, and a
    story's parts list shows each interview's or monologue's description (live-stories). The relationship projection's display snapshot carries no metadata, so
    both are read from the counterpart's own row: at most ``pageSize`` deduplicated
    DynamoDB point reads, and only for those counterpart types. Absent (not ``None``) on
    every other row, so their wire shape is unchanged.

    ``target_fields`` are the counterpart fields a relationship table asked for as columns
    (``tableColumns``). They ride the same read, as ``counterpart.fields`` holding only the
    names that have a value; with any asked for, every live counterpart is read, whatever
    its type. Absent when none were asked for or none has a value.

    Best-effort, like the art pass: these are decoration on a row, so a read fault leaves
    them off rather than failing the section read.
    """
    wanted = target_fields or []
    pending = [
        item
        for item in items
        if (wanted or item["counterpart"]["entityTypeId"] in (_ANALYSED_TYPES | _DESCRIBED_TYPES))
        and not item["counterpart"]["tombstone"]
        and item["counterpart"]["entityId"]
    ]
    if not pending:
        return
    try:
        rows_by_id: dict[str, dict] = {}
        for entity_id in {str(item["counterpart"]["entityId"]) for item in pending}:
            row = _repository.get(tenant_id, entity_id)
            if row is not None:
                rows_by_id[entity_id] = row
        for item in pending:
            counterpart = item["counterpart"]
            row = rows_by_id.get(str(counterpart["entityId"]))
            if row is None:
                continue
            if counterpart["entityTypeId"] in _ANALYSED_TYPES:
                status, reason = _analysis_status_of(row)
                if status is not None:
                    counterpart["analysisStatus"] = status
                    counterpart["closedReason"] = reason
            if counterpart["entityTypeId"] in _DESCRIBED_TYPES:
                description = _description_of(row)
                if description is not None:
                    counterpart["description"] = description
            if wanted:
                fields = _fields_of(row, wanted)
                if fields:
                    counterpart["fields"] = fields
    except Exception:  # noqa: BLE001 — decoration, never fail the section read
        logger.warning(
            "counterpart status/description read failed; serving rows without them",
            extra={"tenant_id": tenant_id, "rows": len(pending)},
            exc_info=True,
        )


def _attach_counterpart_art(tenant_id: str, items: list[dict]) -> None:
    """Fill missing counterpart thumbnails from the shared art resolver, in place.

    The relationship projection embeds each counterpart's display snapshot with
    a thumbnail resolved from the type's ``thumbnail_field`` BINDING only — it
    knows nothing of primary assets. So a person entity whose card shows their
    primary photo on the entities page rendered a monogram in every
    relationship section. This pass resolves art (key art → primary-asset
    thumbnail + type) for the rows that arrived without one, through the exact
    resolver the list/detail routes use, so the two surfaces can never disagree.

    Cost: ≤ pageSize deduplicated DynamoDB point reads plus the resolver's one
    catalog scan and one OpenSearch pair query. Rows whose snapshot already
    carries a binding thumbnail are left alone (that IS the curator's choice,
    and it is an image — ``thumbnailAssetType`` stays ``None``); tombstoned
    counterparts keep their retained snapshot untouched.

    Best-effort by design: art is decoration on a relationship row, so a
    resolution fault degrades those cards to monograms rather than failing the
    section read — the same posture as ``asset_link_art``.
    """
    pending = [
        item
        for item in items
        if not item["counterpart"]["thumbnail"]
        and not item["counterpart"]["tombstone"]
        and item["counterpart"]["entityId"]
    ]
    if not pending:
        return
    try:
        rows_by_id: dict[str, dict] = {}
        for entity_id in {str(item["counterpart"]["entityId"]) for item in pending}:
            row = _repository.get(tenant_id, entity_id)
            if row is not None:
                rows_by_id[entity_id] = row
        art_by_entity = resolve_entity_art(_repository, tenant_id, list(rows_by_id.values()))
        for item in pending:
            art = art_by_entity.get(str(item["counterpart"]["entityId"]))
            if art:
                item["counterpart"]["thumbnail"] = art.thumbnail
                item["counterpart"]["thumbnailAssetType"] = art.asset_type
                item["counterpart"]["thumbnailAssetId"] = art.asset_id
                if art.edge_relationship_id:
                    # camelCase spelled out: this route serialises with
                    # convert_case=False, so the shape here IS the wire shape.
                    item["counterpart"]["primaryAssetEdge"] = {
                        "relationshipId": art.edge_relationship_id,
                        "relationshipType": art.edge_relationship_type or "",
                        "startTime": art.edge_start_time,
                        "endTime": art.edge_end_time,
                        "guestStartTime": art.edge_guest_start_time,
                        "parts": [dict(part) for part in art.edge_parts or ()] or None,
                    }
    except Exception:  # noqa: BLE001 — decoration, never fail the section read
        logger.warning(
            "counterpart art resolution failed; serving monograms",
            extra={"tenant_id": tenant_id, "rows": len(pending)},
            exc_info=True,
        )
