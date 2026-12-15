"""script-align — the alignment, the boundaries, and the handler over fakes.

The screenplay is the shape screenplay-parse stages (synthetic "Example Feature"
dialogue); the transcript is built from it the way a cut presents it: scenes REORDERED
(the editor moved the diner scene ahead of the kitchen), speech lower-cased and
re-punctuated as an ASR writes it, and one row per line.
"""

from __future__ import annotations

import gzip
import io
import json
import logging
from pathlib import Path

import handler as h
import pytest
from alignment import (
    VISION_CONFIDENCE_CAP,
    Placement,
    ScriptScene,
    TranscriptRow,
    VisionSegment,
    align,
    fill_from_picture,
    finalise,
    lane_row,
    normalise,
)
from node_middleware import NodeContext, NodeInput

ARRIVAL = ("Biscuit? Is that you?", "You remembered me.")
KITCHEN = (
    "They want an answer by Friday.",
    "Then they can wait until Saturday.",
    "You always do this. You leave, and the house waits for you.",
    "The house is not a person, Milo.",
)
DINER = (
    "Coffee's been on since nine. Nobody else is awake in this town.",
    "Then I picked the right place.",
)

SCREENPLAY = {
    "format": "fountain",
    "scenes": [
        {
            "key": "feat/scn/1",
            "number": "1",
            "heading": "EXT. LANTERN HOUSE - NIGHT",
            "int_ext": "EXT",
            "time_of_day": "NIGHT",
            "entity_id": "entity-scene-1",
            "dialogue": [{"character": "ADA", "text": t} for t in ARRIVAL],
        },
        {
            "key": "feat/scn/2",
            "number": "2",
            "heading": "INT. LANTERN HOUSE - KITCHEN - DAY",
            "int_ext": "INT",
            "time_of_day": "DAY",
            "entity_id": "entity-scene-2",
            "dialogue": [{"character": "MILO", "text": t} for t in KITCHEN],
        },
        {
            "key": "feat/scn/3",
            "number": "3",
            "heading": "INT. HARBOR DINER - NIGHT",
            "int_ext": "INT",
            "time_of_day": "NIGHT",
            "entity_id": None,
            "dialogue": [{"character": "NIGHT CLERK", "text": t} for t in DINER],
        },
        {
            "key": "feat/scn/4",
            "number": "4",
            "heading": "EST. COASTLINE - DAWN",
            "int_ext": "EST",
            "time_of_day": "DAWN",
            "setting": "COASTLINE",
            "entity_id": "entity-scene-4",
            "dialogue": [],
        },
    ],
}


def _asr(text: str) -> str:
    """How a transcript writes a line: lower case, its own punctuation."""
    return text.lower().replace("?", ".").replace(",", "")


def _transcript(*blocks: tuple[int, tuple[str, ...]]) -> list[dict]:
    """Lane rows as ``list_segments`` returns them: one 2 s row per line, 0.5 s apart."""
    rows = []
    for start, lines in blocks:
        at = start
        for line in lines:
            rows.append({"startMs": at, "endMs": at + 2000, "payload": {"label": _asr(line)}})
            at += 2500
    return rows


#: The cut: arrival at 10 s, the DINER at 60 s, the kitchen at 120 s.
CUT = _transcript((10_000, ARRIVAL), (60_000, DINER), (120_000, KITCHEN))


def _scenes() -> list[ScriptScene]:
    return [
        ScriptScene(s["key"], tuple(line["text"] for line in s["dialogue"]))
        for s in SCREENPLAY["scenes"]
    ]


def _rows(segments: list[dict]) -> list[TranscriptRow]:
    return h._rows(segments)


