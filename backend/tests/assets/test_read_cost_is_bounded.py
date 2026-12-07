"""Read-cost ratchet (live-source-read-efficiency R4 / R5 / R7, task 1.3).

Every hot path of a live source is run twice against a moto table — once with a small
collection and once with a large one — under :class:`tests._support.read_cost.ReadCostMeter`,
and its cost (items scanned, approximate RCU/WCU) must be the SAME. A path whose cost
still grows with the collection is recorded in :data:`KNOWN_UNBOUNDED` with the spec task
that fixes it; that ledger is exact in both directions, so a fixed path must be removed
from it and a regression on a bounded path fails outright.

Sizes are kept moderate (hundreds, not the spec's 100 000) so the suite stays in the
per-task tier; growth by a factor of 20–50 is unmistakable either way. The spec's full
scale run is task 2.10.
"""

# ruff: noqa: F811 — the moto harness fixtures are imported from the route tests

from __future__ import annotations

import pytest

from tests._support.read_cost import ReadCost, ReadCostMeter
from tests.assets.api.routes.test_derived_assets_and_windows import derived_body, gns
from tests.assets.api.routes.test_live_source_assets import (  # noqa: F401
    ENDPOINT,
    FLOW,
    call,
    ns,
    put_timeline,
    repo,
    viewer,
    worker,
)

NS = "audio.transcript"
SMALL, LARGE = 20, 600

#: ``case -> (why it still grows, the task that bounds it)``. Shrink-only.
KNOWN_UNBOUNDED: dict[str, str] = {}


def _row(start_ms: int) -> dict:
    return {
        "segment_id": f"s-{start_ms}",
        "namespace": NS,
        "time_range": {
            "start_time": {"value": start_ms / 1000.0, "rate": 1.0},
            "duration": {"value": 1.0, "rate": 1.0},
        },
        "start_ms": start_ms,
        "end_ms": start_ms + 1000,
        "payload": {"text": f"word {start_ms}", "speaker": "S1"},
        "created_by": "w",
        "created_by_type": "workflow",
        "created_at": "2026-10-30T00:00:00Z",
    }


