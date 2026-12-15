"""The items index as a reader: display order, paging and the last order key.

Every query is routed to the tenant's shard and filtered by ``tenantId`` and ``collectionId``,
so one tenant can never read another's documents. Order is ``orderKey`` then ``refKey`` (the
second only breaks ties), paged with ``search_after``. The index lags the table by about a
second; a write response carries the changed rows so the caller need not wait for it.
"""

from __future__ import annotations

from typing import Any

from domain.items_service import IndexPage

_SORT = [{"orderKey": "asc"}, {"refKey": "asc"}]


class OpenSearchItemSearcher:
    """Implements :class:`domain.items_service.ItemSearcher` over an OpenSearch client."""

    def __init__(self, client: Any, items_index: str) -> None:
        self._client = client
        self._index = items_index

    @staticmethod
    def _scope(tenant_id: str, collection_id: str) -> list[dict[str, Any]]:
        return [{"term": {"tenantId": tenant_id}}, {"term": {"collectionId": collection_id}}]

    def last_order_key(self, tenant_id: str, collection_id: str) -> str | None:
        response = self._client.search(
            index=self._index,
            routing=tenant_id,
            body={
                "size": 1,
                "_source": ["orderKey"],
                "query": {"bool": {"filter": self._scope(tenant_id, collection_id)}},
                "sort": [{"orderKey": "desc"}],
            },
        )
        hits = response.get("hits", {}).get("hits", [])
        return hits[0]["_source"].get("orderKey") if hits else None

    def page(
        self,
        tenant_id: str,
        collection_id: str,
        *,
        excluded: bool,
        limit: int,
        search_after: list[Any] | None,
    ) -> IndexPage:
        body: dict[str, Any] = {
            "size": limit + 1,
            "query": {
                "bool": {
                    "filter": [
                        *self._scope(tenant_id, collection_id),
                        {"term": {"excluded": excluded}},
                    ]
                }
            },
            "sort": _SORT,
            "track_total_hits": False,
        }
        if search_after:
            body["search_after"] = search_after
        response = self._client.search(index=self._index, routing=tenant_id, body=body)
        hits = response.get("hits", {}).get("hits", [])
        shown = hits[:limit]
        more = len(hits) > limit
        return IndexPage(
            [hit["_source"] for hit in shown],
            list(shown[-1]["sort"]) if more and shown else None,
        )
