"""OpenSearch read-projection gateway — the SOLE criteria→query compiler.

Static query mediation: All Reviews, custom-queue contents, badge counts,
and ``requestedBy`` listings read the ``reviews-0001`` projection here; My Reviews
and Next Review never touch this module (they read GSI2 in ``repositories.py``).

Every composed query is assembled in one fixed order:

    tenant term → visibility clause → queue criteria → request filters

so the tenant isolation term and the object-level visibility clause
 are structurally impossible to omit. The visibility clause is defined
exactly once (:func:`visibility_clause`) and reused by list + queue + count
paths. Projection documents are ``snake_case`` (indexer convention); the
API edge maps them to camelCase via ``paginated_response``/``to_camel_case_dict``
— this module returns raw ``_source`` docs untouched.

When the projection is unavailable the gateway raises the typed 503
``SearchUnavailableError`` — there is no DynamoDB fallback and no
hand-built error dict (the pipelines search path's hand-built dicts are the
explicit anti-pattern).
"""

from __future__ import annotations

import os
from typing import Any

from domain.access import PERM_ADMIN
from domain.errors import SearchUnavailableError
from domain.identity import PROPOSAL_GROUPS, proposal_group, proposal_kinds_in_group
from domain.models import Filter, FilterAssignee, Priority
from opensearchpy.exceptions import (
    AuthorizationException,
    OpenSearchException,
)

from shared_utilities.api_helpers import to_camel_case_dict
from shared_utilities.request_context import RequestContext, get_request_context

# The read alias/index the indexer upserts into. Kept overridable so
# tests and future rollover aliases do not hard-code the physical index name.
REVIEWS_INDEX = os.environ.get("REVIEWS_INDEX", "reviews-0001")

# Statuses under which assignment rows are open: a decision-finalizing
# transition — including changes_requested — drops the row's GSI2 keys.
_ASSIGNMENT_OPEN_STATUSES = ["pending", "in_progress"]


def _get_client() -> Any:
    """Lazily construct the SigV4 OpenSearch client (cold-start safe)."""
    from opensearch_client import get_client

    return get_client()


# ---------------------------------------------------------------------------
# Canonical clauses (composed once, reused everywhere)
# ---------------------------------------------------------------------------


def tenant_filter(tenant_id: str) -> dict:
    """The mandatory tenant isolation term.

    Present on EVERY composed query — the NFR-S1 guardrail test asserts it.
    """
    return {"term": {"tenant_id": tenant_id}}


def visibility_clause(ctx: RequestContext, member_queue_ids: list[str] | None = None) -> list[dict]:
    """The object-level visibility clause.

        queue_id IN caller's queues OR assignees contains user
        OR requested_by = user OR mentioned_users contains user

    ``member_queue_ids`` are the queues the caller is a member of (resolved by the route
    from the member rows and the caller's teams). ``reviews:admin`` short-circuits to an
    empty list (the tenant term still bounds the query). *Acting* is always re-gated on
    the item by ``domain/access.py``.
    """
    if ctx.has_permission(PERM_ADMIN):
        return []

    should: list[dict] = [
        {"term": {"assignees": ctx.user_id}},
        {"term": {"requested_by": ctx.user_id}},
        {"term": {"mentioned_users": ctx.user_id}},
    ]
    if member_queue_ids:
        should.append({"terms": {"queue_id": list(member_queue_ids)}})

    return [{"bool": {"should": should, "minimum_should_match": 1}}]


def _filter_criteria(flt: Filter, ctx: RequestContext) -> list[dict]:
    """Compile a saved filter's criteria into terms (compiled here, never persisted)."""
    c = flt.criteria
    filters: list[dict] = []
    if c.review_types:
        filters.append({"terms": {"type_id": list(c.review_types)}})
    if c.priorities:
        filters.append({"terms": {"priority_label": [_priority_value(p) for p in c.priorities]}})
    if c.queue_ids:
        filters.append({"terms": {"queue_id": list(c.queue_ids)}})
    if c.statuses:
        filters.append({"terms": {"status": [s.value for s in c.statuses]}})
    if c.assignee == FilterAssignee.ME:
        filters.append({"term": {"assignees": ctx.user_id}})
        filters.append({"terms": {"status": _ASSIGNMENT_OPEN_STATUSES}})
    elif c.assignee == FilterAssignee.UNASSIGNED:
        filters.append({"term": {"unassigned": True}})
        filters.append({"terms": {"status": _ASSIGNMENT_OPEN_STATUSES}})
    return filters


def _priority_value(priority: Priority | str) -> str:
    return priority.value if isinstance(priority, Priority) else str(priority)


