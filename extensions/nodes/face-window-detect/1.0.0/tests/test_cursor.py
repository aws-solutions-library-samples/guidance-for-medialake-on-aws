"""The coverage cursor: contiguous frames only, late frames next run, old holes are gaps."""

from __future__ import annotations

import cursor

STEP = 2000


def _times(start: int, end: int, missing: set[int] = frozenset()) -> set[int]:
    return {t for t in range(start, end, STEP) if t not in missing}


def test_a_run_that_sees_frames_up_to_t_minus_10s_stops_there_and_the_next_run_picks_up():
    # 95 frames: under MAX_FRAMES_PER_RUN, so the run stops at the missing frames, not the cap.
    head = 200_000
    present = _times(0, head - 10_000)  # the last 10 s of frames are not written yet
    first = cursor.advance(0, present, head, STEP)
    assert first.covered_until_ms == head - 10_000
    assert first.stopped == "missing"
    assert first.gaps == []
    # The late frames arrive; the next run lists from the cursor and takes them.
    later = cursor.advance(first.covered_until_ms, _times(0, head), head, STEP)
    assert later.frames == list(range(head - 10_000, head, STEP))
    assert later.covered_until_ms == head
    assert later.stopped == "head"


def test_a_three_minute_hole_far_behind_the_head_is_a_gap_and_is_passed():
    head = 900_000
    hole = set(range(100_000, 280_000, STEP))
    out = cursor.advance(0, _times(0, head, hole), head, STEP, max_frames=1000)
    assert out.gaps == [[100_000, 280_000]]
    assert out.covered_until_ms == head
    assert 100_000 not in out.frames and 280_000 in out.frames


def test_a_recent_hole_is_not_a_gap():
    head = 600_000
    out = cursor.advance(0, _times(0, head, {head - 60_000}), head, STEP, max_frames=1000)
    assert out.gaps == []
    assert out.covered_until_ms == head - 60_000


def test_the_run_cap_leaves_the_rest_for_the_next_run():
    out = cursor.advance(0, _times(0, 3_600_000), 3_600_000, STEP, max_frames=300)
    assert len(out.frames) == 300
    assert out.covered_until_ms == 600_000
    assert out.stopped == "cap"


def test_an_unaligned_cursor_starts_on_the_grid():
    assert cursor.first_grid_time(3001, STEP) == 4000
    assert cursor.advance(3001, {4000}, 5000, STEP).frames == [4000]
