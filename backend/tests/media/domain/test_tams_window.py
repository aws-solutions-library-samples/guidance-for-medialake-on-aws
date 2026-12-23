"""``domain.tams_window`` — one bounded playback window as a flat segment list."""

from __future__ import annotations

import pytest
from domain.tams_scope import ScopeError, TimeRange
from domain.tams_window import (
    AUDIO_FORMAT,
    DEFAULT_SPAN_SECONDS,
    GAP_MS,
    MAX_COLLECTION_MEMBERS,
    MAX_SEGMENTS,
    MAX_SPAN_SECONDS,
    MIN_SPAN_SECONDS,
    VIDEO_FORMAT,
    flow_language,
    has_earlier,
    has_later,
    member_ids,
    paired,
    parse_span_seconds,
    parse_start_ms,
    pick_audio,
    pick_video,
    playable_container,
    window_range,
    window_segments,
)

NS = 1_000_000_000
T0 = 1_761_200_000 * NS
HOUR = 3600 * NS
URL = "https://store-bucket.s3.us-east-1.amazonaws.com/seg"


def _segment(start_s: float, end_s: float, name: str = "a", **extra):
    def stamp(seconds: float) -> str:
        ns = T0 + int(seconds * NS)
        return f"{ns // NS}:{ns % NS}"

    return {
        "object_id": name,
        "timerange": f"[{stamp(start_s)}_{stamp(end_s)})",
        "get_urls": [{"url": f"{URL}/{name}?X-Amz-Signature=s", "presigned": True}],
        **extra,
    }


class TestQuery:
    def test_span_defaults_and_is_clamped(self):
        assert parse_span_seconds(None) == DEFAULT_SPAN_SECONDS
        assert parse_span_seconds("") == DEFAULT_SPAN_SECONDS
        assert parse_span_seconds("5") == MIN_SPAN_SECONDS
        assert parse_span_seconds("999999") == MAX_SPAN_SECONDS
        assert parse_span_seconds("120") == 120

    @pytest.mark.parametrize("value", ["abc", "1.5"])
    def test_a_span_that_is_not_a_number_is_refused(self, value):
        with pytest.raises(ScopeError) as exc:
            parse_span_seconds(value)
        assert (exc.value.status, exc.value.code) == (400, "PLAYBACK_WINDOW_INVALID")

    def test_start(self):
        assert parse_start_ms(None) is None
        assert parse_start_ms("0") == 0
        assert parse_start_ms("90500") == 90500
        for bad in ("-1", "x"):
            with pytest.raises(ScopeError):
                parse_start_ms(bad)


class TestWindowRange:
    hour = TimeRange(T0, T0 + HOUR)

    def test_a_complete_asset_plays_from_its_start(self):
        window = window_range(
            self.hour, start_ms=None, span_seconds=600, growing=False, head=T0 + HOUR
        )
        assert window == TimeRange(T0, T0 + 600 * NS)

    def test_a_moment_starts_the_window_in_asset_time(self):
        window = window_range(
            self.hour, start_ms=1_800_000, span_seconds=600, growing=False, head=None
        )
        assert window == TimeRange(T0 + 1800 * NS, T0 + 2400 * NS)

    def test_the_window_never_leaves_the_asset(self):
        window = window_range(
            self.hour, start_ms=3_500_000, span_seconds=600, growing=False, head=None
        )
        assert window == TimeRange(T0 + 3500 * NS, T0 + HOUR)
        assert (
            window_range(self.hour, start_ms=3_600_000, span_seconds=600, growing=False, head=None)
            is None
        )

    def test_a_growing_asset_plays_the_most_recent_span_before_its_head(self):
        source = TimeRange(T0, None)
        head = T0 + 5 * HOUR
        window = window_range(source, start_ms=None, span_seconds=600, growing=True, head=head)
        assert window == TimeRange(head - 600 * NS, head)

    def test_a_growing_asset_shorter_than_the_span_plays_what_it_has(self):
        source = TimeRange(T0, None)
        window = window_range(
            source, start_ms=None, span_seconds=600, growing=True, head=T0 + 100 * NS
        )
        assert window == TimeRange(T0, T0 + 100 * NS)

    def test_an_hour_on_air_stops_at_its_head_not_its_range_end(self):
        head = T0 + 1200 * NS
        window = window_range(self.hour, start_ms=None, span_seconds=600, growing=True, head=head)
        assert window == TimeRange(head - 600 * NS, head)
        # a moment past the head holds nothing yet
        assert (
            window_range(self.hour, start_ms=1_500_000, span_seconds=600, growing=True, head=head)
            is None
        )

    def test_a_growing_asset_without_a_head_plays_from_its_start(self):
        window = window_range(
            TimeRange(T0, None), start_ms=None, span_seconds=600, growing=True, head=None
        )
        assert window == TimeRange(T0, T0 + 600 * NS)

    def test_an_asset_without_a_start_has_no_window(self):
        assert (
            window_range(
                TimeRange(None, None), start_ms=0, span_seconds=600, growing=True, head=None
            )
            is None
        )


