"""The items-index reader and the counts provider against a small in-memory search engine.

``FakeSearch`` evaluates just the query shapes these two modules send (``bool`` with ``filter``,
``should`` and ``must_not`` of ``term`` clauses, ``filters`` aggregations, ``sort`` with
``search_after``), so the tests check what the queries mean and not what they look like.
"""

from __future__ import annotations

from typing import Any

import pytest
from infra.counts import MAX_BATCH, Counts, CountsProvider
from infra.items_search import OpenSearchItemSearcher

ITEMS = "collection-items-test"
COLLECTIONS = "collections-v2-test"
T = "tenant-1"


def _values(doc: dict[str, Any], field: str) -> list[Any]:
    value = doc.get(field)
    return value if isinstance(value, list) else [] if value is None else [value]


def _matches(doc: dict[str, Any], query: dict[str, Any]) -> bool:
    if "term" in query:
        ((field, wanted),) = query["term"].items()
        return wanted in _values(doc, field)
    clause = query["bool"]
    return (
        all(_matches(doc, q) for q in clause.get("filter", []))
        and all(not _matches(doc, q) for q in clause.get("must_not", []))
        and (not clause.get("should") or any(_matches(doc, q) for q in clause["should"]))
    )


class FakeSearch:
    def __init__(self) -> None:
        self.docs: dict[str, list[dict[str, Any]]] = {ITEMS: [], COLLECTIONS: []}
        self.requests: list[dict[str, Any]] = []

    def search(self, *, index: str, body: dict[str, Any], routing: str | None = None):
        self.requests.append({"index": index, "routing": routing, "body": body})
        hits = [d for d in self.docs[index] if _matches(d, body["query"])]
        response: dict[str, Any] = {}
        if "sort" in body:
            sorts = [next(iter(s.items())) for s in body["sort"]]
            for field, direction in reversed(sorts):
                hits.sort(key=lambda d, f=field: d[f], reverse=direction == "desc")
            if "search_after" in body:
                after = body["search_after"]
                hits = [d for d in hits if [d[f] for f, _ in sorts] > after]
            response["hits"] = {
                "hits": [
                    {"_source": d, "sort": [d[f] for f, _ in sorts]} for d in hits[: body["size"]]
                ]
            }
        else:
            response["hits"] = {"hits": []}
        aggs = {}
        for name, agg in body.get("aggs", {}).items():
            buckets = {
                key: {"doc_count": sum(1 for d in hits if _matches(d, query))}
                for key, query in agg["filters"]["filters"].items()
            }
            aggs[name] = {"buckets": buckets}
        if aggs:
            response["aggregations"] = aggs
        return response


def item(tenant, collection, ref, order, *, excluded=False, path=()):
    return {
        "tenantId": tenant,
        "collectionId": collection,
        "refKey": ref,
        "orderKey": order,
        "excluded": excluded,
        "path": list(path),
        "kind": "asset",
        "refId": ref.split("#")[1],
        "itemVersion": 1,
    }


def collection(tenant, collection_id, *, parent=None, path=(), status="active"):
    doc = {"tenantId": tenant, "collectionId": collection_id, "path": list(path), "status": status}
    if parent:
        doc["parentId"] = parent
    return doc


@pytest.fixture
def search():
    return FakeSearch()


class TestSearcher:
    def test_last_order_key_counts_excluded_rows_and_only_this_collection(self, search):
        search.docs[ITEMS] = [
            item(T, "c1", "ASSET#a", "a1"),
            item(T, "c1", "ASSET#b", "a3", excluded=True),
            item(T, "c2", "ASSET#c", "a9"),
            item("other", "c1", "ASSET#d", "a8"),
        ]
        searcher = OpenSearchItemSearcher(search, ITEMS)
        assert searcher.last_order_key(T, "c1") == "a3"
        assert searcher.last_order_key(T, "empty") is None
        assert search.requests[0]["routing"] == T

    def test_pages_in_order_by_search_after(self, search):
        search.docs[ITEMS] = [
            item(T, "c1", f"ASSET#{n}", key) for n, key in zip("abcde", "52413", strict=True)
        ]
        searcher = OpenSearchItemSearcher(search, ITEMS)
        seen, after = [], None
        while True:
            page = searcher.page(T, "c1", excluded=False, limit=2, search_after=after)
            seen += [d["refKey"] for d in page.documents]
            after = page.next_after
            if after is None:
                break
        assert seen == ["ASSET#d", "ASSET#b", "ASSET#e", "ASSET#c", "ASSET#a"]

    def test_equal_keys_break_ties_by_ref_key_without_skipping(self, search):
        search.docs[ITEMS] = [item(T, "c1", f"ASSET#{n}", "a1") for n in "dcba"]
        searcher = OpenSearchItemSearcher(search, ITEMS)
        first = searcher.page(T, "c1", excluded=False, limit=2, search_after=None)
        second = searcher.page(T, "c1", excluded=False, limit=2, search_after=first.next_after)
        assert [d["refKey"] for d in first.documents + second.documents] == [
            "ASSET#a",
            "ASSET#b",
            "ASSET#c",
            "ASSET#d",
        ]
        assert second.next_after is None

    def test_excluded_and_tenant_filters(self, search):
        search.docs[ITEMS] = [
            item(T, "c1", "ASSET#a", "a1"),
            item(T, "c1", "ASSET#b", "a2", excluded=True),
            item("other", "c1", "ASSET#c", "a3"),
        ]
        searcher = OpenSearchItemSearcher(search, ITEMS)
        shown = searcher.page(T, "c1", excluded=False, limit=10, search_after=None)
        hidden = searcher.page(T, "c1", excluded=True, limit=10, search_after=None)
        assert [d["refKey"] for d in shown.documents] == ["ASSET#a"]
        assert [d["refKey"] for d in hidden.documents] == ["ASSET#b"]


