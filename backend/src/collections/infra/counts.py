"""Collection counts from index aggregates. No counter is stored on any row.

Design (Data model, Counts): for a collection ``X``

* ``itemCount``: items with ``collectionId = X`` that are not excluded;
* ``subCollectionCount``: collections with ``parentId = X`` that are not deleted;
* ``subtreeItemCount``: the items of ``X`` and of every collection below it (``path`` holds
  ``X``), not excluded;
* ``subtreeCollectionCount``: collections with ``path`` holding ``X``, not deleted.

The indexes lag the table by about a second, so every answer carries ``as_of``, the time the
aggregate ran. One request counts many collections: a page of children is two searches, not
eight times its length.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from domain.models import get_current_timestamp
from pydantic import BaseModel, ConfigDict, Field

#: Collections counted by one request (one named filter each).
MAX_BATCH = 100


class Counts(BaseModel):
    """The counts of one collection, as the API shows them."""

    model_config = ConfigDict(populate_by_name=True)

    item_count: int = Field(0, serialization_alias="itemCount")
    sub_collection_count: int = Field(0, serialization_alias="subCollectionCount")
    subtree_item_count: int = Field(0, serialization_alias="subtreeItemCount")
    subtree_collection_count: int = Field(0, serialization_alias="subtreeCollectionCount")
    as_of: str = Field("", serialization_alias="asOf")

    def view(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True, mode="json")


def _named_filters(ids: Sequence[str], build: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
    return {"filters": {"filters": {cid: build(cid) for cid in ids}}}


class CountsProvider:
    """Counts by aggregate. T3.4 injects this where a collection response carries ``counts``."""

    def __init__(
        self,
        client: Any,
        collections_index: str,
        items_index: str,
        *,
        clock: Callable[[], str] = get_current_timestamp,
    ) -> None:
        self._client = client
        self._collections_index = collections_index
        self._items_index = items_index
        self._clock = clock

    def counts(self, tenant_id: str, collection_ids: Sequence[str]) -> dict[str, Counts]:
        """Counts for each id, zero for a collection the index does not know yet."""
        unique = list(dict.fromkeys(collection_ids))
        result: dict[str, Counts] = {}
        for start in range(0, len(unique), MAX_BATCH):
            result.update(self._counts(tenant_id, unique[start : start + MAX_BATCH]))
        return result

    def counts_for(self, tenant_id: str, collection_id: str) -> Counts:
        return self.counts(tenant_id, [collection_id])[collection_id]

    def item_count(self, tenant_id: str, collection_id: str) -> int:
        """Items directly in one collection, read from the items index only.

        The size watch runs in the saved-match consumer, whose role reads the items index and
        not the collections index (least privilege), so it must not go through ``counts_for``,
        which also searches the collections index and is refused there.
        """
        resp = self._client.search(
            index=self._items_index,
            routing=tenant_id,
            body={
                "size": 0,
                "track_total_hits": True,
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"tenantId": tenant_id}},
                            {"term": {"excluded": False}},
                            {"term": {"collectionId": collection_id}},
                        ]
                    }
                },
            },
        )
        return int(resp["hits"]["total"]["value"])

    def _counts(self, tenant_id: str, ids: list[str]) -> dict[str, Counts]:
        as_of = self._clock()
        tenant = {"term": {"tenantId": tenant_id}}
        items = self._client.search(
            index=self._items_index,
            routing=tenant_id,
            body={
                "size": 0,
                "track_total_hits": False,
                "query": {"bool": {"filter": [tenant, {"term": {"excluded": False}}]}},
                "aggs": {
                    "own": _named_filters(ids, lambda c: {"term": {"collectionId": c}}),
                    "subtree": _named_filters(
                        ids,
                        lambda c: {
                            "bool": {
                                "should": [
                                    {"term": {"collectionId": c}},
                                    {"term": {"path": c}},
                                ],
                                "minimum_should_match": 1,
                            }
                        },
                    ),
                },
            },
        )
        collections = self._client.search(
            index=self._collections_index,
            routing=tenant_id,
            body={
                "size": 0,
                "track_total_hits": False,
                "query": {
                    "bool": {
                        "filter": [tenant],
                        "must_not": [{"term": {"status": "deleted"}}],
                    }
                },
                "aggs": {
                    "children": _named_filters(ids, lambda c: {"term": {"parentId": c}}),
                    "subtree": _named_filters(ids, lambda c: {"term": {"path": c}}),
                },
            },
        )
        item_aggs = items.get("aggregations", {})
        collection_aggs = collections.get("aggregations", {})

        def bucket(aggs: dict[str, Any], name: str, collection_id: str) -> int:
            return int(
                aggs.get(name, {}).get("buckets", {}).get(collection_id, {}).get("doc_count", 0)
            )

        return {
            cid: Counts(
                item_count=bucket(item_aggs, "own", cid),
                sub_collection_count=bucket(collection_aggs, "children", cid),
                subtree_item_count=bucket(item_aggs, "subtree", cid),
                subtree_collection_count=bucket(collection_aggs, "subtree", cid),
                as_of=as_of,
            )
            for cid in ids
        }