class TestNeighbours:
    hour = TimeRange(T0, T0 + HOUR)

    def test_earlier_and_later(self):
        first = TimeRange(T0, T0 + 600 * NS)
        last = TimeRange(T0 + 3000 * NS, T0 + HOUR)
        assert not has_earlier(self.hour, first) and has_later(self.hour, first, None)
        assert has_earlier(self.hour, last) and not has_later(self.hour, last, None)

    def test_nothing_is_later_than_the_head(self):
        head = T0 + 600 * NS
        assert not has_later(self.hour, TimeRange(T0, head), head)

    def test_an_asset_with_no_known_end_is_asked_again(self):
        assert has_later(TimeRange(T0, None), TimeRange(T0, T0 + NS), None)


class TestSegments:
    def test_start_and_length_are_the_assets_own_milliseconds(self):
        rows = window_segments([_segment(6.006, 12.012, "b"), _segment(0, 6.006, "a")], T0)
        assert rows == [
            {"url": f"{URL}/a?X-Amz-Signature=s", "s": 0, "d": 6006},
            {"url": f"{URL}/b?X-Amz-Signature=s", "s": 6006, "d": 6006},
        ]

    def test_a_cut_counts_from_its_own_start(self):
        (row,) = window_segments([_segment(3600, 3606)], T0 + HOUR)
        assert row["s"] == 0

    def test_what_cannot_be_played_is_left_out(self):
        items = [
            _segment(0, 6, "ok"),
            {**_segment(6, 12, "no-url"), "get_urls": []},
            {**_segment(12, 18, "not-presigned"), "get_urls": [{"url": URL, "presigned": False}]},
            {**_segment(18, 24, "http"), "get_urls": [{"url": "http://x/y", "presigned": True}]},
            {**_segment(24, 30, "open"), "timerange": f"[{T0 // NS + 24}:0_"},
            {**_segment(30, 36, "bad"), "timerange": "nonsense"},
            "not a segment",
        ]
        assert [r["s"] for r in window_segments(items, T0)] == [0]

    def test_an_overlapping_segment_is_dropped(self):
        rows = window_segments(
            [_segment(0, 6, "a"), _segment(3, 9, "dup"), _segment(6, 12, "b")], T0
        )
        assert [r["s"] for r in rows] == [0, 6000]

    def test_the_list_is_bounded(self):
        items = [_segment(i, i + 1, f"s{i}") for i in range(MAX_SEGMENTS + 50)]
        assert len(window_segments(items, T0)) == MAX_SEGMENTS


def test_only_mpeg_ts_is_playable():
    assert playable_container({"container": "video/mp2t"})
    assert playable_container({"container": " Video/MP2T "})
    assert playable_container({})
    assert not playable_container({"container": "video/mp4"})


# --- a source with video and audio in separate flows ---------------------------------


def _video(flow_id: str, height: int | None = None, **extra):
    params = {} if height is None else {"frame_height": height}
    return {"id": flow_id, "format": VIDEO_FORMAT, "essence_parameters": params, **extra}


def _audio(flow_id: str, **extra):
    return {"id": flow_id, "format": AUDIO_FORMAT, **extra}


