"""write-edl 1.0.0: the CMX3600 writer, and the handler over a fake store.

The writer's proof is the reader: ``edl-parse``'s ``cmx3600.py`` is loaded from its own
node and every list written here is read back with it. A list that only looks right is
not one an edit system conforms from.
"""

from __future__ import annotations

import importlib.util
import logging
from fractions import Fraction
from pathlib import Path

import handler as h
import pytest
from cmx3600_write import (
    FRAME_RATES,
    MAX_EVENTS,
    EdlClip,
    EdlWriteError,
    frames_to_timecode,
    ms_to_frames,
    reel_name,
    render_edl,
    timecode_to_frames,
)
from medialake_node_core.errors import NodeContractError
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput

_NODE = Path(__file__).resolve().parents[1]
_MANIFEST = load_manifest(_NODE / "node-manifest.json")


def _reader():
    """``edl-parse``'s parser, loaded from that node's own source."""
    path = _NODE.parents[1] / "edl-parse" / "1.0.0" / "src" / "cmx3600.py"
    spec = importlib.util.spec_from_file_location("edl_parse_cmx3600", path)
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


reader = _reader()

CLIPS = [
    EdlClip("A001C003", 0, 5_000, "14:10:00:00", "A001", "A001C003.MOV"),
    EdlClip("Interview wide", 12_000, 15_500),
    EdlClip("B002C001", 20_000, 23_000, "09:00:00:00", "Camera Roll B 002"),
]


# ---------------------------------------------------------------------------
# Timecode
# ---------------------------------------------------------------------------