class TestAlignment:
    def test_words_compare_without_case_punctuation_or_apostrophes(self):
        assert normalise("Don't, STOP! It's 9.") == ["dont", "stop", "its", "9"]

    def test_scenes_land_where_their_dialogue_is_even_when_the_cut_reorders_them(self):
        placed = {p.key: p for p in align(_scenes(), _rows(CUT))}
        assert (placed["feat/scn/1"].start_ms, placed["feat/scn/1"].end_ms) == (10_000, 14_500)
        assert (placed["feat/scn/3"].start_ms, placed["feat/scn/3"].end_ms) == (60_000, 64_500)
        assert (placed["feat/scn/2"].start_ms, placed["feat/scn/2"].end_ms) == (120_000, 129_500)
        assert placed["feat/scn/2"].confidence == 1.0

    def test_a_silent_scene_is_reported_not_placed(self):
        coast = next(p for p in align(_scenes(), _rows(CUT)) if p.key == "feat/scn/4")
        assert not coast.placed
        assert coast.reason == "the scene has no dialogue"

    def test_stock_phrases_alone_do_not_place_a_scene(self):
        scenes = [ScriptScene("a", ("Yes.", "No.")), ScriptScene("b", ("No.", "Yes."))]
        rows = _rows(_transcript((0, ("yes", "no", "no", "yes"))))
        assert [p.placed for p in align(scenes, rows)] == [False, False]

    def test_one_stray_match_elsewhere_does_not_stretch_a_scene(self):
        # The diner's last line also turns up, word for word, ten minutes later.
        stray = _transcript((700_000, ("then I picked the right place",)))
        placed = {p.key: p for p in align(_scenes(), _rows(CUT + stray))}
        # Not unique in the transcript any more, so its phrases anchor nothing; the run
        # that leads into it still is, so the scene ends where it always did.
        assert (placed["feat/scn/3"].start_ms, placed["feat/scn/3"].end_ms) == (60_000, 64_500)

    def test_a_scene_whose_matches_are_scattered_takes_its_densest_stretch(self):
        lines = KITCHEN
        rows = _rows(_transcript((0, lines[:1]), (500_000, lines[1:])))
        [placement] = align([ScriptScene("k", lines)], rows, max_gap_ms=60_000)
        assert placement.start_ms == 500_000


class TestBoundaries:
    def _placements(self, *spans: tuple[int, int]) -> list[Placement]:
        return [Placement(str(i), start, end) for i, (start, end) in enumerate(spans)]

    def test_an_overlap_is_split_where_the_scenes_meet(self):
        placements = self._placements((0, 10_000), (8_000, 20_000))
        finalise(placements, [])
        assert [(p.start_ms, p.end_ms) for p in placements] == [(0, 9_000), (9_000, 20_000)]

    def test_boundaries_snap_to_a_cut_within_the_tolerance_only(self):
        placements = self._placements((1_000, 10_400), (12_000, 30_000))
        finalise(placements, [0, 10_000, 14_000, 29_000], tolerance_ms=1_500)
        assert [(p.start_ms, p.end_ms) for p in placements] == [(0, 10_000), (12_000, 29_000)]

    def test_a_scene_left_with_no_length_is_unplaced(self):
        # A scene wholly inside another: the split leaves the inner one nothing.
        placements = self._placements((0, 10_000), (4_000, 6_000))
        finalise(placements, [])
        outer, inner = placements
        assert (outer.start_ms, outer.end_ms) == (0, 7_000)
        assert not inner.placed
        assert inner.reason == "it shares its whole span with another scene"

    def test_a_lane_row_is_milliseconds_and_names_the_story_scene(self):
        row = lane_row(
            Placement("k", 1_000, 4_000, words=10, covered_words=8),
            {
                "heading": "INT. HOUSE - DAY",
                "number": "12A",
                "int_ext": "INT",
                "entity_id": "entity-s",
            },
        )
        assert row == {
            "timeRange": {
                "start_time": {"value": 1_000, "rate": 1000},
                "duration": {"value": 3_000, "rate": 1000},
            },
            "payload": {
                "label": "INT. HOUSE - DAY",
                "confidence": 0.8,
                # Every row says how it was placed (scene-segment-schema 1.2.0).
                "placementMethod": "dialogue",
                "sceneNumber": "12A",
                "intExt": "INT",
                "narrativeSceneRef": "entity-s",
            },
        }


# ---------------------------------------------------------------------------
# The picture pass
# ---------------------------------------------------------------------------


