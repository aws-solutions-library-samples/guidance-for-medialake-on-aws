"""The per-tenant soft quota on collections, and the watch on very large collections.

Quota: ``collections.max_per_tenant`` (default 100000) refuses a create with 409
``QUOTA_EXCEEDED`` and a metric. It is soft: the count comes from the collections index.
Size watch: items per collection have no cap; a collection above 100000 items records
``CollectionItemsOverThreshold`` for an alarm.
"""

from __future__ import annotations

import pytest
from domain.errors import CollectionQuotaExceededError
from domain.size_watch import LARGE_COLLECTION_METRIC, THRESHOLD, LargeCollectionWatch
from infra.search_adapters import OpenSearchCollectionCounter

from .service_support import OWNER, build_service


class FakeCounter:
    def __init__(self, count):
        self._count = count
        self.calls = 0

    def count(self, tenant_id):
        self.calls += 1
        return self._count


def quota_service(repo, searcher, depth, scheduler, *, count, limit=3):
    metrics: list[str] = []
    service = build_service(
        repo,
        searcher,
        depth,
        scheduler,
        collection_counter=FakeCounter(count),
        max_collections=lambda: limit,
        record_metric=metrics.append,
    )
    return service, metrics


class TestQuota:
    def test_a_create_below_the_limit_succeeds(self, repo, searcher, depth, scheduler):
        service, metrics = quota_service(repo, searcher, depth, scheduler, count=2)
        assert service.create(OWNER, name="ok").collection.name == "ok"
        assert metrics == []

    @pytest.mark.parametrize("count", [3, 4, 100_000])
    def test_a_create_at_or_over_the_limit_is_refused_with_409_and_a_metric(
        self, repo, searcher, depth, scheduler, count
    ):
        service, metrics = quota_service(repo, searcher, depth, scheduler, count=count)
        with pytest.raises(CollectionQuotaExceededError) as raised:
            service.create(OWNER, name="nope")
        assert raised.value.status_code == 409
        assert raised.value.error_code == "QUOTA_EXCEEDED"
        assert metrics == ["CollectionQuotaExceeded"]

    def test_nothing_is_written_when_refused(self, repo, searcher, depth, scheduler):
        service, _ = quota_service(repo, searcher, depth, scheduler, count=3)
        with pytest.raises(CollectionQuotaExceededError):
            service.create(OWNER, name="nope")
        assert repo.get("c001") is None

    def test_an_unreadable_count_lets_the_create_through(self, repo, searcher, depth, scheduler):
        service, metrics = quota_service(repo, searcher, depth, scheduler, count=None)
        service.create(OWNER, name="ok")
        assert metrics == []

    def test_a_service_without_a_quota_never_counts(self, repo, searcher, depth, scheduler):
        service = build_service(repo, searcher, depth, scheduler)
        service.create(OWNER, name="ok")

    def test_the_default_limit_is_100000(self):
        from domain.defaults import DEFAULT_MAX_COLLECTIONS, DefaultTenantSettings

        assert DEFAULT_MAX_COLLECTIONS == 100_000
        assert DefaultTenantSettings().max_collections("t") == 100_000


class TestCounterAdapter:
    def test_it_counts_the_tenants_documents_routed_by_tenant(self):
        seen = {}

        class Client:
            def count(self, **kwargs):
                seen.update(kwargs)
                return {"count": 7}

        assert OpenSearchCollectionCounter(Client(), "idx").count("t-1") == 7
        assert seen["routing"] == "t-1"
        assert seen["body"] == {"query": {"term": {"tenantId": "t-1"}}}

    def test_a_failing_index_gives_none(self):
        class Client:
            def count(self, **kwargs):
                raise RuntimeError("down")

        assert OpenSearchCollectionCounter(Client(), "idx").count("t-1") is None


class FakeItems:
    def __init__(self, count):
        self.count = count
        self.calls = 0

    def item_count(self, tenant_id, collection_id):
        self.calls += 1
        if isinstance(self.count, Exception):
            raise self.count
        return self.count


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


class TestLargeCollectionWatch:
    def test_over_the_threshold_records_the_metric(self):
        recorded: list[str] = []
        LargeCollectionWatch(FakeItems(THRESHOLD + 1), recorded.append).observe("t", "c")
        assert recorded == [LARGE_COLLECTION_METRIC]

    def test_at_the_threshold_records_nothing(self):
        recorded: list[str] = []
        LargeCollectionWatch(FakeItems(THRESHOLD), recorded.append).observe("t", "c")
        assert recorded == []

    def test_a_collection_is_counted_once_per_interval(self):
        clock, items, recorded = Clock(), FakeItems(THRESHOLD + 1), []
        watch = LargeCollectionWatch(items, recorded.append, clock=clock)
        watch.observe("t", "c")
        watch.observe("t", "c")
        assert items.calls == 1
        clock.now += 601
        watch.observe("t", "c")
        assert items.calls == 2
        watch.observe("t", "other")
        assert items.calls == 3

    def test_a_failing_count_never_raises(self):
        recorded: list[str] = []
        LargeCollectionWatch(FakeItems(RuntimeError("down")), recorded.append).observe("t", "c")
        assert recorded == []


def test_the_items_service_observes_after_a_manual_add(dynamodb, clock):
    from domain.models import GrantLevel

    from .items_support import CONTRIBUTOR, World, asset, caller

    world = World(dynamodb, clock)
    world.create("c1", grants={CONTRIBUTOR: GrantLevel.CONTRIBUTOR})
    seen: list[tuple[str, str]] = []

    class Watch:
        def observe(self, tenant_id, collection_id):
            seen.append((tenant_id, collection_id))

    world.service._size_watch = Watch()
    world.service.add_items(caller(CONTRIBUTOR), "c1", [asset("a1")])
    assert [cid for _t, cid in seen] == ["c1"]