class TestTimecode:
    def test_the_rates_are_the_ones_the_reader_knows(self):
        assert FRAME_RATES == reader.FRAME_RATES

    def test_non_drop_counts_every_frame(self):
        assert frames_to_timecode(86_400, 24, drop_frame=False) == "01:00:00:00"
        assert frames_to_timecode(36, 24, drop_frame=False) == "00:00:01:12"

    def test_drop_frame_skips_two_numbers_a_minute_but_not_every_tenth(self):
        assert frames_to_timecode(1799, 30, drop_frame=True) == "00:00:59;29"
        # frames ;00 and ;01 of minute one do not exist
        assert frames_to_timecode(1800, 30, drop_frame=True) == "00:01:00;02"
        assert frames_to_timecode(17_982, 30, drop_frame=True) == "00:10:00;00"
        assert frames_to_timecode(107_892, 30, drop_frame=True) == "01:00:00;00"
        assert frames_to_timecode(3_600, 60, drop_frame=True) == "00:01:00;04"

    def test_drop_frame_is_ignored_where_it_does_not_exist(self):
        assert frames_to_timecode(14_400, 24, drop_frame=True) == "00:10:00:00"

    @pytest.mark.parametrize(("fps", "drop"), [(24, False), (25, False), (30, True), (60, True)])
    def test_every_frame_of_an_hour_and_more_reads_back_as_itself(self, fps, drop):
        """The writer's timecode and the reader's agree, frame for frame, across minute
        and ten-minute boundaries. Stepped by a prime so every position in a minute is hit."""
        for frames in [*range(0, 2 * fps * 60 + 10), *range(0, 26 * fps * 3600 // 24, 997)]:
            written = frames_to_timecode(frames, fps, drop_frame=drop)
            assert reader.timecode_to_frames(written, fps, drop_frame=drop) == frames, written
            assert timecode_to_frames(written, fps, drop_frame=drop) == frames

    def test_milliseconds_become_frames_at_the_true_rate(self):
        assert ms_to_frames(1000, Fraction(24)) == 24
        assert ms_to_frames(1001, Fraction(24000, 1001)) == 24
        assert ms_to_frames(1000, Fraction(30000, 1001)) == 30

    def test_past_a_day_of_timecode_is_refused(self):
        assert frames_to_timecode(24 * 3600 * 24 - 1, 24, drop_frame=False) == "23:59:59:23"
        with pytest.raises(EdlWriteError, match="23:59:59"):
            frames_to_timecode(24 * 3600 * 24, 24, drop_frame=False)
        with pytest.raises(EdlWriteError):
            frames_to_timecode(-1, 24, drop_frame=False)

    @pytest.mark.parametrize("tc", ["1:00:00:00", "00:61:00:00", "00:00:00:24", "soon"])
    def test_a_bad_timecode_is_refused(self, tc):
        with pytest.raises(EdlWriteError):
            timecode_to_frames(tc, 24, drop_frame=False)


class TestReel:
    @pytest.mark.parametrize(("given", "written"), [("A001", "A001"), ("a001_x", "A001_X")])
    def test_a_reel_cmx3600_can_carry_is_kept(self, given, written):
        assert reel_name(given) == written

    @pytest.mark.parametrize(
        "given", [None, "", "Camera Roll B 002", "A001C003X", "A-01", "BL", "black", "ax"]
    )
    def test_any_other_is_auxiliary_and_never_black(self, given):
        """A changed reel names a different roll, and BL would read as no source."""
        assert reel_name(given) == "AX"


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------


class TestTheList:
    def test_the_text(self):
        text, facts = render_edl(CLIPS, title="Selects Day 4", frame_rate="24")
        assert text == (
            "TITLE: Selects Day 4\r\n"
            "FCM: NON-DROP FRAME\r\n"
            "\r\n"
            "001  A001     V     C        14:10:00:00 14:10:05:00 01:00:00:00 01:00:05:00\r\n"
            "* FROM CLIP NAME: A001C003\r\n"
            "* SOURCE FILE: A001C003.MOV\r\n"
            "002  AX       V     C        00:00:12:00 00:00:15:12 01:00:05:00 01:00:08:12\r\n"
            "* FROM CLIP NAME: Interview wide\r\n"
            "003  AX       V     C        09:00:20:00 09:00:23:00 01:00:08:12 01:00:11:12\r\n"
            "* FROM CLIP NAME: B002C001\r\n"
        )
        assert facts == {
            "events": 3,
            "frames": 276,
            "duration_ms": 11_500,
            "record_start": "01:00:00:00",
            "record_end": "01:00:11:12",
        }

    @pytest.mark.parametrize(
        ("rate", "drop"), [("23.976", False), ("24", False), ("25", False), ("29.97", True)]
    )
    def test_the_reader_reads_back_what_was_written(self, rate, drop):
        text, facts = render_edl(
            CLIPS, title="Round trip", frame_rate=rate, drop_frame=drop, track="AA/V"
        )
        edl = reader.parse_edl(text, frame_rate=rate)
        fps, true_rate = FRAME_RATES[rate]
        assert edl.title == "Round trip" and edl.drop_frame is drop
        assert edl.skipped_lines == []
        assert [e.number for e in edl.events] == ["001", "002", "003"]
        assert [e.clip_name for e in edl.events] == ["A001C003", "Interview wide", "B002C001"]
        assert [e.reel for e in edl.events] == ["A001", "AX", "AX"]
        assert edl.events[0].source_file == "A001C003.MOV"
        assert {e.track for e in edl.events} == {"AA/V"} and {e.edit_type for e in edl.events} == {
            "C"
        }
        cursor = reader.timecode_to_frames("01:00:00:00", fps, drop_frame=drop)
        for event, clip in zip(edl.events, CLIPS, strict=True):
            origin = (
                reader.timecode_to_frames(clip.source_timecode, fps, drop_frame=drop)
                if clip.source_timecode
                else 0
            )
            assert event.source_in == origin + ms_to_frames(clip.source_start_ms, true_rate)
            length = event.source_out - event.source_in
            assert length == ms_to_frames(clip.source_end_ms, true_rate) - ms_to_frames(
                clip.source_start_ms, true_rate
            )
            # the cut has no gap and no overlap
            assert (event.record_in, event.record_out) == (cursor, cursor + length)
            cursor += length
        assert facts["frames"] == cursor - reader.timecode_to_frames(
            "01:00:00:00", fps, drop_frame=drop
        )

    def test_the_reader_finds_each_source_the_way_it_was_named(self):
        """A reel that could not be written is not looked up: the clip name carries it."""
        text, _ = render_edl(CLIPS, title="x", frame_rate="24")
        first, second, third = reader.parse_edl(text, frame_rate="24").events
        assert first.lookups() == [
            ("clip-name", "A001C003"),
            ("filename", "A001C003.MOV"),
            ("reel", "A001"),
        ]
        assert second.lookups() == [("clip-name", "Interview wide")]
        assert third.lookups() == [("clip-name", "B002C001")]

    def test_a_range_shorter_than_a_frame_still_places_one_frame(self):
        text, facts = render_edl([EdlClip("blink", 1000, 1010)], title="x", frame_rate="24")
        event = reader.parse_edl(text, frame_rate="24").events[0]
        assert event.source_out - event.source_in == 1 and facts["frames"] == 1

    def test_a_name_is_one_line(self):
        text, _ = render_edl(
            [EdlClip("Take\r\n002  BL  V  C  x", 0, 1000, None, None, "a\tb.mov")],
            title="Line\nbreak",
            frame_rate="24",
        )
        edl = reader.parse_edl(text, frame_rate="24")
        assert edl.title == "Line break" and len(edl.events) == 1
        assert edl.events[0].clip_name == "Take 002 BL V C x"
        assert edl.events[0].source_file == "a b.mov"

    def test_drop_frame_is_marked_and_written_with_semicolons(self):
        text, facts = render_edl(
            [EdlClip("a", 0, 60_060)], title="x", frame_rate="29.97", drop_frame=True
        )
        assert "FCM: DROP FRAME" in text
        assert facts["record_start"] == "01:00:00;00" and facts["record_end"] == "01:01:00;02"

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"frame_rate": "23.98"}, "frame rate"),
            ({"frame_rate": "25", "drop_frame": True}, "drop frame exists only"),
            ({"frame_rate": "24", "track": "V2"}, "track"),
            ({"frame_rate": "24", "record_start": "one"}, "not a HH:MM:SS:FF"),
        ],
    )
    def test_a_list_that_cannot_be_written_is_refused(self, kwargs, message):
        with pytest.raises(EdlWriteError, match=message):
            render_edl(CLIPS, title="x", **kwargs)

    def test_no_clips_and_too_many_are_refused(self):
        with pytest.raises(EdlWriteError, match="no clips"):
            render_edl([], title="x", frame_rate="24")
        many = [EdlClip(f"c{i}", 0, 1000) for i in range(MAX_EVENTS + 1)]
        with pytest.raises(EdlWriteError, match="999"):
            render_edl(many, title="x", frame_rate="24")
        text, facts = render_edl(many[:MAX_EVENTS], title="x", frame_rate="24")
        assert facts["events"] == 999 and "\r\n999  AX" in text

    @pytest.mark.parametrize(
        ("clip", "message"),
        [
            (EdlClip("", 0, 1000), "clip 1 has no name"),
            (EdlClip("a", 1000, 1000), "0 <= start < end"),
            (EdlClip("a", 2000, 1000), "0 <= start < end"),
            (EdlClip("a", -5, 1000), "0 <= start < end"),
            (EdlClip("a", 0, 1000, "10:00:00:29"), "source timecode .* out of range at 24"),
        ],
    )
    def test_a_clip_that_cannot_be_placed_is_refused_by_name(self, clip, message):
        with pytest.raises(EdlWriteError, match=message):
            render_edl([clip], title="x", frame_rate="24")

    def test_a_cut_that_runs_past_a_day_is_refused(self):
        with pytest.raises(EdlWriteError, match="23:59:59"):
            render_edl(
                [EdlClip("a", 0, 3_600_000)], title="x", frame_rate="24", record_start="23:30:00:00"
            )


