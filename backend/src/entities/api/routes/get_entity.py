"""GET /entities/<entity_id> — fetch a canonical entity from DynamoDB.

DynamoDB is the **authoritative system-of-record** for canonical entities, so
the detail read goes straight to it (not to the eventually-consistent search
index or the graph projection). Returns 404 when the entity does not exist for
the caller's tenant.
"""

from decimal import Decimal

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.edge_time import edge_parts, edge_time_seconds
from domain.identity import MERGED
from handler import app, logger, tracer
from infra.repositories import EntityRepository
from infra.search_gateway import link_totals
from routes.thumbnail_resolution import resolve_entity_art

from models import EntityDetailResponse, PrimaryAssetEdge
from shared_utilities import get_current_context, json_response
from shared_utilities.entity_redirects import follow_redirects

_repository = EntityRepository()


@app.get("/entities/<entity_id>")
@tracer.capture_method
def get_entity(entity_id: str):
    """Return a single entity by id, tenant-scoped, read from DynamoDB.

    ``?resolve=true`` follows ``mergedInto`` to the surviving identity. Without it
    a merged entity returns its own row, carrying ``mergedInto`` so the caller can
    see what happened and decide — which is why merge keeps the row at all: every
    id ever handed out still resolves to something truthful.

    Raises:
        NotFoundError: 404 when no entity with this id exists for the tenant.
    """
    ctx = get_current_context()

    item = _repository.get(ctx.tenant_id, entity_id)
    if item is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")

    if _wants_resolution():
        item = _follow_merge_chain(ctx.tenant_id, item)

    response = EntityDetailResponse.from_item(item)
    art = resolve_entity_art(_repository, ctx.tenant_id, [item]).get(response.entity_id)
    if art:
        response.thumbnail = art.thumbnail
        response.thumbnail_asset_type = art.asset_type
    response.primary_asset_edge = _primary_asset_edge(ctx.tenant_id, response)
    try:
        response.relationship_count, response.asset_count = link_totals(
            ctx.tenant_id, response.entity_id
        )
    except Exception:  # noqa: BLE001 — decoration; the detail read stands without counts
        logger.warning("entity detail: link counts unavailable", extra={"entity_id": entity_id})
    return json_response(response)


#: Edge metadata keys that carry an in/out point, in seconds. ``startTime`` /
#: ``endTime`` are what the news-persona pipeline writes onto ``contains-interview``
#: (and onto asset -> participant edges); the same keys the asset section and the
#: asset page's Entities tab already read, so one vocabulary end to end.
_EDGE_START_KEYS = ("startTime", "start_time")
_EDGE_END_KEYS = ("endTime", "end_time")
#: Where the guest's first turn starts on a ``contains-interview`` / ``part-of-story``
#: edge, written by ``reconcile-live-partition`` 1.5.0.
_EDGE_GUEST_START_KEYS = ("guestStartTime", "guest_start_time")


def _first_present(metadata: dict, keys: tuple[str, ...]):
    """The first non-empty value under ``keys``, with DynamoDB's Decimal made a float."""
    for key in keys:
        value = metadata.get(key)
        if value is None or value == "":
            continue
        return float(value) if isinstance(value, Decimal) else value
    return None


def _primary_asset_edge(tenant_id: str, response: EntityDetailResponse) -> PrimaryAssetEdge | None:
    """The asset -> entity edge behind the primary asset, or ``None``.

    ONE bounded prefix query on the entity's incoming rows — never the asset's own
    list, which on a long programme is every other interview's link. Among several
    edges from the same asset (a person who speaks in eleven turns is eleven
    ``has-participant`` edges) the EARLIEST in-point wins: the header cues to the
    first appearance, and the asset section lists the rest. An edge with no time
    still counts — the header then plays from 0, which is what it did before.

    Best-effort: this is decoration on the detail read, so a failure degrades to
    "no edge" rather than failing the entity.
    """
    asset_id = response.primary_asset_id
    if not asset_id:
        return None
    try:
        rows = _repository.list_incoming_relationships(tenant_id, response.entity_id)
    except Exception:  # noqa: BLE001 — decoration, never fail the detail read
        return None
    best: PrimaryAssetEdge | None = None
    best_start: float | None = None
    for row in rows:
        if str(row.get("source_id") or "") != asset_id:
            continue
        metadata = row.get("metadata") or {}
        start = _first_present(metadata, _EDGE_START_KEYS)
        end = _first_present(metadata, _EDGE_END_KEYS)
        candidate = PrimaryAssetEdge(
            relationship_id=str(row.get("relationship_id") or ""),
            relationship_type=str(row.get("relationship_type") or ""),
            start_time=start,
            end_time=end,
            guest_start_time=_first_present(metadata, _EDGE_GUEST_START_KEYS),
            parts=edge_parts(metadata.get("parts")),
        )
        # ``edge_time_seconds``, not ``float()``: the real producers write a TIMECODE
        # string (``"00:09:29.219"``), which ``float()`` refuses — so the "earliest wins"
        # rule below silently degraded to "first wins" on exactly the data it exists for.
        # The same reader the list path and the client use, so all three agree on which
        # edge is earliest.
        start_seconds = edge_time_seconds(start)
        if best is None:
            best, best_start = candidate, start_seconds
            continue
        # A timed edge beats an untimed one; among timed edges the earliest wins.
        if start_seconds is not None and (best_start is None or start_seconds < best_start):
            best, best_start = candidate, start_seconds
    return best


def _wants_resolution() -> bool:
    params = app.current_event.query_string_parameters or {}
    return str(params.get("resolve", "")).strip().lower() in {"true", "1", "yes"}


def _follow_merge_chain(tenant_id: str, item: dict) -> dict:
    """Walk ``mergedInto`` to the surviving identity.

    A broken link — the survivor was hard-deleted by erasure — returns the last
    row that DID resolve rather than 404ing. The caller asked for whatever this id
    means now, and "it was merged into something that has since been erased" is
    better answered with the merged row than with a not-found.
    """
    start_id = str(item.get("entity_id") or "")
    rows: dict[str, dict] = {start_id: item}

    def merged_into(entity_id: str) -> str:
        row = rows.get(entity_id)
        if row is None or row.get("lifecycle_state") != MERGED:
            return ""
        target_id = str(row.get("merged_into") or "")
        if not target_id:
            return ""
        if target_id not in rows:
            survivor = _repository.get(tenant_id, target_id)
            if survivor is None:
                return ""
            rows[target_id] = survivor
        return target_id

    return rows[follow_redirects(start_id, merged_into)]
