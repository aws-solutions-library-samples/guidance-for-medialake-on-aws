"""Collection listing against OpenSearch — query construction and paging.

Kept free of AWS imports: the caller supplies the search client, exactly as
``rule_matching`` does. That is what lets the authorization filter — the part where a
mistake is a data leak or invisible data — be tested without an account.

Three things this module is responsible for, and one it is not:

* **Reproducing ``validation.can_read`` as a query.** The predicate is duplicated here by
  necessity: it cannot be evaluated per-document without fetching the documents, which is
  the scan this replaces. :func:`visibility_clauses` and ``can_read`` are therefore
  asserted against the same fixtures from both directions, because the only thing keeping
  two implementations of one rule honest is a test that fails when they diverge.
* **Sorting and paging** with ``search_after`` over a unique tiebreak, so a cursor either
  exists or the result set is exhausted. The DynamoDB path could not express that
  distinction: its overflow cursor was ``None`` on the first page, which also means "no
  more pages", and everything past page one was unreachable.
* **Rejecting an unsupported sort field** rather than defaulting. Falling through to a
  default is how a caller's requested order was silently ignored while the request
  succeeded.

It does **not** decide what the caller may DO with a collection. Capability projection
stays on the DynamoDB record (``present_many``): the index decides which collections come
back, the record decides the permissions reported for each.

@module collections/domain/collection_search
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from typing import Any

#: Unique sort tiebreak. Every sort appends this so ``search_after`` is total —
#: two collections updated in the same millisecond would otherwise page
#: nondeterministically, dropping or repeating rows across the boundary.
TIEBREAK_FIELD = "collection_id"

#: API sort field → index field. Closed on purpose: an unknown field is an error, not a
#: silent default.
SORT_FIELDS: dict[str, str] = {
    "name": "name.keyword",
    "created_at": "created_at",
    "createdAt": "created_at",
    "updated_at": "updated_at",
    "updatedAt": "updated_at",
    "asset_count": "asset_count",
    "assetCount": "asset_count",
}

#: Hard cap on hits per request, matching the route's own ``le=100``.
MAX_PAGE_SIZE = 100


class UnsupportedSortField(ValueError):
    """Raised for a sort field the index cannot order by."""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _active_share_clause(extra: dict[str, Any], now: str) -> dict[str, Any]:
    """A nested ``sharedWith`` match that is not expired.

    ``expiresAt`` absent means the grant never expires, so a bare ``range`` would drop
    every permanent share. The two cases are spelled out rather than relying on
    ``missing`` semantics of a range query.
    """
    return {
        "nested": {
            "path": "sharedWith",
            "query": {
                "bool": {
                    "filter": [
                        *[{"term": {f"sharedWith.{k}": v}} for k, v in extra.items()],
                        {
                            "bool": {
                                "should": [
                                    {
                                        "bool": {
                                            "must_not": [
                                                {"exists": {"field": "sharedWith.expiresAt"}}
                                            ]
                                        }
                                    },
                                    {"range": {"sharedWith.expiresAt": {"gt": now}}},
                                ],
                                "minimum_should_match": 1,
                            }
                        },
                    ]
                }
            },
        }
    }


def principal_tokens(user_id: str, team_ids: frozenset[str] | set[str]) -> list[str]:
    """The caller's identity as the index spells it in ``readable_by``.

    Prefixed so a team id can never be matched by an equal user id.
    """
    return [f"user:{user_id}", *sorted(f"team:{t}" for t in team_ids)]


def visibility_clauses(
    *,
    user_id: str,
    is_tenant_admin: bool,
    team_ids: frozenset[str] | set[str],
    now: str | None = None,
) -> list[dict[str, Any]] | None:
    """The ``should`` clauses admitting exactly what ``can_read`` admits.

    Two clauses, and the split is the whole point of denormalising auth into the document:

    * ``readable_by`` — one ``terms`` filter covering the owner, the owning team, and
      every share that cannot expire. This is the case for effectively every collection,
      and it costs a single keyword lookup instead of a nested query per share kind.
    * a nested ``sharedWith`` clause with an expiry range, reached only for documents that
      actually carry a time-bounded grant (``has_expiring_shares``). A flat list cannot
      express "until": denormalising an expiring principal would require re-indexing at
      the instant it lapses, and a stale entry would be a leak.

    Returns ``None`` for a tenant admin — "no restriction beyond the tenant filter" —
    never an empty list, which as a ``should`` with ``minimum_should_match: 1`` would
    match nothing and hide the caller's own collections.
    """
    if is_tenant_admin:
        return None

    stamp = now or _now_iso()
    tokens = principal_tokens(user_id, set(team_ids))

    expiring = _active_share_clause({}, stamp)
    expiring["nested"]["query"]["bool"]["filter"].insert(
        0, {"terms": {"sharedWith.principalId": [user_id, *sorted(team_ids)]}}
    )

    return [
        {"terms": {"readable_by": tokens}},
        # Gated on the flag so the nested query is skipped for the common document.
        {
            "bool": {
                "filter": [
                    {"term": {"has_expiring_shares": True}},
                    expiring,
                ]
            }
        },
    ]


def filter_clauses(
    *,
    user_id: str,
    team_ids: frozenset[str] | set[str],
    is_shared: bool | None = None,
    search: str | None = None,
    owner_id: str | None = None,
    team_id: str | None = None,
    collection_type_id: str | None = None,
    parent_collection_id: str | None = None,
    root_only: bool = False,
    creation_source: str | None = None,
    pipeline_id: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Translate the list filters into ``(filter, must, must_not)`` clause lists."""
    filters: list[dict[str, Any]] = []
    must: list[dict[str, Any]] = []
    must_not: list[dict[str, Any]] = []

    if is_shared is not None:
        # "Shared with me" means access comes from a share rather than ownership — the
        # distinction the two dashboard widgets are built on.
        owned = [{"term": {"owner_id": user_id}}]
        teams = sorted(team_ids)
        if teams:
            owned.append({"terms": {"owner_team_id": teams}})
        owned_clause = {"bool": {"should": owned, "minimum_should_match": 1}}
        (must_not if is_shared else filters).append(owned_clause)

    if search and search.strip():
        must.append(
            {
                "multi_match": {
                    "query": search.strip(),
                    "fields": ["name^3", "name.keyword^5", "description"],
                    "type": "best_fields",
                }
            }
        )

    if owner_id:
        filters.append({"term": {"owner_id": owner_id}})
    if team_id:
        filters.append({"term": {"owner_team_id": team_id}})
    if collection_type_id:
        filters.append({"term": {"collection_type_id": collection_type_id}})
    if creation_source:
        filters.append({"term": {"creation_context.source": creation_source}})
    if pipeline_id:
        filters.append({"term": {"creation_context.pipeline_id": pipeline_id}})

    if root_only:
        must_not.append({"exists": {"field": "parent_collection_id"}})
    elif parent_collection_id:
        filters.append({"term": {"parent_collection_id": parent_collection_id}})

    return filters, must, must_not