# ---------------------------------------------------------------------------
# The handler
# ---------------------------------------------------------------------------


class _S3:
    def __init__(self):
        self.written: dict[str, tuple[bytes, str]] = {}

    def put_bytes(self, uri, body, content_type):
        self.written[uri] = (body, content_type)


def _ctx(config=None):
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="write-edl",
        instance_id="n_1",
        version="1.0.0",
        node_run_id="nr-1",
        config=dict(config or {}),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )
    ctx.s3 = _S3()
    return ctx


def _run(config=None, data=None):
    ctx = _ctx(config)
    return h.handler.__wrapped__(ctx, NodeInput(data=data or {})).data, ctx


ROWS = [
    {
        "name": "A001C003",
        "asset_id": "a1",
        "source_start_ms": 0,
        "source_end_ms": 5000,
        "source_timecode": "14:10:00:00",
        "reel": "A001",
        "source_file": "A001C003.MOV",
    },
    {"asset_id": "a2", "source_start_ms": 12_000, "source_end_ms": 15_500, "reel": None},
]


def test_writes_the_upstream_clips_and_says_where():
    out, ctx = _run({"title": "Selects Day 4", "frameRate": "25"}, {"clips": ROWS})
    assert (
        out["uri"]
        == "s3://data-bucket/executions/t-1/p-1/e-1/nodes/n_1/artifacts/Selects-Day-4.edl"
    )
    assert (out["bucket"], out["file_name"]) == ("data-bucket", "Selects-Day-4.edl")
    assert out["key"].endswith("/artifacts/Selects-Day-4.edl")
    body, content_type = ctx.s3.written[out["uri"]]
    assert content_type == "text/plain; charset=utf-8" and out["bytes"] == len(body)
    assert out["text"] == body.decode("utf-8")
    assert (out["events"], out["frames"], out["duration_ms"]) == (2, 213, 8520)
    assert (out["record_start"], out["record_end"]) == ("01:00:00:00", "01:00:08:13")
    assert (out["frame_rate"], out["drop_frame"], out["track"]) == ("25", False, "V")
    # the second clip had no name of its own and no source timecode
    assert out["clips_without_source_timecode"] == 1
    events = reader.parse_edl(out["text"], frame_rate="25").events
    assert [e.clip_name for e in events] == ["A001C003", "a2"]
    assert_output_matches_manifest(out, _MANIFEST, label="edl")


