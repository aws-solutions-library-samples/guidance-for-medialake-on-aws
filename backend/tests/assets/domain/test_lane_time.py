"""Lane time geometry: chunks on the absolute
grid, one ns → ms rounding rule, chunk_ms resolution from the namespace setting."""

import pytest
from domain.lane_time import (
    LIVE_CHUNK_MS,
    LaneGeometry,
    LaneTimeError,
    absolute_ms,
    check_unit_target_fits,
    chunk_index,
    chunk_start_ms,
    chunks_meeting,
    day_index,
    hour_index,
    ns_to_ms,
    relative_seconds,
    resolve_chunk_ms,
    seconds_to_ms,
)

T0_NS = 1_761_200_040_000_000_000  # 2026-10-23 06:14:00 UTC, on the minute
T0_MS = 1_761_200_040_000


class TestTheOneRoundingRule:
    def test_half_up_from_ns(self):
        assert ns_to_ms(T0_NS) == T0_MS
        assert ns_to_ms(T0_NS + 499_999) == T0_MS
        assert ns_to_ms(T0_NS + 500_000) == T0_MS + 1
        assert ns_to_ms(str(T0_NS + 999_999)) == T0_MS + 1

    def test_seconds_go_through_the_same_rule(self):
        assert seconds_to_ms(3600) == 3_600_000
        assert seconds_to_ms(3604.2) == 3_604_200
        assert seconds_to_ms(0.0004999) == 0
        assert seconds_to_ms(0.0005) == 1

    def test_a_window_on_the_ns_grid_lands_on_its_chunk_edge_whatever_the_start(self):
        """A source whose timeline starts at a sub-millisecond offset: a window
        [k·60 s, (k+1)·60 s) sent as relative seconds still starts on a chunk edge."""
        origin = T0_NS + 123_456  # 0.123456 ms into the millisecond
        window_start_ns = T0_NS + 7 * 60 * 1_000_000_000  # absolute, on the grid
        rel = (window_start_ns - origin) / 1e9
        absolute = absolute_ms(rel, origin)
        assert absolute == ns_to_ms(window_start_ns)
        assert absolute % LIVE_CHUNK_MS == 0

    def test_relative_is_the_inverse_and_follows_the_current_start(self):
        origin = T0_NS
        a = absolute_ms(90.5, origin)
        assert relative_seconds(a, origin) == 90.5
        # the start moved earlier by 10 s: the stored row does not move, its relative
        # time grows by 10
        assert relative_seconds(a, origin - 10 * 1_000_000_000) == 100.5
        # a file asset: lane time from 0
        assert absolute_ms(12.25, None) == 12_250 and relative_seconds(12_250, None) == 12.25


class TestChunks:
    def test_index_and_start(self):
        assert chunk_index(T0_MS, 60_000) == T0_MS // 60_000
        assert chunk_start_ms(chunk_index(T0_MS + 59_999, 60_000), 60_000) == T0_MS
        with pytest.raises(LaneTimeError):
            chunk_index(1, 0)

    def test_chunks_meeting_a_half_open_range(self):
        assert list(chunks_meeting(0, 60_000, 60_000)) == [0]
        assert list(chunks_meeting(0, 60_001, 60_000)) == [0, 1]
        assert list(chunks_meeting(59_999, 120_000, 60_000)) == [0, 1]
        assert list(chunks_meeting(5, 5, 60_000)) == []
        # a 600 s window covers ten 60 s chunks
        assert len(chunks_meeting(T0_MS, T0_MS + 600_000, 60_000)) == 10

    def test_hour_and_day_indexes_are_absolute(self):
        assert hour_index(T0_MS) == T0_MS // 3_600_000
        assert day_index(T0_MS) == T0_MS // 86_400_000
        hour = (T0_MS // 3_600_000) * 3_600_000
        assert hour_index(hour + 3_599_999) == hour_index(hour) == hour_index(hour + 3_600_000) - 1


class TestChunkSetting:
    def test_auto(self):
        assert resolve_chunk_ms("auto", has_media_timeline=True) == 60_000
        assert resolve_chunk_ms(None, has_media_timeline=True, duration_ms=10) == 60_000
        # a 90-minute title: 300 s (18 chunks); an 8-hour recording: 720 s (40 chunks)
        assert (
            resolve_chunk_ms("auto", has_media_timeline=False, duration_ms=90 * 60_000) == 300_000
        )
        assert (
            resolve_chunk_ms("auto", has_media_timeline=False, duration_ms=8 * 3_600_000) == 720_000
        )
        assert resolve_chunk_ms("auto", has_media_timeline=False) == 300_000

    def test_seconds_and_whole(self):
        assert resolve_chunk_ms(10, has_media_timeline=True) == 10_000
        assert resolve_chunk_ms("120", has_media_timeline=False) == 120_000
        assert resolve_chunk_ms("whole", has_media_timeline=False) is None
        for bad in ("soon", 0, -5, 1.5):
            with pytest.raises(LaneTimeError):
                resolve_chunk_ms(bad, has_media_timeline=False)

    def test_unit_target_must_fit_the_chunk(self):
        check_unit_target_fits(60_000, 20_000)
        check_unit_target_fits(None, 999_999)  # whole: always fits
        with pytest.raises(LaneTimeError):
            check_unit_target_fits(10_000, 20_000)


class TestGeometry:
    def test_whole_lane_is_one_chunk_and_never_range_only(self):
        g = LaneGeometry(chunk_ms=None, origin_ns=None)
        assert g.chunk_of(10**9) == 0 and list(g.chunks_for(0, 5)) == [0]
        assert g.range_only(timeline_open_or_stalled=True, chunk_count=10**6) is False

    def test_range_only_is_open_or_stalled_or_long(self):
        g = LaneGeometry(chunk_ms=60_000, origin_ns=T0_NS)
        assert g.range_only(timeline_open_or_stalled=True, chunk_count=1) is True
        assert g.range_only(timeline_open_or_stalled=False, chunk_count=2_000) is False
        assert g.range_only(timeline_open_or_stalled=False, chunk_count=2_001) is True
        assert g.chunk_of(T0_MS + 61_000) == T0_MS // 60_000 + 1
