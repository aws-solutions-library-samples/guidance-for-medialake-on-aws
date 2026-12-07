"""PhaseTimings: per-phase wall time for one search, safe across the vector-lane threads."""

from __future__ import annotations

import threading
import time

from domain.phase_timings import PhaseTimings


def test_phases_add_up_and_report_milliseconds():
    t = PhaseTimings()
    with t.phase("lexical"):
        time.sleep(0.02)
    with t.phase("lexical"):
        time.sleep(0.01)
    t.add("queryEmbed", 0.5)

    out = t.as_dict()
    assert out["phasesMs"]["lexical"] >= 25
    assert out["phasesMs"]["queryEmbed"] == 500.0
    assert out["totalMs"] >= out["phasesMs"]["lexical"]


def test_lanes_count_their_calls_from_several_threads():
    t = PhaseTimings()

    def lane(name):
        for _ in range(2):
            with t.lane(name, "routeQuery"):
                time.sleep(0.001)

    threads = [threading.Thread(target=lane, args=(n,)) for n in ("visual", "audio", "text")]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    lanes = t.as_dict()["lanesMs"]
    assert set(lanes) == {"visual", "audio", "text"}
    assert all(v["routeQueryCalls"] == 2 for v in lanes.values())


def test_a_failing_block_is_still_timed():
    t = PhaseTimings()
    try:
        with t.phase("vector"):
            raise RuntimeError("lane failed")
    except RuntimeError:
        pass
    assert "vector" in t.as_dict()["phasesMs"]


def test_notes_ride_with_the_timings():
    t = PhaseTimings()
    t.note("queryVectorSource", "table")
    assert t.as_dict()["queryVectorSource"] == "table"
    assert "lanesMs" not in t.as_dict()