def build_body(
    *,
    tenant_id: str,
    user_id: str,
    is_tenant_admin: bool,
    team_ids: frozenset[str] | set[str],
    limit: int,
    sort_by: str = "updated_at",
    sort_order: str = "desc",
    now: str | None = None,
    **filters: Any,
) -> dict[str, Any]:
    """The full search body: tenant scope, visibility, filters, sort, tiebreak."""
    field = SORT_FIELDS.get(sort_by)
    if field is None:
        raise UnsupportedSortField(
            f"cannot sort collections by {sort_by!r}; the index orders by "
            f"{sorted(set(SORT_FIELDS))}"
        )
    order = "asc" if str(sort_order).lower() == "asc" else "desc"

    filter_list, must, must_not = filter_clauses(user_id=user_id, team_ids=team_ids, **filters)
    # Tenant scope is ANDed in HERE, never delegated to a caller — the same reason the
    # DynamoDB scan helper owns its tenant predicate.
    filter_list = [
        {"term": {"tenant_id": tenant_id}},
        {"term": {"status": "active"}},
        *filter_list,
    ]

    bool_query: dict[str, Any] = {"filter": filter_list}
    if must:
        bool_query["must"] = must
    if must_not:
        bool_query["must_not"] = must_not

    visibility = visibility_clauses(
        user_id=user_id, is_tenant_admin=is_tenant_admin, team_ids=team_ids, now=now
    )
    if visibility is not None:
        bool_query["should"] = visibility
        bool_query["minimum_should_match"] = 1

    return {
        "size": max(1, min(int(limit), MAX_PAGE_SIZE)),
        "query": {"bool": bool_query},
        "sort": [
            {field: {"order": order, "unmapped_type": "keyword"}},
            {TIEBREAK_FIELD: {"order": "asc", "unmapped_type": "keyword"}},
        ],
        "track_total_hits": False,
    }


def encode_cursor(sort_values: list[Any]) -> str:
    """Opaque cursor for a hit's ``sort`` values."""
    return base64.urlsafe_b64encode(json.dumps(sort_values).encode()).decode()


def decode_cursor(cursor: str | None) -> list[Any] | None:
    """Decode a cursor, treating anything unreadable as "start from the beginning".

    A malformed cursor must not 500: it is client-supplied and the worst case is a caller
    starting over, which is what an absent cursor already means.
    """
    if not cursor:
        return None
    try:
        values = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (ValueError, TypeError):
        return None
    return values if isinstance(values, list) else None


def search_collections(
    client: Any,
    index: str,
    body: dict[str, Any],
    *,
    cursor: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Execute one page. Returns the source documents and the next cursor.

    The next cursor is present only when a full page came back. A short page means the
    result set is exhausted, and issuing a cursor for it would hand the caller a request
    that returns nothing — which is how a "load more" control that never finishes gets
    built.
    """
    page_body = dict(body)
    after = decode_cursor(cursor)
    if after:
        page_body["search_after"] = after

    response = client.search(index=index, body=page_body)
    hits = ((response or {}).get("hits") or {}).get("hits") or []

    documents = [hit.get("_source") or {} for hit in hits]
    next_cursor = None
    if len(hits) >= page_body.get("size", 0) and hits[-1].get("sort"):
        next_cursor = encode_cursor(hits[-1]["sort"])
    return documents, next_cursor
