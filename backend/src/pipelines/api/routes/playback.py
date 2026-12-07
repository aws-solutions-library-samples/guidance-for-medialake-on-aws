"""Playback query surfaces.

Two reads, deliberately independent (window-drift tolerance):

* ``GET /pipelines/executions/{executionId}/playback/state`` — the
  current-state document (projection status/taxonomies, causation, root
  resolution, and the reconciler-owned ``playback`` coverage object).
* ``GET /pipelines/executions/{executionId}/playback/events`` — the canonical
  event timeline in the pinned order, cursor-paginated.

State-without-events renders a state header with an empty timeline;
events-without-state renders a timeline with a degraded header. Neither is an
error.
"""

from __future__ import annotations

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from infra.playback_enrichment import enrich_map_chunk_keys
from infra.playback_read import get_state_document, search_events
from infra.search_client import SEARCH_UNAVAILABLE, SearchUnavailableError

from shared_utilities import get_current_context, json_response, paginated_response
from shared_utilities.exceptions import NotFoundError

logger = Logger(child=True)
tracer = Tracer()

_MAX_PAGE_SIZE = 1000
_DEFAULT_PAGE_SIZE = 200


def register_playback_routes(app: APIGatewayRestResolver) -> None:
    """Register the Playback state + event timeline routes."""

    @app.get("/pipelines/executions/<executionId>/playback/state")
    @tracer.capture_method
    def get_playback_state(executionId: str):
        ctx = get_current_context()
        try:
            doc = get_state_document(ctx.tenant_id, executionId)
        except SearchUnavailableError:
            return json_response(data=SEARCH_UNAVAILABLE, status_code=503)
        if doc is None:
            raise NotFoundError(f"No playback state for execution {executionId}")
        return json_response(data=doc)

    @app.get("/pipelines/executions/<executionId>/playback/events")
    @tracer.capture_method
    def get_playback_events(executionId: str):
        ctx = get_current_context()
        params = app.current_event.query_string_parameters or {}

        try:
            page_size = int(params.get("pageSize", _DEFAULT_PAGE_SIZE))
        except (TypeError, ValueError):
            page_size = _DEFAULT_PAGE_SIZE
        page_size = max(1, min(page_size, _MAX_PAGE_SIZE))

        event_types = [t for t in (params.get("eventTypes") or "").split(",") if t] or None
        redrive_epoch: int | None = None
        raw_epoch = params.get("redriveEpoch")
        if raw_epoch is not None:
            try:
                redrive_epoch = int(raw_epoch)
            except (TypeError, ValueError):
                redrive_epoch = None

        try:
            events, next_cursor = search_events(
                ctx.tenant_id,
                executionId,
                cursor=params.get("cursor"),
                limit=page_size,
                event_types=event_types,
                redrive_epoch=redrive_epoch,
            )
        except SearchUnavailableError:
            return json_response(data=SEARCH_UNAVAILABLE, status_code=503)

        # Chunk_key resolves from the immutable map-run manifest at
        # read time — best-effort, never fails or reshapes the page.
        enrich_map_chunk_keys(ctx.tenant_id, executionId, events)

        return paginated_response(
            items=events,
            next_cursor=next_cursor,
            has_more=next_cursor is not None,
            page_size=page_size,
        )