def _rows(*spans: tuple[int, int]):
    return [{"url": f"{URL}/{s}", "s": s, "d": e - s} for s, e in spans]


class TestMembers:
    def test_member_ids_are_listed_distinct_and_bounded(self):
        flow = {"flow_collection": [{"id": "v"}, {"id": "a"}, {"id": "v"}, "x", {"role": "r"}]}
        assert member_ids(flow) == ["v", "a"]
        assert member_ids({}) == [] and member_ids({"flow_collection": None}) == []
        many = {"flow_collection": [{"id": f"m{i}"} for i in range(MAX_COLLECTION_MEMBERS + 9)]}
        assert len(member_ids(many)) == MAX_COLLECTION_MEMBERS

    def test_the_preferred_size_plays_and_the_first_listed_otherwise(self):
        flows = [_audio("a"), _video("v480", 480), _video("v720", 720), _video("v1080", "1080")]
        assert pick_video(flows)["id"] == "v1080"
        assert pick_video([_video("v480", 480), _video("v360", 360)])["id"] == "v480"
        assert pick_video([_video("plain"), _video("v2160", 2160)])["id"] == "v2160"
        assert pick_video([_audio("a")]) is None and pick_video([]) is None

    def test_a_video_flow_that_is_not_mpeg_ts_is_not_played(self):
        flows = [_video("mp4", 1080, container="video/mp4"), _video("ts", 720)]
        assert pick_video(flows)["id"] == "ts"

    def test_the_first_playable_audio_flow_plays(self):
        flows = [
            _video("v"),
            _audio("wav", container="audio/wav"),
            _audio("en", container="audio/aac"),
            _audio("fr"),
        ]
        assert pick_audio(flows)["id"] == "en"
        assert pick_audio([_audio("ts", container="video/mp2t")])["id"] == "ts"
        assert pick_audio([_video("v")]) is None

    def test_a_language_is_passed_on_only_when_it_is_a_plain_tag(self):
        assert flow_language(_audio("a", tags={"language": "EN-gb"})) == "en-gb"
        assert flow_language(_audio("a", tags={"hls_language": ["fr"]})) == "fr"
        assert flow_language(_audio("a", essence_parameters={"lang": "de"})) == "de"
        for bad in ('en",URI="https://evil.example/x', "en fr", "", "x" * 40, 5, ["en", "fr"]):
            assert flow_language(_audio("a", tags={"language": bad})) is None
        assert flow_language(_audio("a")) is None


class TestPaired:
    def test_contiguous_lists_are_passed_on_whole(self):
        video, audio = _rows((0, 6000), (6000, 12000)), _rows((-2000, 4000), (4000, 12000))
        assert paired(video, audio) == (video, audio, False)

    def test_audio_before_the_video_begins_is_dropped(self):
        video = _rows((6000, 12000))
        audio = _rows((0, 4000), (4000, 6000), (6000, 10000))
        assert paired(video, audio) == (video, _rows((6000, 10000)), False)

    def test_both_lists_stop_at_the_first_gap_in_either(self):
        video = _rows((0, 6000), (6000, 12000), (60000, 66000))
        audio = _rows((0, 4000), (4000, 8000), (8000, 12000), (12000, 16000), (60000, 64000))
        v, a, cut = paired(video, audio)
        assert cut is True
        assert v == _rows((0, 6000), (6000, 12000))
        assert a == _rows((0, 4000), (4000, 8000), (8000, 12000))

    def test_a_gap_in_the_audio_cuts_the_video_too(self):
        video = _rows((0, 6000), (6000, 12000), (12000, 18000))
        audio = _rows((0, 4000), (9000, 12000))
        v, a, cut = paired(video, audio)
        assert cut is True and v == _rows((0, 6000)) and a == _rows((0, 4000))

    def test_a_small_step_between_segments_is_not_a_gap(self):
        video = _rows((0, 6000), (6000 + GAP_MS, 12000))
        assert paired(video, []) == (video, [], False)

    def test_no_video_is_nothing_to_play(self):
        assert paired([], _rows((0, 4000))) == ([], [], False)
