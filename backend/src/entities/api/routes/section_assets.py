"""GET /entities/<entity_id>/sections/assets — the asset-section rows.

Serves the entity page's asset section from the asset-links
read-plane projection — ONE OpenSearch query on the entities read plane,
never Neptune and never the asset domain (the only infra
surfaces this module imports are the entity repository existence read and
the OpenSearch section gateway).

Chip filters: ``assetType`` is the fixed type-filter chip (a term on
``source_display.type`` — the SAME field the context summary's by_type
counts bucket on), and ``predicates`` is the saved-filter chip substrate — a
URL-encoded JSON object term-matched per field against the projection's
``predicates.{field}`` flat_object sub-fields. Malformed JSON, a non-object,
more than 10 keys, or non-scalar values are typed 400s.

Shared 1.6 semantics (mirrored by section_relationships):
- Typed-400 validation first, then the existence gate (404 absent or
  soft-deleted — context_summary precedent), then the ONE gateway read.
- ``pageSize`` default 25, max 100 — out of range is a typed 400,
  never a silent clamp. ``previewSize`` is a client concern: previews call
  with ``pageSize=<previewSize>``; nothing server-side beyond honoring it.
- Cursor = opaque urlsafe-base64 JSON of the OpenSearch ``search_after``
  array (bad cursor → typed 400); deterministic via the gateway's
  ``relationship_id asc`` tiebreak.
- Tombstones pass through UNFILTERED: the display block carries the
  projection's ``tombstone`` flag + retained snapshot — never a live 404 link.
- Zero instances → 200 with ``items: []``, total 0, no cursor (honest empty).
- ``total`` = the section query's own ``hits.total`` (count=list —
  same filters as the counts' asset half), via ``meta.summary.total``.
- ``Cache-Control: private`` on 200s (per-principal rows, post-envelope).
  The route permission is edge-only (``entities:read`` in the authorizer
  table); the entities API has no in-Lambda permission check, consistent
  with the domain precedent.
"""

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from handler import app, logger, tracer
from infra.repositories import EntityRepository
from infra.search_gateway import section_asset_rows
from routes.section_common import (
    decode_search_after_cursor,
    encode_search_after_cursor,
    parse_page_size,
    parse_predicates,
    parse_sort,
)

from shared_utilities import get_current_context, paginated_response

_repository = EntityRepository()


@app.get("/entities/<entity_id>/sections/assets")
@tracer.capture_method
def get_section_assets(entity_id: str):
    """Return one server-paginated asset-section page (optional chip filters).

    Raises:
        BadRequestError: 400 on malformed ``predicates`` (invalid JSON,
            non-object, >10 keys, non-scalar values), non-whitelisted
            ``sort``/``order``, out-of-range ``pageSize``, or a malformed
            ``cursor`` (validation-first).
        NotFoundError: 404 when the entity does not exist for the caller's
            tenant (a Trash entry still opens, read-only).
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    asset_type = params.get("assetType") or None
    # Word search over the asset's title and string predicate values.
    search = (params.get("search") or "").strip() or None
    predicates = parse_predicates(params)
    sort_field, sort_order = parse_sort(params)
    page_size = parse_page_size(params)
    search_after = decode_search_after_cursor(params)

    item = _repository.get(ctx.tenant_id, entity_id)
    # A Trash entry (or one being purged) still opens, read-only;
    # only an absent or purged entity is 404.
    if item is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")

    rows, next_search_after, total = section_asset_rows(
        ctx.tenant_id,
        entity_id,
        asset_type=asset_type,
        predicates=predicates,
        sort_field=sort_field,
        sort_order=sort_order,
        page_size=page_size,
        search_after=search_after,
        search=search,
    )

    items = []
    for row in rows:
        display = row.get("source_display") or {}
        items.append(
            {
                "relationshipId": row.get("relationship_id"),
                "assetId": row.get("source_id"),
                "relationshipType": row.get("relationship_type"),
                # The PAGE entity's state as projected on the link (``active`` |
                # ``trashed`` | ``gone``), so a Trash entry's asset rows read "In trash".
                "entityStatus": (row.get("target_display") or {}).get("status"),
                "display": {
                    "title": display.get("title"),
                    "thumbnail": display.get("thumbnail"),
                    "assetType": display.get("type"),
                    # The flag rides the row — tombstones render, never 404.
                    "tombstone": bool(display.get("tombstone", False)),
                },
                # Predicates + edge metadata verbatim: user-authored field ids
                # must NOT be case-converted (convert_case=False below).
                "predicates": row.get("predicates") or {},
                "metadata": row.get("edge_metadata") or {},
                "createdAt": row.get("created_at"),
            }
        )

    logger.info(
        "Section assets read",
        extra={
            "entity_id": entity_id,
            "section": "assets",
            "asset_type": asset_type,
            "predicate_fields": sorted(predicates) if predicates else [],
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
        summary={"total": total},
    )
    response.headers["Cache-Control"] = "private"
    return response