def test_clips_in_the_parameter_win_over_the_upstream():
    out, _ = _run(
        {"clips": [ROWS[1]], "clipsSourcePath": "nowhere", "title": "{{unset}}"}, {"clips": ROWS}
    )
    assert out["events"] == 1
    # an unresolved template is "not set": the default title, and the default file name
    assert out["title"] == "Untitled" and out["file_name"] == "Untitled.edl"


def test_another_path_and_the_options_are_used():
    out, _ = _run(
        {
            "clipsSourcePath": "cut.selects",
            "frameRate": "29.97",
            "dropFrame": True,
            "recordStart": "10:00:00;00",
            "track": "AA/V",
        },
        {"cut": {"selects": ROWS[:1]}},
    )
    assert out["drop_frame"] is True and out["record_start"] == "10:00:00;00"
    assert "FCM: DROP FRAME" in out["text"] and " AA/V  C " in out["text"]


def test_a_long_list_is_written_but_not_carried_in_the_output():
    rows = [{"name": f"clip-{i:04d}-with-a-long-name", **ROWS[1]} for i in range(600)]
    out, ctx = _run({}, {"clips": rows})
    assert out["text"] is None and out["bytes"] > h.MAX_INLINE_BYTES
    assert len(ctx.s3.written[out["uri"]][0]) == out["bytes"] and out["events"] == 600
    assert_output_matches_manifest(out, _MANIFEST, label="edl")


def test_a_title_cannot_escape_the_runs_folder():
    out, _ = _run({"title": "../../etc/passwd"}, {"clips": ROWS})
    assert out["file_name"] == "etc-passwd.edl"
    assert out["key"] == "executions/t-1/p-1/e-1/nodes/n_1/artifacts/etc-passwd.edl"


@pytest.mark.parametrize(
    ("config", "data", "message"),
    [
        ({}, {}, r"No clips: 'clipsSourcePath' \(clips\) resolved to nothing"),
        ({"clips": "not a list"}, {}, "Clips must be a list"),
        ({}, {"clips": ["a1"]}, "Clip 1 must be an object"),
        ({}, {"clips": [{"name": "a", "source_end_ms": 5}]}, "Clip 1 has no source_start_ms"),
        ({}, {"clips": [{"name": "a", "source_start_ms": True, "source_end_ms": 5}]}, "Clip 1"),
        ({}, {"clips": [{"source_start_ms": 0, "source_end_ms": 5}]}, "clip 1 has no name"),
        ({"frameRate": "23.98"}, {"clips": ROWS}, "frameRate"),
        ({"track": "V9"}, {"clips": ROWS}, "track"),
        ({"frameRate": "25", "dropFrame": True}, {"clips": ROWS}, "drop frame exists only"),
        ({"recordStart": "noon"}, {"clips": ROWS}, "not a HH:MM:SS:FF"),
    ],
)
def test_what_cannot_be_written_fails_the_step_and_writes_nothing(config, data, message):
    ctx = _ctx(config)
    with pytest.raises(NodeContractError, match=message):
        h.handler.__wrapped__(ctx, NodeInput(data=data))
    assert ctx.s3.written == {}