def _request_filters(filters: dict[str, Any] | None) -> list[dict]:
    """Compile request-supplied filters (statuses/assignee/type/priority/assetId/requestedBy)."""
    filters = filters or {}
    compiled: list[dict] = []
    statuses = list(filters.get("statuses") or [])
    if len(statuses) == 1:
        compiled.append({"term": {"status": statuses[0]}})
    elif statuses:
        compiled.append({"terms": {"status": statuses}})
    # The saved filter's assignee rules: held by this user, or held by nobody, and open.
    if filters.get("assignee_user"):
        compiled.append({"term": {"assignees": filters["assignee_user"]}})
        compiled.append({"terms": {"status": _ASSIGNMENT_OPEN_STATUSES}})
    elif filters.get("unassigned"):
        compiled.append({"term": {"unassigned": True}})
        compiled.append({"terms": {"status": _ASSIGNMENT_OPEN_STATUSES}})
    if filters.get("type_id"):
        compiled.append({"term": {"type_id": filters["type_id"]}})
    if filters.get("priority"):
        # Request filters carry a priority LABEL ("urgent") — match the
        # projection's ``priority_label`` facet, not the sort-only ordinal.
        compiled.append({"term": {"priority_label": _priority_value(filters["priority"])}})
    if filters.get("asset_id"):
        compiled.append({"term": {"asset_ids": filters["asset_id"]}})
    if filters.get("requested_by"):
        compiled.append({"term": {"requested_by": filters["requested_by"]}})
    if filters.get("queue_id"):
        compiled.append({"term": {"queue_id": filters["queue_id"]}})
    if filters.get("proposal_kind"):
        # identity.proposal items only carry this projection field.
        compiled.append({"term": {"proposal_kind": filters["proposal_kind"]}})
    if filters.get("proposal_group"):
        # A family of kinds (``voice``): its kinds as terms, so the field stays a keyword
        # match and an unknown family matches nothing.
        compiled.append(
            {"terms": {"proposal_kind": proposal_kinds_in_group(filters["proposal_group"])}}
        )
    return compiled


def _compose_filters(
    ctx: RequestContext,
    *,
    member_queue_ids: list[str] | None = None,
    flt: Filter | None = None,
    request_filters: dict[str, Any] | None = None,
) -> list[dict]:
    """Assemble the full filter list in the fixed order.

    tenant term → visibility clause → filter criteria → request filters. Every
    caller composes through here so the ordering (and the tenant term) is never
    skipped.
    """
    composed: list[dict] = [tenant_filter(ctx.tenant_id)]
    composed.extend(visibility_clause(ctx, member_queue_ids))
    if flt is not None:
        composed.extend(_filter_criteria(flt, ctx))
    composed.extend(_request_filters(request_filters))
    return composed


# ---------------------------------------------------------------------------
# Query execution
# ---------------------------------------------------------------------------


def _run_search(body: dict) -> dict:
    """Execute a search, mapping OpenSearch failures to the typed 503."""
    try:
        return _get_client().search(index=REVIEWS_INDEX, body=body)
    except AuthorizationException as exc:  # FGAC / scope denial
        raise SearchUnavailableError(str(exc)) from exc
    except OpenSearchException as exc:
        raise SearchUnavailableError(str(exc)) from exc
    except Exception as exc:  # connection/network/unexpected — still visible
        raise SearchUnavailableError(str(exc)) from exc


def _sort_clause() -> list[dict]:
    """Sort: overdue first, then priority, then SLA proximity, then FIFO."""
    return [
        {"is_overdue": {"order": "desc", "unmapped_type": "boolean"}},
        {"priority_ordinal": {"order": "asc", "unmapped_type": "keyword"}},
        {"due_at": {"order": "asc", "unmapped_type": "date"}},
        {"created_at": {"order": "asc", "unmapped_type": "date"}},
        # Unique tiebreaker: search_after over a non-unique tuple skips or repeats rows
        # that tie on every other key, which batch-created reviews routinely do.
        {"id": {"order": "asc"}},
    ]


def search_reviews(
    ctx: RequestContext | None = None,
    *,
    member_queue_ids: list[str] | None = None,
    request_filters: dict[str, Any] | None = None,
    page_size: int = 20,
    cursor: str | None = None,
    free_text: str | None = None,
) -> dict:
    """All Reviews / ``requestedBy`` listing. Returns ``{items, next_cursor}``.

     The composed query always carries the tenant term + visibility clause.
    ``items`` are raw snake_case ``_source`` docs — the route
     maps them to camelCase at the edge.
    """
    ctx = ctx or get_request_context()
    query: dict[str, Any] = {
        "bool": {
            "filter": _compose_filters(
                ctx, member_queue_ids=member_queue_ids, request_filters=request_filters
            )
        }
    }
    if free_text:
        query["bool"]["must"] = [
            {"multi_match": {"query": free_text, "fields": ["title", "instructions"]}}
        ]

    body: dict[str, Any] = {
        "query": query,
        "size": page_size,
        "sort": _sort_clause(),
    }
    if cursor:
        body["search_after"] = _decode_after(cursor)

    resp = _run_search(body)
    return _to_page(resp)


