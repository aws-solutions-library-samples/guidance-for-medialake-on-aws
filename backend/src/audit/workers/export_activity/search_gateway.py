"""OpenSearch pager for the export worker.

Reads the same ``activity-events-read`` alias as the API with the same filter
semantics — the export of a filtered list must contain exactly what the list
showed. The filter builder is intentionally a copy of the API gateway's
(flat ``/var/task`` packaging; no shared audit module between the two bundles);
``backend/tests/audit/workers/export_activity/test_search_gateway.py`` pins the
two sources equal so they cannot drift apart.
"""

import os
from typing import Any

from domain.exceptions import FgacDenialError, OpenSearchError
from opensearchpy.exceptions import AuthorizationException, OpenSearchException

ACTIVITY_EVENTS_READ_ALIAS = os.environ.get("ACTIVITY_EVENTS_READ_ALIAS", "activity-events-read")

#: Mirrors ``models.AUTH_DECISION_DETAIL_TYPE`` in the API bundle.
AUTH_DECISION_DETAIL_TYPE = "AuthorizationDecision"

_TERM_FIELDS = (
    "detail_type",
    "source",
    "actor_id",
    "actor_type",
    "action_type",
    "resource_type",
    "resource_id",
    "severity",
)


def _get_client():
    from opensearch_client import get_client

    return get_client()


def build_filters(query: dict[str, Any]) -> tuple[list[dict], list[dict]]:
    """The (must, must_not) clauses for an export query dict.

    Same scope rule as the API: a query with neither a tenant term nor platform
    scope is refused rather than silently matching every tenant.
    """
    must: list[dict] = []
    must_not: list[dict] = []
    if query.get("tenant_id"):
        must.append({"term": {"tenant_id": query["tenant_id"]}})
    elif not query.get("platform_scope"):
        raise FgacDenialError("activity export requires a tenant scope or platform authority")
    for field in _TERM_FIELDS:
        value = query.get(field)
        if value:
            must.append({"term": {field: value}})
    if query.get("q"):
        must.append({"match": {"summary": {"query": query["q"], "operator": "and"}}})
    if query.get("created_after") or query.get("created_before"):
        range_filter: dict = {}
        if query.get("created_after"):
            range_filter["gte"] = query["created_after"]
        if query.get("created_before"):
            range_filter["lte"] = query["created_before"]
        must.append({"range": {"timestamp": range_filter}})
    if not query.get("include_auth_decisions"):
        must_not.append({"term": {"detail_type": AUTH_DECISION_DETAIL_TYPE}})
    return must, must_not


def fetch_page(
    query: dict[str, Any], search_after: list | None, page_size: int
) -> tuple[list[dict[str, Any]], list | None]:
    """One tiebroken page of matching documents, newest first.

    Returns ``(docs, next_search_after)``; ``None`` when this page is the last.
    """
    must, must_not = build_filters(query)
    body: dict = {
        "query": {"bool": {"must": must, "must_not": must_not}},
        "size": page_size,
        "sort": [
            {"timestamp": {"order": "desc", "unmapped_type": "date"}},
            {"event_id": {"order": "desc", "unmapped_type": "keyword"}},
        ],
    }
    if search_after is not None:
        body["search_after"] = search_after
    try:
        resp = _get_client().search(index=ACTIVITY_EVENTS_READ_ALIAS, body=body)
    except AuthorizationException as e:
        raise FgacDenialError(str(e)) from e
    except OpenSearchException as e:
        raise OpenSearchError(str(e)) from e
    hits = resp.get("hits", {}).get("hits", [])
    docs = [h["_source"] for h in hits]
    next_after = hits[-1]["sort"] if len(hits) == page_size else None
    return docs, next_after