def _lane(repo, asset_id: str, rows: int) -> None:
    """A production lane of about ``rows`` rows, written as 60 s windows (15 rows each)."""
    _live_lane(repo, asset_id, max(1, rows // 15))


_sources = iter(range(10_000))


def _source(repo) -> str:
    """A fresh source asset each time: registration is idempotent by location, so the
    small and large runs of one case need distinct source refs."""
    n = next(_sources)
    src = f"{n:08d}-3333-4333-8333-333333333333"
    body = {
        "source": "connector",
        "connectorId": "conn-1",
        "title": f"Studio {n}",
        "storageLocation": {
            "provider": "source",
            "uri": f"source://store.example.test/{src}",
            "locator": {"sourceRef": src, "endpoint": ENDPOINT, "flowId": FLOW},
        },
        "classification": {"mediaType": "video"},
    }
    status, out, _ = call(repo, worker(), "POST", "/assets", body)
    assert status == 201, out
    return out["data"]["assetId"]


def _measure(repo, fn) -> ReadCost:
    meter = ReadCostMeter(repo._table)
    try:
        before = meter.snapshot()
        fn()
        return meter.snapshot() - before
    finally:
        meter.close()


def _window_rows(start_ms: int) -> list[dict]:
    return [
        {
            "segment_id": f"s-{start_ms + k * 4000}",
            "start_ms": start_ms + k * 4000,
            "end_ms": start_ms + k * 4000 + 3500,
            "payload": {"text": f"word {k}", "speaker": "S1"},
            "created_by": "w",
            "created_by_type": "workflow",
            "run_id": "run-1",
        }
        for k in range(15)
    ]


def _window_write(lanes, asset_id: str, k: int) -> None:
    """What a window costs on the chunk-keyed lane: its own chunk, an append record, the
    state and the summaries — whatever the lane's age."""
    start = _ORIGIN_MS + k * 60_000
    out = lanes.write_range(
        "t1",
        asset_id,
        NS,
        _window_rows(start),
        start_ms=start,
        end_ms=start + 60_000,
        author={"id": "w", "type": "workflow"},
        provenance=None,
        now="t",
    )
    lanes.after_production_change("t1", asset_id, NS, out.chunks)


_ORIGIN_MS = 1_761_200_040_000


def _live_lane(repo, asset_id: str, windows: int):
    """A lane that has received ``windows`` 60 s windows; answers the lane repository."""
    from infra.lane_repository import LaneRepository

    lanes = LaneRepository(repo._table.name)
    lanes._table_obj = repo._table  # the same moto table the meter is attached to
    lanes.create_lane(
        "t1", asset_id, NS, chunk_ms=60_000, origin_ns=_ORIGIN_MS * 1_000_000, now="t"
    )
    for k in range(windows):
        _window_write(lanes, asset_id, k)
    return lanes


# --- the cases -----------------------------------------------------------------------------


def _case_window_write(repo, size: int) -> ReadCost:
    asset_id = _source(repo)
    lanes = _live_lane(repo, asset_id, size // 10)
    return _measure(repo, lambda: _window_write(lanes, asset_id, size // 10))


def _case_get_asset(repo, size: int) -> ReadCost:
    asset_id = _source(repo)
    _lane(repo, asset_id, size)
    return _measure(
        repo,
        lambda: call(
            repo, viewer(), "GET", f"/assets/{asset_id}", path_params={"asset_id": asset_id}
        ),
    )


def _case_get_asset_core(repo, size: int) -> ReadCost:
    asset_id = _source(repo)
    _lane(repo, asset_id, size)
    return _measure(
        repo,
        lambda: call(
            repo,
            viewer(),
            "GET",
            f"/assets/{asset_id}",
            query={"fields": "core"},
            path_params={"asset_id": asset_id},
        ),
    )


def _case_placement(repo, size: int) -> ReadCost:
    """One window placed on a source with ``size`` derived assets (R7)."""
    source_id = _source(repo)
    for k in range(size):
        status, body, _ = call(
            repo, worker(), "POST", "/assets", derived_body(source_id, gns(k), gns(k + 1))
        )
        assert status == 201, body
    put_timeline(repo, source_id, {"start": ns(0), "head": gns(size)})  # cursor at the head
    return _measure(
        repo, lambda: put_timeline(repo, source_id, {"start": ns(0), "head": gns(size + 1)})
    )


def _case_incoming_relationships(repo, size: int) -> ReadCost:
    source_id = _source(repo)
    for k in range(size):
        call(repo, worker(), "POST", "/assets", derived_body(source_id, gns(k), gns(k + 1)))
    return _measure(
        repo,
        lambda: call(
            repo,
            viewer(),
            "GET",
            f"/assets/{source_id}/relationships",
            query={"direction": "incoming", "limit": "10"},
            path_params={"asset_id": source_id},
        ),
    )


CASES = {
    "window write": (_case_window_write, SMALL, LARGE),
    "GET /assets/{id}": (_case_get_asset, SMALL, LARGE),
    "GET /assets/{id}?fields=core": (_case_get_asset_core, SMALL, LARGE),
    "window placement": (_case_placement, 12, 60),
    "GET /assets/{id}/relationships?direction=incoming": (_case_incoming_relationships, 12, 60),
}


def _grows(small: ReadCost, large: ReadCost) -> bool:
    return (
        large.items_scanned > small.items_scanned
        or large.items_written > small.items_written
        or large.rcu > small.rcu * 1.5 + 1
    )


@pytest.mark.parametrize("case", sorted(CASES))
def test_cost_does_not_grow_with_the_collection(repo, case: str) -> None:
    fn, small_n, large_n = CASES[case]
    small = fn(repo, small_n)
    large = fn(repo, large_n)
    grows = _grows(small, large)
    detail = (
        f"{case}: small({small_n}) scanned={small.items_scanned} written={small.items_written} "
        f"rcu={small.rcu:.1f} wcu={small.wcu:.1f}; large({large_n}) scanned={large.items_scanned} "
        f"written={large.items_written} rcu={large.rcu:.1f} wcu={large.wcu:.1f}"
    )
    if case in KNOWN_UNBOUNDED:
        assert grows, f"{detail}\n{case} is now bounded — remove it from KNOWN_UNBOUNDED"
    else:
        assert not grows, f"{detail}\nthe read grew with the collection (R4/R5/R7)"


def test_known_unbounded_names_only_real_cases() -> None:
    assert set(KNOWN_UNBOUNDED) <= set(CASES), set(KNOWN_UNBOUNDED) - set(CASES)