def _said(key: str, start: int, end: int) -> Placement:
    """A scene the dialogue placed."""
    return Placement(key, start, end, anchors=3, words=10, covered_words=9)


def _silent(key: str) -> Placement:
    return Placement(key, words=0, reason="the scene has no dialogue")


def _seen(start_s: float, end_s: float, **fields) -> VisionSegment:
    return VisionSegment(int(start_s * 1000), int(end_s * 1000), **fields)


class TestThePicturePass:
    def test_a_silent_scene_takes_the_picture_scene_inside_its_gap(self):
        placements = [_said("a", 0, 10_000), _silent("b"), _said("c", 30_000, 40_000)]
        scenes = [
            ScriptScene("a", ("x",)),
            ScriptScene("b", (), setting="COASTLINE", int_ext="EST", time_of_day="DAWN"),
            ScriptScene("c", ("y",)),
        ]
        fill_from_picture(
            placements,
            scenes,
            [
                _seen(0, 10, place="KITCHEN", int_ext="INT"),
                _seen(
                    10,
                    30,
                    place="COASTLINE",
                    int_ext="EXT",
                    time_of_day="DAWN",
                    summary="Waves at first light.",
                    confidence=0.9,
                ),
                _seen(30, 40, place="DINER", int_ext="INT"),
            ],
        )
        coast = placements[1]
        assert (coast.start_ms, coast.end_ms, coast.method) == (10_000, 30_000, "vision")
        # The picture said 0.9; a picture placement never claims more than the cap.
        assert coast.confidence == VISION_CONFIDENCE_CAP
        assert coast.summary == "Waves at first light."
        assert coast.reason is None
        # The dialogue placements are untouched.
        assert [(p.start_ms, p.end_ms, p.method) for p in (placements[0], placements[2])] == [
            (0, 10_000, "dialogue"),
            (30_000, 40_000, "dialogue"),
        ]

    def test_two_silent_scenes_split_their_gap_where_the_picture_changes(self):
        placements = [
            _said("a", 0, 10_000),
            _silent("beach"),
            _silent("car"),
            _said("d", 30_000, 40_000),
        ]
        scenes = [
            ScriptScene("a", ("x",)),
            ScriptScene("beach", (), setting="BEACH", int_ext="EXT", time_of_day="DAY"),
            ScriptScene("car", (), setting="CAR - MOVING", int_ext="INT", time_of_day="NIGHT"),
            ScriptScene("d", ("y",)),
        ]
        fill_from_picture(
            placements,
            scenes,
            [
                _seen(10, 18, place="BEACH", int_ext="EXT", time_of_day="DAY"),
                _seen(18, 22, place="BEACH - DUNES", int_ext="EXT", time_of_day="DAY"),
                _seen(22, 30, place="CAR", int_ext="INT", time_of_day="NIGHT"),
            ],
        )
        assert [(p.key, p.start_ms, p.end_ms) for p in placements[1:3]] == [
            ("beach", 10_000, 22_000),
            ("car", 22_000, 30_000),
        ]

    def test_silent_scenes_the_picture_says_nothing_about_take_its_scenes_in_order(self):
        placements = [_said("a", 0, 10_000), _silent("b"), _silent("c"), _said("d", 30_000, 40_000)]
        scenes = [ScriptScene(p.key, ()) for p in placements]
        fill_from_picture(placements, scenes, [_seen(10, 20), _seen(20, 30)])
        assert [(p.start_ms, p.end_ms) for p in placements[1:3]] == [
            (10_000, 20_000),
            (20_000, 30_000),
        ]

    def test_a_scene_the_picture_contradicts_stays_unplaced(self):
        placements = [_said("a", 0, 10_000), _silent("b"), _said("c", 30_000, 40_000)]
        scenes = [
            ScriptScene("a", ("x",)),
            ScriptScene("b", (), setting="KITCHEN", int_ext="INT", time_of_day="NIGHT"),
            ScriptScene("c", ("y",)),
        ]
        fill_from_picture(
            placements, scenes, [_seen(10, 30, place="BEACH", int_ext="EXT", time_of_day="DAY")]
        )
        assert not placements[1].placed
        assert placements[1].reason == (
            "the scene has no dialogue; the picture pass shows no scene for it between its "
            "neighbours"
        )

    def test_a_picture_scene_mostly_over_a_placed_neighbour_is_its_tail_not_a_gap_scene(self):
        placements = [_said("a", 0, 10_000), _silent("b"), _said("c", 30_000, 40_000)]
        scenes = [ScriptScene(p.key, ()) for p in placements]
        # Pegasus ran the first scene on past its last line; its midpoint is inside it.
        fill_from_picture(placements, scenes, [_seen(0, 14), _seen(28, 40)])
        assert not placements[1].placed

    def test_a_gap_whose_neighbours_are_cut_out_of_script_order_is_left_alone(self):
        # Script order a, b, c — but the editor put c before a.
        placements = [_said("a", 50_000, 60_000), _silent("b"), _said("c", 10_000, 20_000)]
        scenes = [ScriptScene(p.key, ()) for p in placements]
        fill_from_picture(placements, scenes, [_seen(20, 50), _seen(60, 90)])
        assert not placements[1].placed
        assert "cut in a different order" in (placements[1].reason or "")

    def test_a_scene_moved_into_the_gap_is_never_overlapped(self):
        # d is later in the script but the edit put it between a and c, inside b's gap.
        placements = [
            _said("a", 0, 10_000),
            _silent("b"),
            _said("c", 100_000, 110_000),
            _said("d", 40_000, 60_000),
        ]
        scenes = [
            ScriptScene("a", ("x",)),
            ScriptScene("b", (), setting="COAST", int_ext="EXT", time_of_day="DAWN"),
            ScriptScene("c", ("y",)),
            ScriptScene("d", ("z",)),
        ]
        segments = [
            _seen(10, 40, place="COAST", int_ext="EXT", time_of_day="DAWN"),
            _seen(40, 60, place="OFFICE", int_ext="INT"),
            _seen(60, 100, place="COAST", int_ext="EXT", time_of_day="DAWN"),
        ]
        fill_from_picture(placements, scenes, segments)
        coast = placements[1]
        assert coast.placed and coast.method == "vision"
        # One free stretch or the other, never across the scene the dialogue placed.
        assert coast.end_ms <= 40_000 or coast.start_ms >= 60_000
        assert (placements[3].start_ms, placements[3].end_ms) == (40_000, 60_000)

    def test_with_no_picture_scenes_every_unplaced_reason_says_so(self):
        placements = [_said("a", 0, 10_000), _silent("b")]
        fill_from_picture(placements, [ScriptScene("a", ("x",)), ScriptScene("b", ())], [])
        assert placements[1].reason == "the scene has no dialogue; the picture pass saw no scenes"

    def test_picture_placements_snap_and_split_like_the_rest(self):
        placements = [_said("a", 0, 10_000), _silent("b"), _said("c", 30_000, 40_000)]
        scenes = [ScriptScene(p.key, ()) for p in placements]
        fill_from_picture(placements, scenes, [_seen(10.6, 29.2)])
        finalise(placements, [0, 10_000, 30_000], tolerance_ms=1_500)
        assert (placements[1].start_ms, placements[1].end_ms) == (10_000, 30_000)

    def test_a_picture_row_says_so(self):
        placement = Placement("k", 1_000, 4_000, method="vision", vision_confidence=0.4)
        placement.summary = "A car on a dark road."
        payload = lane_row(placement, {"heading": "EXT. ROAD - NIGHT", "int_ext": "EXT"})["payload"]
        assert payload == {
            "label": "EXT. ROAD - NIGHT",
            "confidence": 0.4,
            "placementMethod": "vision",
            "summary": "A car on a dark road.",
            "intExt": "EXT",
        }


