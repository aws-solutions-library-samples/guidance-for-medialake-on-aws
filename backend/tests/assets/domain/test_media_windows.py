"""Window planning and placement (``domain.media_windows``) — pure."""

from __future__ import annotations

import pytest
from domain.media_windows import (
    DEFAULT_WINDOW_SECONDS,
    MAX_WINDOWS_PER_WRITE,
    grid_windows,
    place,
    window_id,
    window_ns_of,
)

SEC = 1_000_000_000
W = 60 * SEC
T0 = 29_353_334 * 60 * SEC  # a grid line (a multiple of 60 s)


def test_the_first_window_starts_at_the_first_grid_line_at_or_after_start():
    pieces, cursor = grid_windows(
        cursor=None, start=T0 + 7 * SEC, head=T0 + 200 * SEC, end=None, window_ns=W
    )
    assert pieces == [(T0 + W, T0 + 2 * W), (T0 + 2 * W, T0 + 3 * W)]
    assert cursor == T0 + 3 * W


def test_a_start_on_a_grid_line_is_the_first_window():
    pieces, _ = grid_windows(cursor=None, start=T0, head=T0 + W, end=None, window_ns=W)
    assert pieces == [(T0, T0 + W)]


def test_nothing_is_ready_until_the_head_reaches_a_full_window():
    pieces, cursor = grid_windows(cursor=None, start=T0, head=T0 + 59 * SEC, end=None, window_ns=W)
    assert pieces == [] and cursor is None
    pieces, cursor = grid_windows(
        cursor=T0 + W, start=T0, head=T0 + W + 30 * SEC, end=None, window_ns=W
    )
    assert pieces == [] and cursor == T0 + W


def test_the_next_write_continues_from_the_cursor():
    _, cursor = grid_windows(cursor=None, start=T0, head=T0 + 2 * W, end=None, window_ns=W)
    pieces, cursor2 = grid_windows(
        cursor=cursor, start=T0, head=T0 + 3 * W + SEC, end=None, window_ns=W
    )
    assert pieces == [(T0 + 2 * W, T0 + 3 * W)]
    assert cursor2 == T0 + 3 * W


def test_a_complete_timeline_closes_with_its_partial_tail():
    pieces, cursor = grid_windows(
        cursor=T0 + W, start=T0, head=T0 + W + 25 * SEC, end=T0 + W + 25 * SEC, window_ns=W
    )
    assert pieces == [(T0 + W, T0 + W + 25 * SEC)]
    assert cursor == T0 + W + 25 * SEC
    # Announced once: the next write over the same complete timeline plans nothing.
    again, cursor2 = grid_windows(
        cursor=cursor, start=T0, head=T0 + W + 25 * SEC, end=T0 + W + 25 * SEC, window_ns=W
    )
    assert again == [] and cursor2 == cursor


def test_a_write_announces_at_most_the_cap_and_the_rest_waits():
    head = T0 + (MAX_WINDOWS_PER_WRITE + 10) * W
    pieces, cursor = grid_windows(cursor=None, start=T0, head=head, end=None, window_ns=W)
    assert len(pieces) == MAX_WINDOWS_PER_WRITE
    assert cursor == T0 + MAX_WINDOWS_PER_WRITE * W
    rest, _ = grid_windows(cursor=cursor, start=T0, head=head, end=None, window_ns=W)
    assert len(rest) == 10


def test_a_changed_window_size_continues_from_the_next_grid_line_of_the_new_grid():
    pieces, _ = grid_windows(
        cursor=T0 + 90 * SEC, start=T0, head=T0 + 300 * SEC, end=None, window_ns=120 * SEC
    )
    assert pieces[0] == (T0 + 120 * SEC, T0 + 240 * SEC)


def test_window_ns_defaults_and_rejects_nonsense():
    assert window_ns_of(None) == DEFAULT_WINDOW_SECONDS * SEC
    assert window_ns_of(30) == 30 * SEC
    with pytest.raises(ValueError):
        grid_windows(cursor=None, start=T0, head=T0, end=None, window_ns=0)


def test_window_ids_are_deterministic_per_asset_and_range():
    assert window_id("a", T0, T0 + W) == window_id("a", T0, T0 + W)
    assert window_id("a", T0, T0 + W) != window_id("b", T0, T0 + W)
    assert len(window_id("a", T0, T0 + W)) == 40


# --- placement ---------------------------------------------------------------------------


def _ranges(*items):
    return [{"asset_id": a, "rule_id": r, "start": s, "end": e} for a, r, s, e in items]


def test_windows_land_on_the_source_when_nothing_covers_them():
    out = place(
        [(T0, T0 + W), (T0 + W, T0 + 2 * W)],
        source_asset_id="src",
        ranges=[],
        source_had_windows=False,
    )
    assert [(w.asset_id, w.start, w.end, w.rule_id, w.first_window) for w in out] == [
        ("src", T0, T0 + W, None, True),
        ("src", T0 + W, T0 + 2 * W, None, False),
    ]


def test_windows_land_on_the_derived_asset_covering_them_with_its_first_marked():
    ranges = _ranges(("d1", "hourly", T0 + W, T0 + 3 * W))
    out = place(
        [(T0, T0 + W), (T0 + W, T0 + 2 * W), (T0 + 2 * W, T0 + 3 * W), (T0 + 3 * W, T0 + 4 * W)],
        source_asset_id="src",
        ranges=ranges,
        source_had_windows=False,
    )
    assert [(w.asset_id, w.start, w.end, w.rule_id, w.first_window) for w in out] == [
        ("src", T0, T0 + W, None, True),
        ("d1", T0 + W, T0 + 2 * W, "hourly", True),
        ("d1", T0 + 2 * W, T0 + 3 * W, "hourly", False),
        ("src", T0 + 3 * W, T0 + 4 * W, None, False),
    ]


def test_a_window_straddling_a_boundary_is_announced_in_pieces():
    ranges = _ranges(("d1", "r", T0, T0 + 90 * SEC), ("d2", "r", T0 + 90 * SEC, T0 + 10 * W))
    out = place(
        [(T0 + W, T0 + 2 * W)], source_asset_id="src", ranges=ranges, source_had_windows=True
    )
    assert [(w.asset_id, w.start, w.end, w.first_window) for w in out] == [
        ("d1", T0 + W, T0 + 90 * SEC, False),
        ("d2", T0 + 90 * SEC, T0 + 2 * W, True),
    ]


def test_two_rules_covering_the_same_media_each_get_the_window():
    ranges = _ranges(("hour", "hourly", T0, T0 + 60 * W), ("half", "half-hourly", T0, T0 + 30 * W))
    out = place([(T0, T0 + W)], source_asset_id="src", ranges=ranges, source_had_windows=True)
    assert sorted(w.asset_id for w in out) == ["half", "hour"]
    assert all(w.first_window for w in out)


def test_the_source_first_window_is_only_the_very_first():
    out = place([(T0, T0 + W)], source_asset_id="src", ranges=[], source_had_windows=True)
    assert out[0].first_window is False