class TestCounts:
    @pytest.fixture
    def provider(self, search):
        # root
        #  |- a (2 items, 1 excluded)
        #  |   `- a1 (3 items)
        #  `- b (1 item)  (b2 is deleted)
        search.docs[COLLECTIONS] = [
            collection(T, "root"),
            collection(T, "a", parent="root", path=["root"]),
            collection(T, "a1", parent="a", path=["root", "a"]),
            collection(T, "b", parent="root", path=["root"]),
            collection(T, "b2", parent="b", path=["root", "b"], status="deleted"),
            collection("other", "a", parent="root", path=["root"]),
        ]
        search.docs[ITEMS] = [
            item(T, "root", "ASSET#r1", "a1"),
            item(T, "a", "ASSET#x1", "a1", path=["root"]),
            item(T, "a", "ASSET#x2", "a2", path=["root"], excluded=True),
            *[item(T, "a1", f"ASSET#y{n}", f"a{n}", path=["root", "a"]) for n in range(3)],
            item(T, "b", "ASSET#z1", "a1", path=["root"]),
            item("other", "a", "ASSET#o1", "a1", path=["root"]),
        ]
        return CountsProvider(search, COLLECTIONS, ITEMS, clock=lambda: "2026-01-01T00:00:00Z")

    def test_the_four_counts(self, provider):
        counts = provider.counts(T, ["root", "a", "a1", "b", "missing"])
        view = {k: v.view() for k, v in counts.items()}
        assert view["root"] == {
            "itemCount": 1,
            "subCollectionCount": 2,
            "subtreeItemCount": 1 + 1 + 3 + 1,
            "subtreeCollectionCount": 3,
            "asOf": "2026-01-01T00:00:00Z",
        }
        assert (view["a"]["itemCount"], view["a"]["subtreeItemCount"]) == (1, 4)
        assert (view["a"]["subCollectionCount"], view["a"]["subtreeCollectionCount"]) == (1, 1)
        assert view["a1"]["itemCount"] == view["a1"]["subtreeItemCount"] == 3
        assert view["a1"]["subCollectionCount"] == view["a1"]["subtreeCollectionCount"] == 0
        # A deleted child is not counted.
        assert (view["b"]["subCollectionCount"], view["b"]["subtreeCollectionCount"]) == (0, 0)
        assert view["missing"]["itemCount"] == 0

    def test_one_pair_of_searches_for_the_whole_page(self, provider, search):
        provider.counts(T, ["root", "a", "a1"])
        assert [r["index"] for r in search.requests] == [ITEMS, COLLECTIONS]
        assert all(r["routing"] == T and r["body"]["size"] == 0 for r in search.requests)

    def test_large_pages_are_split_and_duplicates_dropped(self, provider, search):
        ids = [f"c{n}" for n in range(MAX_BATCH + 5)]
        assert len(provider.counts(T, [*ids, *ids])) == MAX_BATCH + 5
        assert len(search.requests) == 4

    def test_counts_for_one_and_the_empty_call(self, provider, search):
        assert provider.counts_for(T, "a").item_count == 1
        search.requests.clear()
        assert provider.counts(T, []) == {}
        assert search.requests == []

    def test_counts_have_no_stored_state(self, provider):
        # Counting twice after a change gives the new answer: nothing is cached or stored.
        before = provider.counts_for(T, "b").item_count
        provider._client.docs[ITEMS].append(item(T, "b", "ASSET#z2", "a2", path=["root"]))
        assert provider.counts_for(T, "b").item_count == before + 1

    def test_model_shape(self):
        assert set(Counts().view()) == {
            "itemCount",
            "subCollectionCount",
            "subtreeItemCount",
            "subtreeCollectionCount",
            "asOf",
        }