def search_filter(
    flt: Filter,
    ctx: RequestContext | None = None,
    *,
    member_queue_ids: list[str] | None = None,
    request_filters: dict[str, Any] | None = None,
    page_size: int = 20,
    cursor: str | None = None,
    free_text: str | None = None,
) -> dict:
    """A saved filter's contents. Returns ``{items, next_cursor}``."""
    ctx = ctx or get_request_context()
    filters = _compose_filters(
        ctx, member_queue_ids=member_queue_ids, flt=flt, request_filters=request_filters
    )
    body: dict[str, Any] = {
        "query": {"bool": {"filter": filters}},
        "size": page_size,
        "sort": _sort_clause(),
    }
    if free_text:
        body["query"]["bool"]["must"] = [
            {"multi_match": {"query": free_text, "fields": ["title", "instructions"]}}
        ]
    if cursor:
        body["search_after"] = _decode_after(cursor)
    return _to_page(_run_search(body))


def summary(
    ctx: RequestContext | None = None,
    *,
    member_queue_ids: list[str] | None = None,
    flt: Filter | None = None,
    queue_id: str | None = None,
    requested_by: str | None = None,
) -> dict[str, int]:
    """Whole-collection tallies for a listing (``meta.summary``).

    One size=0 aggregation over the same composed filters as the listing, so the tiles,
    badge and table describe the same collection.
    """
    ctx = ctx or get_request_context()
    filters = _compose_filters(ctx, member_queue_ids=member_queue_ids, flt=flt)
    if queue_id:
        filters.append({"term": {"queue_id": queue_id}})
    if requested_by:
        filters.append({"term": {"requested_by": requested_by}})
    open_only = {"terms": {"status": _ASSIGNMENT_OPEN_STATUSES}}
    body = {
        "size": 0,
        "track_total_hits": True,
        "query": {"bool": {"filter": filters}},
        "aggs": {
            "statuses": {"terms": {"field": "status", "size": 20}},
            "overdue": {"filter": {"term": {"is_overdue": True}}},
            "unassigned": {
                "filter": {"bool": {"filter": [open_only, {"term": {"unassigned": True}}]}}
            },
            "unstaffed": {
                "filter": {"bool": {"filter": [open_only, {"term": {"needs_staffing": True}}]}}
            },
        },
    }
    resp = _run_search(body)
    aggs = resp.get("aggregations", {}) or {}
    by_status = {
        b.get("key"): int(b.get("doc_count", 0))
        for b in (aggs.get("statuses", {}) or {}).get("buckets", [])
    }
    total = int(resp.get("hits", {}).get("total", {}).get("value", 0))

    def count(name: str) -> int:
        return int((aggs.get(name, {}) or {}).get("doc_count", 0))

    return {
        "total": total,
        "pending": by_status.get("pending", 0),
        "in_progress": by_status.get("in_progress", 0),
        "changes_requested": by_status.get("changes_requested", 0),
        "approved": by_status.get("approved", 0),
        "partially_approved": by_status.get("partially_approved", 0),
        "rejected": by_status.get("rejected", 0),
        "timed_out": by_status.get("timed_out", 0),
        "cancelled": by_status.get("cancelled", 0),
        "overdue": count("overdue"),
        "unassigned": count("unassigned"),
        "unstaffed": count("unstaffed"),
    }


def proposal_group_counts(
    ctx: RequestContext | None = None,
    *,
    member_queue_ids: list[str] | None = None,
    request_filters: dict[str, Any] | None = None,
) -> dict[str, int]:
    """How many identity questions each family holds (``meta.proposalGroups``).

    One size=0 aggregation over the listing's own composed filters, minus its kind and
    family filters: the counts answer "what else is here", so they must not shrink to
    the family already picked. Every family is present, zero included.
    """
    ctx = ctx or get_request_context()
    scope = {
        key: value
        for key, value in (request_filters or {}).items()
        if key not in ("proposal_kind", "proposal_group")
    }
    body = {
        "size": 0,
        "query": {
            "bool": {
                "filter": _compose_filters(
                    ctx, member_queue_ids=member_queue_ids, request_filters=scope
                )
            }
        },
        "aggs": {"kinds": {"terms": {"field": "proposal_kind", "size": 50}}},
    }
    resp = _run_search(body)
    buckets = ((resp.get("aggregations", {}) or {}).get("kinds", {}) or {}).get("buckets", [])
    counts = dict.fromkeys(PROPOSAL_GROUPS, 0)
    for bucket in buckets:
        group = proposal_group(str(bucket.get("key", "")))
        if group in counts:
            counts[group] += int(bucket.get("doc_count", 0))
    return counts