# ---------------------------------------------------------------------------
# The handler
# ---------------------------------------------------------------------------

SCREENPLAY_URI = "s3://data-bucket/executions/t-1/p-1/e-1/nodes/n_parse/artifacts/screenplay.json"


class _FakeS3Client:
    def __init__(self) -> None:
        self.puts: dict[tuple[str, str], bytes] = {}

    def put_object(self, **kwargs):
        self.puts[(kwargs["Bucket"], kwargs["Key"])] = kwargs["Body"]
        return {}

    def get_object(self, Bucket: str, Key: str):  # noqa: N803
        return {"Body": io.BytesIO(self.puts[(Bucket, Key)])}


class _FakeS3:
    def __init__(self) -> None:
        self.client = _FakeS3Client()
        self.read: list[str] = []

    def get_json(self, uri: str) -> dict:
        self.read.append(uri)
        return json.loads(json.dumps(SCREENPLAY))


class _FakeAssets:
    def __init__(self, lanes: dict[str, list[dict]]) -> None:
        self.lanes = lanes
        self.calls: list[tuple[str, str]] = []

    def list_segments(self, asset_id: str, namespace: str, **_kwargs):
        self.calls.append((asset_id, namespace))
        return self.lanes.get(namespace, [])


#: Shots: picture edits just off each scene's first and last line.
SHOTS = [{"startMs": ms} for ms in (0, 9_400, 15_000, 59_200, 65_000, 119_500, 130_400)]


