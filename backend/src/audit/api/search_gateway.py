"""OpenSearch read adapter for the Activity API.

Queries the ``activity-events-read`` alias (one index family; the write side is
``backend/src/audit/workers/index_audit_events/search_gateway.py``). Three
reads: the filtered list, the facet aggregations that drive the UI's filter
dropdowns, and a single event by id.

Pagination is a tiebroken ``search_after``: the sort is
``[timestamp desc, event_id desc]`` and the cursor is the base64-encoded JSON
of the last hit's sort values. Sorting on timestamp alone silently skipped or
duplicated events that shared a millisecond — a burst of pipeline events
routinely does — because ``search_after`` resumes strictly after the sort key.
``event_id`` is unique, so the pair is a total order.
"""

import base64
import binascii
import json
import os

from domain.exceptions import FgacDenialError, OpenSearchError
from opensearchpy.exceptions import AuthorizationException, OpenSearchException

from models import AUTH_DECISION_DETAIL_TYPE, ActivityQueryRequest

ACTIVITY_EVENTS_READ_ALIAS = os.environ.get("ACTIVITY_EVENTS_READ_ALIAS", "activity-events-read")

#: Facet fields surfaced to the UI's filter dropdowns, with per-field bucket
#: ceilings. Deliberately small: a facet is a navigation aid, not an export.
_FACET_FIELDS: dict[str, int] = {
    "action_type": 50,
    "resource_type": 50,
    "severity": 4,
    "source": 50,
    "detail_type": 100,
}


def _get_client():
    from opensearch_client import get_client

    return get_client()


def encode_cursor(sort_values: list) -> str:
    """Opaque cursor: base64 of the hit's ``sort`` array (timestamp, event_id)."""
    return base64.urlsafe_b64encode(json.dumps(sort_values).encode()).decode()


def decode_cursor(cursor: str) -> list:
    """Decode a cursor; a malformed one raises ``ValueError`` (caller → 400)."""
    try:
        values = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (ValueError, binascii.Error) as e:
        raise ValueError("malformed pagination cursor") from e
    # Element types too: a tampered cursor of objects/arrays passes the shape
    # check, reaches search_after, and OpenSearch's parse error would surface
    # as a 500 where every other malformed cursor is a 400.
    if (
        not isinstance(values, list)
        or len(values) != 2
        or not all(isinstance(v, str | int | float) for v in values)
    ):
        raise ValueError("malformed pagination cursor")
    return values


def _filters(query: ActivityQueryRequest) -> tuple[list[dict], list[dict]]:
    """The (must, must_not) clause lists shared by the list, facet and export reads.

    Every term below addresses a bare ``keyword`` field — the exact-match form.
    A ``.keyword`` suffix here does not error, it just matches NOTHING (there is
    no multi-field on this index), and because the tenant term is mandatory for
    a tenant-scoped caller that bug once made every query return zero results.
    """
    must: list[dict] = []
    must_not: list[dict] = []
    if query.tenant_id:
        must.append({"term": {"tenant_id": query.tenant_id}})
    elif not query.platform_scope:
        # No tenant AND not platform scope → nothing is in scope. Guard against a
        # scope-less query silently returning every tenant's records.
        raise FgacDenialError("activity query requires a tenant scope or platform authority")
    for field in (
        "detail_type",
        "source",
        "actor_id",
        "actor_type",
        "action_type",
        "resource_type",
        "resource_id",
        "severity",
    ):
        value = getattr(query, field)
        if value:
            must.append({"term": {field: value}})
    if query.q:
        must.append({"match": {"summary": {"query": query.q, "operator": "and"}}})
    if query.created_after or query.created_before:
        range_filter: dict = {}
        if query.created_after:
            range_filter["gte"] = query.created_after
        if query.created_before:
            range_filter["lte"] = query.created_before
        must.append({"range": {"timestamp": range_filter}})
    if not query.include_auth_decisions:
        must_not.append({"term": {"detail_type": AUTH_DECISION_DETAIL_TYPE}})
    return must, must_not


