"""The stale-while-revalidate policy over the composed-payload cache.

These pin behaviour, not timings. The value of the cache is not "it is fast" — that is
measured on the deployed stack — but that it makes exactly the right choice in each of
five situations, and that none of those situations can make the page wrong or
unavailable. A composition is expensive enough (~1,400 CloudWatch metrics) that
"composed twice when once would do" is a real defect, and "served nothing because the
cache was down" would be a much worse one.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from infra.health_snapshot_repository import HealthSnapshot, SnapshotState
from services.snapshot_cache import SNAPSHOT_KIND_TIMELINE, SnapshotCache

WINDOW = "24h"


class _FakeRepository:
    """A snapshot store with hand-set contents and lease outcomes.

    Not a mock: the policy branches on the *combination* of "is there a snapshot", "how
    old is it" and "did I win the lease", and a mock would happily let a test assert a
    branch that cannot occur.
    """

    def __init__(
        self,
        *,
        snapshot: HealthSnapshot | None = None,
        lease: bool = True,
        enabled: bool = True,
        lease_held: bool = True,
    ) -> None:
        self._snapshot = snapshot
        self._lease = lease
        self.enabled = enabled
        #: What a *reader* sees on the item, independent of whether this caller won the
        #: lease. The cold-wait loop branches on it, so it has to be settable apart.
        self._lease_held = lease_held
        self.puts: list[dict[str, Any]] = []
        self.lease_attempts = 0
        self.releases = 0
        self.gets = 0

    def read(self, _kind: str, _window: str) -> SnapshotState:
        self.gets += 1
        return SnapshotState(snapshot=self._snapshot, lease_held=self._lease_held)

    def get(self, kind: str, window: str) -> HealthSnapshot | None:
        return self.read(kind, window).snapshot

    def acquire_lease(self, _kind: str, _window: str) -> bool:
        self.lease_attempts += 1
        return self._lease

    def put(self, _kind: str, _window: str, payload: dict[str, Any]) -> None:
        self.puts.append(payload)

    def release_lease(self, _kind: str, _window: str) -> None:
        self.releases += 1


def _counting_compute(payload: dict[str, Any] | None = None):
    """A builder that records how many times it ran."""
    calls: list[int] = []

    def compute() -> dict[str, Any]:
        calls.append(1)
        return payload if payload is not None else {"composed": True}

    return compute, calls


def _fresh(payload: dict[str, Any]) -> HealthSnapshot:
    return HealthSnapshot(payload=payload, age_seconds=5.0)


def _stale(payload: dict[str, Any]) -> HealthSnapshot:
    return HealthSnapshot(payload=payload, age_seconds=120.0)


def _expired(payload: dict[str, Any]) -> HealthSnapshot:
    """Older than MAX_STALE_SECONDS — too old to serve at all."""
    return HealthSnapshot(payload=payload, age_seconds=5_000.0)


class TestAFreshSnapshotIsServedWithoutComposing:
    def test_the_stored_payload_is_returned(self):
        repository = _FakeRepository(snapshot=_fresh({"from": "cache"}))
        compute, calls = _counting_compute()

        result = SnapshotCache(repository).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert result == {"from": "cache"}
        assert calls == []

    def test_no_lease_is_taken(self):
        """A fresh read must not touch the lease. Claiming one would serialize readers
        behind a refresh that is not due, which is the opposite of the point."""
        repository = _FakeRepository(snapshot=_fresh({"from": "cache"}))
        compute, _ = _counting_compute()

        SnapshotCache(repository).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert repository.lease_attempts == 0


class TestAStaleSnapshotRevalidatesExactlyOnce:
    def test_the_lease_winner_recomposes_and_stores(self):
        repository = _FakeRepository(snapshot=_stale({"from": "cache"}), lease=True)
        compute, calls = _counting_compute({"from": "fresh"})

        result = SnapshotCache(repository).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert result == {"from": "fresh"}
        assert calls == [1]
        assert repository.puts == [{"from": "fresh"}]

    def test_the_lease_loser_serves_stale_immediately(self):
        """This is the case that makes a watched page cheap: one refresher, everyone
        else answered from the store rather than queued behind a composition."""
        repository = _FakeRepository(snapshot=_stale({"from": "cache"}), lease=False)
        compute, calls = _counting_compute()

        result = SnapshotCache(repository).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert result == {"from": "cache"}
        assert calls == []
        assert repository.puts == []


class TestAnExpiredSnapshotIsNotServed:
    def test_too_old_to_serve_means_compose(self):
        """Past MAX_STALE_SECONDS the stored answer stops being an answer. Serving it
        anyway would let a deployment that changed shape keep describing the old one."""
        repository = _FakeRepository(snapshot=_expired({"from": "ancient"}), lease=True)
        compute, calls = _counting_compute({"from": "fresh"})

        result = SnapshotCache(repository).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert result == {"from": "fresh"}
        assert calls == [1]


class TestAColdKeyComposes:
    def test_the_lease_winner_composes_and_stores(self):
        repository = _FakeRepository(snapshot=None, lease=True)
        compute, calls = _counting_compute({"from": "fresh"})

        result = SnapshotCache(repository).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert result == {"from": "fresh"}
        assert calls == [1]
        assert repository.puts == [{"from": "fresh"}]

    def test_the_lease_loser_reuses_a_snapshot_that_lands_while_it_waits(self, monkeypatch):
        """The first-page-load case. Three heavyweight endpoints request the same window
        at once; one composes and the others must pick up its result rather than each
        buying an identical ~1,400-metric CloudWatch read."""
        import services.snapshot_cache as module

        monkeypatch.setattr(module, "COLD_POLL_INTERVAL_SECONDS", 0.01)

        repository = _FakeRepository(snapshot=None, lease=False, lease_held=True)

        # The winner's write lands on the second poll.
        original_read = repository.read

        def read(kind: str, window: str) -> SnapshotState:
            state = original_read(kind, window)
            if repository.gets >= 2:
                return SnapshotState(snapshot=_fresh({"from": "the winner"}), lease_held=False)
            return state

        repository.read = read  # type: ignore[method-assign]
        compute, calls = _counting_compute()

        result = SnapshotCache(repository).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert result == {"from": "the winner"}
        assert calls == []

    def test_the_lease_loser_gives_up_and_composes_rather_than_waiting_forever(self, monkeypatch):
        """A bounded wait, not a queue. A writer that neither publishes nor releases —
        a container killed mid-compose — must not stall this reader indefinitely."""
        import services.snapshot_cache as module

        monkeypatch.setattr(module, "COLD_POLL_INTERVAL_SECONDS", 0.01)
        monkeypatch.setattr(module, "COLD_WAIT_SECONDS", 0.05)

        repository = _FakeRepository(snapshot=None, lease=False, lease_held=True)
        compute, calls = _counting_compute({"from": "fresh"})

        started = time.monotonic()
        result = SnapshotCache(repository).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert result == {"from": "fresh"}
        assert calls == [1]
        assert time.monotonic() - started < 2.0

    def test_the_waiter_stops_the_moment_the_lease_is_released_without_a_snapshot(self):
        """The writer failed, so waiting out the rest of the budget is dead time.

        This is the case that made the first version of this policy actively harmful. A
        four-second budget shorter than a ~5s composition meant the waiter timed out
        just before the winner landed and then composed anyway — paying the wait *and*
        the work, which measured a cold ``/health`` at 8.3s against ~5s for composing
        immediately. The budget is now longer than a composition, which is only safe
        because this early exit exists: no snapshot and no lease means nobody is coming.
        """
        repository = _FakeRepository(snapshot=None, lease=False, lease_held=False)
        compute, calls = _counting_compute({"from": "fresh"})

        started = time.monotonic()
        result = SnapshotCache(repository).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert result == {"from": "fresh"}
        assert calls == [1]
        # One poll interval, not the full 12-second budget.
        assert time.monotonic() - started < 2.0

    def test_a_loser_that_composed_itself_does_not_overwrite_the_winner(self):
        """It never won the lease, so it must not publish. Two writers racing on one key
        is how a cache starts serving a torn or older answer than it already had."""
        repository = _FakeRepository(snapshot=_stale({"from": "cache"}), lease=False)
        compute, _ = _counting_compute()

        SnapshotCache(repository).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert repository.puts == []


class TestFailuresNeverCostThePageItsContent:
    def test_no_store_configured_composes_transparently(self):
        """An unset table is a supported state — the pre-cache behaviour — not an error."""
        compute, calls = _counting_compute({"from": "fresh"})

        result = SnapshotCache(None).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert result == {"from": "fresh"}
        assert calls == [1]

    def test_a_disabled_store_composes_transparently(self):
        repository = _FakeRepository(enabled=False)
        compute, calls = _counting_compute({"from": "fresh"})

        result = SnapshotCache(repository).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert result == {"from": "fresh"}
        assert calls == [1]
        assert repository.lease_attempts == 0

    def test_a_failed_composition_releases_the_lease(self):
        """Otherwise one failure pins the key for the full lease duration and every
        reader behind it is told "stale" instead of getting to retry."""
        repository = _FakeRepository(snapshot=None, lease=True)

        def compute() -> dict[str, Any]:
            raise RuntimeError("CloudWatch is having a day")

        with pytest.raises(RuntimeError):
            SnapshotCache(repository).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert repository.releases == 1
        assert repository.puts == []

    def test_a_failed_composition_without_the_lease_releases_nothing(self):
        """Releasing a lease this caller does not hold would hand the key to a third
        writer while the real holder is still composing."""
        repository = _FakeRepository(snapshot=_expired({"old": True}), lease=False)

        def compute() -> dict[str, Any]:
            raise RuntimeError("nope")

        with pytest.raises(RuntimeError):
            SnapshotCache(repository).get_or_compute(SNAPSHOT_KIND_TIMELINE, WINDOW, compute)

        assert repository.releases == 0


class TestAFreshnessOverride:
    """Slow-changing payloads (deploy markers) can stay fresh for longer."""

    def test_a_longer_freshness_serves_an_older_snapshot_without_composing(self):
        repository = _FakeRepository(snapshot=_stale({"from": "cache"}), lease=True)
        compute, calls = _counting_compute()
        payload = SnapshotCache(repository).get_or_compute(
            "MARKERS_DEPLOY", "24h", compute, fresh_seconds=300
        )
        assert payload == {"from": "cache"}
        assert calls == []

    def test_without_an_override_the_same_snapshot_revalidates(self):
        repository = _FakeRepository(snapshot=_stale({"from": "cache"}), lease=True)
        compute, calls = _counting_compute()
        SnapshotCache(repository).get_or_compute("MARKERS_DEPLOY", "24h", compute)
        assert len(calls) == 1