def _ctx(
    *, config: dict | None = None, lanes: dict | None = None, subjects=("cut-1",)
) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="script-align",
        instance_id="n_align",
        version="1.0.0",
        node_run_id="nr-1",
        config={"shots_namespace": "video.shots", **(config or {})},
        s3=_FakeS3(),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )
    ctx.assets = _FakeAssets(
        lanes if lanes is not None else {"audio.transcript": CUT, "video.shots": SHOTS}
    )
    ctx.subject_asset_ids = list(subjects)
    return ctx


def _run(ctx: NodeContext, data: dict | None = None) -> dict:
    payload = {"asset_id": "script-1", "screenplay": {"uri": SCREENPLAY_URI}}
    return h.handler.__wrapped__(ctx, NodeInput(data=data or payload)).data


def _staged_rows(ctx: NodeContext) -> list[dict]:
    rows: list[dict] = []
    for (_bucket, key), body in ctx.s3.client.puts.items():
        if key.endswith(".jsonl.gz"):
            rows += [
                json.loads(line) for line in gzip.decompress(body).decode().splitlines() if line
            ]
    return rows


class TestHandler:
    def test_stages_the_scene_lane_in_timeline_order(self):
        ctx = _ctx()
        out = _run(ctx)
        rows = _staged_rows(ctx)
        assert [r["payload"]["sceneNumber"] for r in rows] == ["1", "3", "2"]
        # Snapped to the shot starts within 1.5 s of each boundary.
        arrival = rows[0]["timeRange"]
        assert (arrival["start_time"]["value"], arrival["duration"]["value"]) == (9_400, 5_600)
        assert rows[0]["payload"]["narrativeSceneRef"] == "entity-scene-1"
        # A scene whose entity was not written carries no reference rather than a guess.
        assert "narrativeSceneRef" not in rows[1]["payload"]
        assert out["scenes"]["total_items"] == 3
        assert {r["payload"]["placementMethod"] for r in rows} == {"dialogue"}
        assert out["summary"] == {
            "scene_count": 4,
            "placed_count": 3,
            "unplaced_count": 1,
            "transcript_rows": 8,
            "cuts": 6,
            "snapped": True,
            "vision_pass": False,
            "vision_segments": 0,
            "vision_placed_count": 0,
        }
        assert out["report"]["unplaced"] == [
            {
                "key": "feat/scn/4",
                "heading": "EST. COASTLINE - DAWN",
                "reason": "the scene has no dialogue",
            }
        ]

    def test_the_cut_is_the_runs_subject_not_the_script_upstream(self):
        ctx = _ctx()
        assert _run(ctx)["asset_id"] == "cut-1"
        assert {asset for asset, _lane in ctx.assets.calls} == {"cut-1"}

    def test_without_a_shots_lane_boundaries_stay_on_speech(self):
        ctx = _ctx(config={"shots_namespace": ""})
        out = _run(ctx)
        assert out["summary"]["snapped"] is False
        assert ("cut-1", "video.shots") not in ctx.assets.calls
        assert _staged_rows(ctx)[0]["timeRange"]["start_time"]["value"] == 10_000

    def test_no_transcript_fails_with_the_remedy(self):
        with pytest.raises(h.MissingTranscriptError, match="transcribe it first"):
            _run(_ctx(lanes={}))

    def test_no_screenplay_wire_fails_with_the_remedy(self):
        with pytest.raises(ValueError, match="wire Parse Screenplay"):
            _run(_ctx(), data={"asset_id": "script-1"})