def search_activity_events(query: ActivityQueryRequest) -> dict:
    """The filtered, tiebroken-paginated list.

    Scope (mutually exclusive):
    * tenant scope — ``tenant_id`` present → hard tenant term (a tenant admin
      cannot see another tenant's records; enforced at the route via context).
    * platform scope — ``platform_scope=True`` and no ``tenant_id`` → NO tenant
      term (cross-tenant); a platform admin may still narrow to one tenant by
      passing ``tenant_id``.
    """
    must, must_not = _filters(query)
    body: dict = {
        "query": {"bool": {"must": must, "must_not": must_not}},
        "size": query.page_size,
        "sort": [
            {"timestamp": {"order": "desc", "unmapped_type": "date"}},
            {"event_id": {"order": "desc", "unmapped_type": "keyword"}},
        ],
    }
    if query.cursor:
        body["search_after"] = decode_cursor(query.cursor)

    try:
        resp = _get_client().search(index=ACTIVITY_EVENTS_READ_ALIAS, body=body)
    except AuthorizationException as e:
        raise FgacDenialError(str(e)) from e
    except OpenSearchException as e:
        raise OpenSearchError(str(e)) from e

    hits = resp.get("hits", {}).get("hits", [])
    items = [h["_source"] for h in hits]
    next_cursor = encode_cursor(hits[-1]["sort"]) if len(hits) == query.page_size else None
    return {"items": items, "next_cursor": next_cursor}


def facet_activity_events(query: ActivityQueryRequest) -> dict:
    """Term buckets for the filter dropdowns, under the same scope and filters.

    The actor facet aggregates on ``actor_id`` (unique) and carries each
    bucket's most recent ``actor_label`` so the UI can show the human name while
    filtering on the stable id — two people named Ann Smith stay two entries.
    """
    must, must_not = _filters(query)
    aggs: dict = {
        field: {"terms": {"field": field, "size": size}} for field, size in _FACET_FIELDS.items()
    }
    aggs["actor_id"] = {
        "terms": {"field": "actor_id", "size": 50},
        "aggs": {
            "label": {
                "top_hits": {
                    "size": 1,
                    "sort": [{"timestamp": {"order": "desc"}}],
                    "_source": ["actor_label", "actor_type"],
                }
            }
        },
    }
    body = {
        "query": {"bool": {"must": must, "must_not": must_not}},
        "size": 0,
        "aggs": aggs,
    }
    try:
        resp = _get_client().search(index=ACTIVITY_EVENTS_READ_ALIAS, body=body)
    except AuthorizationException as e:
        raise FgacDenialError(str(e)) from e
    except OpenSearchException as e:
        raise OpenSearchError(str(e)) from e

    aggregations = resp.get("aggregations", {})
    facets: dict = {
        field: [
            {"value": b["key"], "count": b["doc_count"]}
            for b in aggregations.get(field, {}).get("buckets", [])
        ]
        for field in _FACET_FIELDS
    }
    actors = []
    for bucket in aggregations.get("actor_id", {}).get("buckets", []):
        label_hits = bucket.get("label", {}).get("hits", {}).get("hits", [])
        source = label_hits[0]["_source"] if label_hits else {}
        actors.append(
            {
                "value": bucket["key"],
                "count": bucket["doc_count"],
                "label": source.get("actor_label"),
                "actor_type": source.get("actor_type"),
            }
        )
    facets["actor_id"] = actors
    return facets


def get_activity_event(
    event_id: str, *, tenant_id: str | None, platform_scope: bool
) -> dict | None:
    """One event by id, under the same scope rules as the list.

    Index-first because the index serves the hot window the UI reads;
    the route falls back to DynamoDB for an event the index has aged out or
    not yet ingested.
    """
    must: list[dict] = [{"term": {"event_id": event_id}}]
    if tenant_id:
        must.append({"term": {"tenant_id": tenant_id}})
    elif not platform_scope:
        raise FgacDenialError("activity read requires a tenant scope or platform authority")
    try:
        resp = _get_client().search(
            index=ACTIVITY_EVENTS_READ_ALIAS,
            body={"query": {"bool": {"must": must}}, "size": 1},
        )
    except AuthorizationException as e:
        raise FgacDenialError(str(e)) from e
    except OpenSearchException as e:
        raise OpenSearchError(str(e)) from e
    hits = resp.get("hits", {}).get("hits", [])
    return hits[0]["_source"] if hits else None
