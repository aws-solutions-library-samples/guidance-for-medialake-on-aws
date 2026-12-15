"""Counts reach the responses: the container wires the index provider and a dead index degrades."""

from __future__ import annotations

import pytest

from .service_support import OWNER, build_service
from .support import TABLE_NAME


class FakeClient:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[str] = []

    def search(self, *, index, routing, body):  # noqa: ARG002
        self.calls.append(index)
        if self.fail:
            raise ConnectionError("index unreachable")
        aggs = {
            name: {"buckets": {"c001": {"doc_count": 3}}} for name in ("own", "subtree", "children")
        }
        return {"aggregations": aggs}


def _service(repo, searcher, depth, scheduler, client):
    from infra.counts import CountsProvider

    return build_service(
        repo, searcher, depth, scheduler, counts=CountsProvider(client, "coll", "items")
    )


def test_counts_come_from_the_index(repo, searcher, depth, scheduler):
    service = _service(repo, searcher, depth, scheduler, FakeClient())
    made = service.create(OWNER, name="A")
    counts = service.counts_for([made])[made.collection.collection_id]
    assert counts.as_of
    assert counts.item_count == 3 and counts.subtree_collection_count == 3


def test_unreachable_index_gives_no_counts_and_no_error(repo, searcher, depth, scheduler):
    service = _service(repo, searcher, depth, scheduler, FakeClient(fail=True))
    made = service.create(OWNER, name="A")
    assert service.counts_for([made]) == {}


def test_favorites_list_carries_counts(repo, searcher, depth, scheduler):
    from domain.favorites_service import FavoritesService

    service = _service(repo, searcher, depth, scheduler, FakeClient())
    favorites = FavoritesService(service, object(), tenant_id=service._tenant_id)  # type: ignore[arg-type]
    made = service.create(OWNER, name="A")
    assert made.collection.collection_id in favorites.counts_for([made])


def test_container_wires_the_counts_provider(monkeypatch, dynamodb):
    import boto3
    import container
    from infra.counts import CountsProvider

    monkeypatch.setenv("COLLECTIONS_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("OPENSEARCH_COLLECTION_INDEX", "coll")
    monkeypatch.setenv("OPENSEARCH_COLLECTION_ITEMS_INDEX", "items")
    monkeypatch.setitem(container._cache, "opensearch", FakeClient())
    monkeypatch.setitem(
        container._cache, "dynamodb", boto3.resource("dynamodb", region_name="us-east-1")
    )
    monkeypatch.setattr(
        container,
        "tenant_settings_factory",
        lambda: type("S", (), {"tenant_wide_grants_allowed": lambda self, t: True})(),
    )
    service = container.build_service("t-1")
    assert isinstance(service._counts, CountsProvider)


@pytest.mark.parametrize("fail", [False, True])
def test_provider_error_never_raises_from_the_service(repo, searcher, depth, scheduler, fail):
    service = _service(repo, searcher, depth, scheduler, FakeClient(fail=fail))
    assert service.counts_for([]) == {}


def test_item_count_reads_only_the_items_index():
    """The saved-match consumer's role cannot search the collections index (least privilege)."""
    from infra.counts import CountsProvider

    class ItemsOnly:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str, dict]] = []

        def search(self, *, index, routing, body):
            if index != "items":
                raise PermissionError(f"no permissions for [indices:data/read/search] on {index}")
            self.calls.append((index, routing, body))
            return {"hits": {"total": {"value": 7, "relation": "eq"}}}

    client = ItemsOnly()
    assert CountsProvider(client, "coll", "items").item_count("t1", "c1") == 7
    ((_, routing, body),) = client.calls
    assert routing == "t1"
    filters = body["query"]["bool"]["filter"]
    assert {"term": {"tenantId": "t1"}} in filters
    assert {"term": {"collectionId": "c1"}} in filters
    assert {"term": {"excluded": False}} in filters
