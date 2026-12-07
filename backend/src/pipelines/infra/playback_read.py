"""Playback read gateway — state documents + canonical event timeline.

The query surface for the Playback state alias and the event stream. Reads
are tenant-guarded at the query level (term filter — the same mandatory
predicate discipline as ``search_client``), and the two surfaces are
independent by design: **state-without-events and events-without-state are
both legal** when the retention windows drift, so neither read treats
the other's absence as an error.
"""

from __future__ import annotations

import base64
import json
from typing import Any

from aws_lambda_powertools import Logger
from infra.playback_mappings import EVENTS_READ_ALIAS, STATE_READ_ALIAS
from infra.search_client import SearchUnavailableError, _get_client
from opensearchpy.exceptions import OpenSearchException

logger = Logger(child=True)

#: Pinned timeline sort: deterministic intra-execution order, with
#: non-SFN lifecycle/control events (no sequence) intentionally placed ahead
#: of same-timestamp SFN events.
TIMELINE_SORT: list[dict[str, Any]] = [
    {"@timestamp": {"order": "asc"}},
    {"execution_sequence": {"order": "asc", "missing": "_first", "unmapped_type": "long"}},
    {"event_id": {"order": "asc"}},
]

_MAX_PAGE_SIZE = 1000


def get_state_document(tenant_id: str, execution_id: str) -> dict[str, Any] | None:
    """Fetch one execution's current-state document, tenant-guarded.

    Returns ``None`` when absent (archived past the hot window, or not yet
    projected) — the caller decides how to degrade.
    """
    client = _get_client()
    try:
        resp = client.search(
            index=STATE_READ_ALIAS,
            body={
                "query": {
                    "bool": {
                        "must": [
                            {"term": {"tenant_id": tenant_id}},
                            {"term": {"execution_id": execution_id}},
                        ]
                    }
                },
                "size": 1,
            },
        )
    except OpenSearchException as exc:
        logger.exception("Playback state read failed", extra={"execution_id": execution_id})
        raise SearchUnavailableError() from exc
    hits = resp.get("hits", {}).get("hits", [])
    return hits[0]["_source"] if hits else None


def search_events(
    tenant_id: str,
    execution_id: str,
    *,
    cursor: str | None = None,
    limit: int = 200,
    event_types: list[str] | None = None,
    redrive_epoch: int | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Query the canonical event timeline for one execution (pinned order).

    Cursor pagination via ``search_after`` on the pinned sort. Returns
    ``(events, next_cursor)``; an execution with no projected events returns
    an empty page, never an error (events-without-state tolerance works both
    ways).
    """
    limit = max(1, min(int(limit), _MAX_PAGE_SIZE))
    must: list[dict[str, Any]] = [
        {"term": {"tenant_id": tenant_id}},
        {"term": {"execution_id": execution_id}},
    ]
    if event_types:
        must.append({"terms": {"event_type": event_types}})
    if redrive_epoch is not None:
        must.append({"term": {"redrive_epoch": int(redrive_epoch)}})

    body: dict[str, Any] = {
        "query": {"bool": {"must": must}},
        "size": limit,
        "sort": TIMELINE_SORT,
    }
    if cursor:
        try:
            body["search_after"] = json.loads(base64.b64decode(cursor).decode())
        except (ValueError, TypeError):
            logger.warning("Ignoring malformed playback cursor")

    client = _get_client()
    try:
        resp = client.search(index=EVENTS_READ_ALIAS, body=body)
    except OpenSearchException as exc:
        logger.exception("Playback event read failed", extra={"execution_id": execution_id})
        raise SearchUnavailableError() from exc

    hits = resp.get("hits", {}).get("hits", [])
    events = [h["_source"] for h in hits]
    next_cursor = (
        base64.b64encode(json.dumps(hits[-1]["sort"]).encode()).decode()
        if len(hits) == limit
        else None
    )
    return events, next_cursor
