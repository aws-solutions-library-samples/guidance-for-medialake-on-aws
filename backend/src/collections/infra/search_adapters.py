"""OpenSearch and DynamoDB adapters for the service's ports.

Every query is bounded by ``tenantId`` and routed to the tenant's shard. What the index returns
is a list of candidate ids; the service re-reads each row from the table and decides access.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from domain.ports import Hit, ListQuery

#: Deleted roots excluded from a list. Roots are purged after 30 days, so the set is small; the
#: access check on each row still drops anything this bound lets through.
MAX_DELETED_ROOTS = 1000

_SORT_FIELDS = {"name": "name.keyword", "createdAt": "createdAt", "updatedAt": "updatedAt"}


def sort_clause(sort: str) -> list[dict[str, Any]]:
    """The OpenSearch sort of a list ``sort`` value, with the id as a stable tie-break."""
    descending = sort.startswith("-")
    field = _SORT_FIELDS[sort.lstrip("-")]
    order = "desc" if descending else "asc"
    return [
        {field: {"order": order, "missing": "_last"}},
        {"collectionId": {"order": "asc"}},
    ]


class OpenSearchCollectionSearcher:
    """Candidate ids from the collections index."""

    def __init__(self, client: Any, index: str) -> None:
        self._client = client
        self._index = index

    def _deleted_roots(self, tenant_id: str) -> list[str]:
        response = self._client.search(
            index=self._index,
            routing=tenant_id,
            body={
                "size": MAX_DELETED_ROOTS,
                "_source": False,
                "docvalue_fields": ["collectionId"],
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"tenantId": tenant_id}},
                            {"term": {"status": "deleted"}},
                        ]
                    }
                },
            },
        )
        roots: list[str] = []
        for hit in response.get("hits", {}).get("hits", []):
            values = (hit.get("fields") or {}).get("collectionId") or []
            if values:
                roots.append(str(values[0]))
        return roots

    def build_query(self, tenant_id: str, query: ListQuery, deleted_roots: Sequence[str]) -> dict:
        # With deleted ones asked for, a deleted row and the rows under it are candidates
        # too (``deleted_roots`` is then empty). A purged row never is.
        status = (
            {"terms": {"status": ["active", "deleted"]}}
            if query.include_deleted
            else {"term": {"status": "active"}}
        )
        filters: list[dict[str, Any]] = [{"term": {"tenantId": tenant_id}}, status]
        must_not: list[dict[str, Any]] = []
        if query.parent_id:
            filters.append({"term": {"parentId": query.parent_id}})
        if query.root_only:
            must_not.append({"exists": {"field": "parentId"}})
        if query.owner_id:
            filters.append({"term": {"owner.id": query.owner_id}})
        if query.type_id:
            filters.append({"term": {"typeId": query.type_id}})
        if query.ids is not None:
            filters.append({"terms": {"collectionId": list(query.ids)}})
        if deleted_roots:
            must_not.append({"terms": {"path": list(deleted_roots)}})
        must: list[dict[str, Any]] = []
        if query.search:
            must.append(
                {
                    "multi_match": {
                        "query": query.search,
                        "fields": ["name^2", "description"],
                        "operator": "and",
                    }
                }
            )
        return {"bool": {"filter": filters, "must_not": must_not, "must": must}}

    def search(
        self,
        tenant_id: str,
        query: ListQuery,
        *,
        size: int,
        after: Sequence[Any] | None = None,
    ) -> list[Hit]:
        body: dict[str, Any] = {
            "size": size,
            "_source": False,
            "docvalue_fields": ["collectionId"],
            "query": self.build_query(
                tenant_id,
                query,
                [] if query.include_deleted else self._deleted_roots(tenant_id),
            ),
            "sort": sort_clause(query.sort),
        }
        if after:
            body["search_after"] = list(after)
        response = self._client.search(index=self._index, routing=tenant_id, body=body)
        hits: list[Hit] = []
        for raw in response.get("hits", {}).get("hits", []):
            values = (raw.get("fields") or {}).get("collectionId") or []
            if values and raw.get("sort"):
                hits.append(Hit(str(values[0]), tuple(raw["sort"])))
        return hits


class OpenSearchSubtreeDepth:
    """Longest ``path`` in a moved subtree, from the collections index."""

    def __init__(self, client: Any, index: str) -> None:
        self._client = client
        self._index = index

    def max_path_length(self, tenant_id: str, collection_id: str) -> int | None:
        response = self._client.search(
            index=self._index,
            routing=tenant_id,
            body={
                "size": 0,
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"tenantId": tenant_id}},
                            {
                                "bool": {
                                    "should": [
                                        {"term": {"collectionId": collection_id}},
                                        {"term": {"path": collection_id}},
                                    ],
                                    "minimum_should_match": 1,
                                }
                            },
                        ]
                    }
                },
                "aggs": {
                    "deepest": {
                        "max": {"script": {"lang": "painless", "source": "doc['path'].size()"}}
                    }
                },
            },
        )
        value = (response.get("aggregations") or {}).get("deepest", {}).get("value")
        return int(value) if value is not None else None


class OpenSearchCollectionCounter:
    """How many collections a tenant holds, from the collections index (``_count``)."""

    def __init__(self, client: Any, index: str) -> None:
        self._client = client
        self._index = index

    def count(self, tenant_id: str) -> int | None:
        try:
            response = self._client.count(
                index=self._index,
                routing=tenant_id,
                body={"query": {"term": {"tenantId": tenant_id}}},
            )
            return int(response["count"])
        except Exception:  # noqa: BLE001 - an unreadable count never blocks a create
            return None


class TableFavoriteLookup:
    """The caller's favorite collection ids, read from the favorite rows (a query, no scan)."""

    #: A user may favorite without limit; a filter by favorite uses at most this many.
    MAX_IDS = 1000

    def __init__(self, repository_factory: Any) -> None:
        self._factory = repository_factory

    def collection_ids(self, tenant_id: str, user_id: str) -> list[str]:
        repo = self._factory(tenant_id)
        ids: list[str] = []
        token = None
        while len(ids) < self.MAX_IDS:
            page = repo.list(user_id, limit=100, token=token)
            ids.extend(f.collection_id for f in page.items)
            token = page.next_token
            if token is None:
                break
        return ids[: self.MAX_IDS]


class OpenSearchTypeUsage:
    """How many collections use a type: one count on the collections index, never a scan.

    Every document of the type counts, active or deleted. A deleted collection leaves the index
    only when it is purged, so a type stays in use until then. The index lags the table by about a
    second; a collection created inside that window is not seen, the same read-your-writes limit
    the listings document.
    """

    def __init__(self, client: Any, index: str) -> None:
        self._client = client
        self._index = index

    def count(self, tenant_id: str, type_id: str) -> int:
        response = self._client.search(
            index=self._index,
            routing=tenant_id,
            body={
                "size": 0,
                "track_total_hits": True,
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"tenantId": tenant_id}},
                            {"term": {"typeId": type_id}},
                        ]
                    }
                },
            },
        )
        total = (response.get("hits") or {}).get("total")
        value = total.get("value") if isinstance(total, dict) else total
        if not isinstance(value, int):
            raise RuntimeError("The collections index did not return a count")
        return value
