"""The eligibility read must see the SYSTEM partition, or no tenant sees a shipped lane.

A seeded (``origin == "system"``) schema emits its lifecycle events scoped to the
``SYSTEM`` sentinel tenant rather than to whoever published it — deliberately, so the
SHARED projection moves exactly once (``schema/api/permissions.read_tenant_for_record``).
So the four shipped lanes project into ``TENANT#SYSTEM#NSELIGIBILITY``.

This read queried only the caller's own partition, which for every real tenant is empty.
The segment indexer then raised ``NamespaceEligibilityUnknown`` for every lane and NO
segment reached the search index — the timeline half of search, dead on arrival. Verified
on a live deployment: four rows present under ``TENANT#SYSTEM``, zero under
``TENANT#default``, and 12 of 15 indexer invocations failing.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from infra.repositories import SYSTEM_TENANT, AssetRepository


def _row(namespace: str, *, indexed: bool, marker: str) -> dict:
    return {
        "PK": "TENANT#x#NSELIGIBILITY",
        "SK": f"NAMESPACE#{namespace}",
        "namespace": namespace,
        "is_indexed": indexed,
        "is_eligible": True,
        "marker": marker,
    }


@pytest.fixture
def repo() -> AssetRepository:
    r = AssetRepository.__new__(AssetRepository)  # no table/boto needed
    return r


def _with_partitions(repo, *, system: list[dict], own: list[dict]) -> MagicMock:
    """Stub `_query_all` so it answers per requested partition."""

    def query_all(**kwargs):
        expr = kwargs["KeyConditionExpression"]
        # The condition renders as `PK = <value>`; read the value off it.
        value = expr._values[1] if hasattr(expr, "_values") else ""
        return system if SYSTEM_TENANT in str(value) else own

    stub = MagicMock(side_effect=query_all)
    repo._query_all = stub
    return stub


class TestSystemLanesAreVisibleToEveryTenant:
    def test_a_tenant_with_no_rows_of_its_own_still_sees_the_shipped_lanes(self, repo):
        _with_partitions(
            repo,
            system=[
                _row("audio.transcript", indexed=True, marker="system"),
                _row("video.shots", indexed=False, marker="system"),
            ],
            own=[],
        )
        rows = repo.list_namespace_eligibility("default")
        by_ns = {r["namespace"]: r for r in rows}
        assert set(by_ns) == {"audio.transcript", "video.shots"}
        # `video.shots` is eligible but NOT indexed — it carries no text yet. Recorded as
        # a definite no, which is what stops the indexer treating it as unknown.
        assert by_ns["audio.transcript"]["is_indexed"] is True
        assert by_ns["video.shots"]["is_indexed"] is False

    def test_both_partitions_are_queried(self, repo):
        stub = _with_partitions(repo, system=[], own=[])
        repo.list_namespace_eligibility("default")
        assert stub.call_count == 2

    def test_the_tenants_own_row_wins_on_conflict(self, repo):
        """A tenant registering a lane at a name the platform also ships is describing
        its OWN data; the platform default must not override it."""
        _with_partitions(
            repo,
            system=[_row("audio.transcript", indexed=False, marker="system")],
            own=[_row("audio.transcript", indexed=True, marker="tenant")],
        )
        rows = repo.list_namespace_eligibility("default")
        assert len(rows) == 1
        assert rows[0]["marker"] == "tenant"
        assert rows[0]["is_indexed"] is True

    def test_reading_as_system_does_not_query_twice(self, repo):
        """The SYSTEM tenant's own partition IS the system partition — querying it
        twice would be a wasted read on every batch."""
        stub = _with_partitions(
            repo, system=[_row("audio.transcript", indexed=True, marker="s")], own=[]
        )
        rows = repo.list_namespace_eligibility(SYSTEM_TENANT)
        assert stub.call_count == 1
        assert [r["namespace"] for r in rows] == ["audio.transcript"]

    def test_rows_without_a_namespace_are_dropped(self, repo):
        """The namespace is the merge key. A row missing it cannot be addressed by the
        indexer anyway, and keeping it would collide every such row onto one entry."""
        _with_partitions(repo, system=[{"PK": "p", "SK": "s", "is_indexed": True}], own=[])
        assert repo.list_namespace_eligibility("default") == []