def badge_counts(
    ctx: RequestContext | None = None,
    *,
    queue_ids: list[str],
    filters: list[Filter],
    member_queue_ids: list[str] | None = None,
) -> dict[str, dict[str, int]]:
    """Sidebar counts in one request: per queue (open, unassigned, overdue) and per filter.

    Advisory (projection lag of seconds). Returns ``{"queues": {...}, "filters": {...}}``.
    """
    ctx = ctx or get_request_context()
    open_only = {"terms": {"status": _ASSIGNMENT_OPEN_STATUSES}}
    aggs: dict[str, Any] = {}
    for qid in queue_ids:
        in_queue = [{"term": {"queue_id": qid}}, open_only]
        aggs[f"q:{qid}"] = {
            "filter": {"bool": {"filter": in_queue}},
            "aggs": {
                "unassigned": {"filter": {"term": {"unassigned": True}}},
                "overdue": {"filter": {"term": {"is_overdue": True}}},
            },
        }
    for flt in filters:
        aggs[f"f:{flt.filter_id}"] = {"filter": {"bool": {"filter": _filter_criteria(flt, ctx)}}}
    body = {
        "size": 0,
        "query": {"bool": {"filter": _compose_filters(ctx, member_queue_ids=member_queue_ids)}},
        "aggs": aggs,
    }
    buckets = _run_search(body).get("aggregations", {}) or {}
    queues: dict[str, int | dict[str, int]] = {}
    out_filters: dict[str, int] = {}
    for key, agg in buckets.items():
        kind, _, ident = key.partition(":")
        if kind == "q":
            queues[ident] = {
                "open": int(agg.get("doc_count", 0)),
                "unassigned": int((agg.get("unassigned") or {}).get("doc_count", 0)),
                "overdue": int((agg.get("overdue") or {}).get("doc_count", 0)),
            }
        else:
            out_filters[ident] = int(agg.get("doc_count", 0))
    return {"queues": queues, "filters": out_filters}


# ---------------------------------------------------------------------------
# Cursor helpers (search_after tuple <-> opaque string)
# ---------------------------------------------------------------------------


def _to_page(resp: dict) -> dict:
    hits = resp.get("hits", {}).get("hits", [])
    items = [_project_source(h.get("_source", {})) for h in hits]
    next_cursor = _encode_after(hits[-1]["sort"]) if hits and "sort" in hits[-1] else None
    return {"items": items, "next_cursor": next_cursor}


def _project_source(source: dict) -> dict:
    """Map an internal projection ``_source`` doc to the outward list shape.

    The projection splits priority into an internal ``priority_ordinal`` (sort
    key) + ``priority_label`` (filter facet). The OUTWARD API contract is
    ``priority`` = the label the frontend renders, so surface ``priority_label``
    as ``priority`` here. The internal split fields are dropped from
    the outward payload — the sort/filter contract lives entirely in the index.
    """
    if not isinstance(source, dict):
        return source
    doc = dict(source)
    label = doc.pop("priority_label", None)
    doc.pop("priority_ordinal", None)
    if label is not None:
        doc["priority"] = label
    # subject_states is a map keyed by canonical SUBJECT KEYS — the route passes
    # ``preserve_keys={"subject_states"}`` so the edge converter never touches
    # this subtree. Camelize the VALUE objects here (decided_by → decidedBy)
    # while keeping the key-map keys verbatim.
    states = doc.get("subject_states")
    if isinstance(states, dict):
        doc["subject_states"] = {
            key: to_camel_case_dict(state) if isinstance(state, dict) else state
            for key, state in states.items()
        }
    return doc


def _encode_after(sort_values: list) -> str:
    import base64
    import json

    return base64.urlsafe_b64encode(json.dumps(sort_values, default=str).encode()).decode()


#: Number of keys in :func:`_sort_clause`; a cursor must carry exactly one value per key.
_SORT_KEYS = 5


def _decode_after(cursor: str) -> list:
    """Decode a cursor this gateway issued, or raise 400 ``INVALID_CURSOR``.

    A malformed cursor used to escape as an unhandled 500 (decode error) or reach
    OpenSearch and come back as a retryable 503.
    """
    import base64
    import binascii
    import json

    from domain.errors import InvalidCursorError

    try:
        values = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise InvalidCursorError() from exc
    if not isinstance(values, list) or len(values) != _SORT_KEYS:
        raise InvalidCursorError()
    if not all(v is None or isinstance(v, (str, int, float, bool)) for v in values):
        raise InvalidCursorError()
    return values