#: What Analyze Video collects for the screenplay-scene-segments prompt (its ``segments``):
#: the kitchen, whose span the dialogue already placed, and the coastline, which has no
#: lines at all.
PICTURE = [
    {
        "definition": "film_scene",
        "startSeconds": 119.5,
        "endSeconds": 130.4,
        "start_ms": 119_500,
        "end_ms": 130_400,
        "fields": {"place": "KITCHEN", "intExt": "INT", "timeOfDay": "DAY", "confidence": 0.9},
    },
    {
        "definition": "film_scene",
        "startSeconds": 130.4,
        "endSeconds": 150.0,
        # Analyze Video's millisecond keys can be null; the seconds are read instead.
        "start_ms": None,
        "end_ms": None,
        "fields": {
            "place": "COASTLINE",
            "intExt": "est",
            "timeOfDay": "DAWN",
            "summary": "The coast at first light.",
            "confidence": 0.8,
        },
    },
]


class TestHandlerWithAPicturePass:
    def test_the_silent_scene_is_placed_from_the_picture_and_says_so(self):
        ctx = _ctx(config={"vision_segments": PICTURE})
        out = _run(ctx)
        rows = _staged_rows(ctx)
        assert [r["payload"]["sceneNumber"] for r in rows] == ["1", "3", "2", "4"]
        coast = rows[-1]
        assert coast["timeRange"]["start_time"]["value"] == 130_400
        assert coast["timeRange"]["duration"]["value"] == 19_600
        assert coast["payload"] == {
            "label": "EST. COASTLINE - DAWN",
            "confidence": 0.5,
            "placementMethod": "vision",
            "summary": "The coast at first light.",
            "sceneNumber": "4",
            "intExt": "EST",
            "timeOfDay": "DAWN",
            "narrativeSceneRef": "entity-scene-4",
        }
        # The kitchen keeps the span its dialogue gave it; the picture never overrides it.
        assert [r["payload"]["placementMethod"] for r in rows[:3]] == ["dialogue"] * 3
        assert out["summary"] == {
            "scene_count": 4,
            "placed_count": 4,
            "unplaced_count": 0,
            "transcript_rows": 8,
            "cuts": 6,
            "snapped": True,
            "vision_pass": True,
            "vision_segments": 2,
            "vision_placed_count": 1,
        }
        assert [p["method"] for p in out["report"]["placed"]][-1] == "vision"

    def test_a_picture_pass_that_never_arrived_is_refused_before_anything_is_read(self):
        ctx = _ctx(config={"vision_segments": "{{nodes.analyze_collect.output.segments}}"})
        with pytest.raises(h.UnresolvedVisionSegmentsError, match="did not run"):
            _run(ctx)
        assert ctx.s3.read == [] and ctx.assets.calls == []

    def test_a_blank_picture_pass_is_dialogue_only(self):
        out = _run(_ctx(config={"vision_segments": ""}))
        assert out["summary"]["vision_pass"] is False
        assert out["summary"]["placed_count"] == 3


from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


class TestOutputContract:
    def test_an_alignment(self):
        assert_output_matches_manifest(_run(_ctx()), _MANIFEST, label="aligned")

    def test_an_alignment_with_a_picture_pass(self):
        assert_output_matches_manifest(
            _run(_ctx(config={"vision_segments": PICTURE})), _MANIFEST, label="with picture"
        )
