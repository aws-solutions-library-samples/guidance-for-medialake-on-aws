"""build-clip-list 1.0.0: the handler over a fake Asset Service.

The assets are a synthetic shoot: a camera original with every name an editor uses, a
file known only by its file name, one with nothing but a title, and one nobody probed.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path
from typing import Any

import handler as h
import pytest
from medialake_node_core.errors import NodeContractError
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput

_NODE = Path(__file__).resolve().parents[1]
_MANIFEST = load_manifest(_NODE / "node-manifest.json")

ASSETS: dict[str, dict[str, Any]] = {
    # A camera original: clip name, file, one reel, probed duration, rate and timecode.
    "a1": {
        "detail": {
            "assetId": "a1",
            "title": "Day 4 master",
            # A namespace is a flat key, keyed by its block's field names. The timecode is
            # stored as a frame index at a rate: 14:10:00:00 at 25 frames a second.
            "metadata": {
                "technical.general": {"duration": "60"},
                "technical.video": {
                    "frameRate": 25,
                    "timecodeStart": {"value": 1_275_000, "rate": 25},
                },
            },
            "representations": [],
        },
        "identifiers": {
            "clip-name": ["A001C003"],
            "filename": ["A001C003.MOV"],
            "reel": ["A001"],
        },
    },
    # Known only by its file; its duration is on the original representation.
    "a2": {
        "detail": {
            "assetId": "a2",
            "title": "interview",
            "metadata": {},
            "representations": [
                {"purposes": ["source/original"], "technical": {"durationSeconds": "30.5"}}
            ],
        },
        "identifiers": {"filename": ["Interview Wide.mp4"], "reel": ["R1", "R2"]},
    },
    # Nothing but a title, and a timecode somebody wrote into its own namespace.
    "a3": {
        "detail": {
            "assetId": "a3",
            "title": "  B-roll harbour  ",
            "metadata": {
                "editorial": {"start_timecode": "01:00:00;00"},
                "technical.general": {"duration": 12},
            },
            "representations": [],
        },
        "identifiers": {},
    },
    # Never probed: no duration anywhere, no title.
    "a4": {"detail": {"assetId": "a4", "metadata": {}, "representations": []}, "identifiers": {}},
}


class _Assets:
    def __init__(self):
        self.detail_calls: list[str] = []
        self.identifier_calls: list[str] = []

    def get_asset_detail(self, asset_id):
        self.detail_calls.append(asset_id)
        if asset_id not in ASSETS:
            raise RuntimeError(f"get_asset_detail failed for 'assets/{asset_id}' with status 404.")
        return ASSETS[asset_id]["detail"]

    def get_identifiers(self, asset_id):
        self.identifier_calls.append(asset_id)
        return ASSETS[asset_id]["identifiers"]


def _ctx(config=None, subjects=()):
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="build-clip-list",
        instance_id="n_1",
        version="1.0.0",
        node_run_id="nr-1",
        config=dict(config or {}),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )
    ctx.assets = _Assets()
    ctx.subject_asset_ids = list(subjects)
    return ctx


def _run(config=None, data=None, subjects=()):
    ctx = _ctx(config, subjects)
    return h.handler.__wrapped__(ctx, NodeInput(data=data or {})).data, ctx


def _segment(asset_id, start, end):
    """A segment reference with its range in seconds, as the platform writes one."""
    return {
        "kind": "asset_segment",
        "assetId": asset_id,
        "extent": {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": round(start * 1000), "rate": 1000},
                "duration": {"value": round((end - start) * 1000), "rate": 1000},
            },
        },
    }


def _item(ref):
    """A collection item, as List Collection Items emits one."""
    return {"kind": ref["kind"], "ref": ref, "position": 1}


# ---------------------------------------------------------------------------
# A collection's items
# ---------------------------------------------------------------------------


def test_a_collections_items_become_clips_in_the_collections_order():
    items = [
        _item(_segment("a1", 10, 15)),
        _item({"kind": "asset", "assetId": "a2"}),
        _item(_segment("a1", 2, 4.5)),
    ]
    out, ctx = _run({}, {"collection_id": "c1", "items": items})

    first, second, third = out["clips"]
    assert first == {
        "index": 1,
        "asset_id": "a1",
        "ref_key": first["ref_key"],
        "kind": "asset_segment",
        "name": "A001C003",
        "source_file": "A001C003.MOV",
        "reel": "A001",
        "source_start_ms": 10_000,
        "source_end_ms": 15_000,
        "duration_ms": 5_000,
        "record_start_ms": 0,
        "record_end_ms": 5_000,
        "source_timecode": "14:10:00:00",
        "source_timecode_from": "asset",
        "frame_rate": 25.0,
    }
    assert first["ref_key"].startswith("ASEG#a1#")
    # a whole asset: zero to its duration, named by its file without the extension
    assert (second["kind"], second["ref_key"]) == ("asset", "ASSET#a2")
    assert (second["name"], second["source_file"]) == ("Interview Wide", "Interview Wide.mp4")
    assert (second["source_start_ms"], second["source_end_ms"]) == (0, 30_500)
    # two reels do not say which roll the clip is from
    assert second["reel"] is None
    assert (second["source_timecode"], second["source_timecode_from"]) == (None, "none")
    assert second["frame_rate"] is None
    # laid end to end
    assert (second["record_start_ms"], second["record_end_ms"]) == (5_000, 35_500)
    assert (third["record_start_ms"], third["record_end_ms"]) == (35_500, 38_000)
    assert out["total_duration_ms"] == 38_000 and out["count"] == 3
    assert out["asset_ids"] == ["a1", "a2"]
    assert out["skipped"] == []
    assert out["summary"] == {"clips": 3, "skipped": 0, "assets": 2, "without_source_timecode": 1}
    # each asset is read once, however many clips it gives
    assert ctx.assets.detail_calls == ["a1", "a2"]
    assert ctx.assets.identifier_calls == ["a1", "a2"]
    assert_output_matches_manifest(out, _MANIFEST, label="clips")


def test_a_name_falls_back_to_the_title_then_the_id():
    out, _ = _run({"items": ["a3", _segment("a4", 1, 2)]})
    harbour, unprobed = out["clips"]
    assert (harbour["name"], harbour["source_file"]) == ("B-roll harbour", None)
    # a timecode in any namespace is the asset's, spelled either way
    assert (harbour["source_timecode"], harbour["source_timecode_from"]) == (
        "01:00:00;00",
        "asset",
    )
    assert (unprobed["name"], unprobed["source_timecode_from"]) == ("a4", "none")
    # a segment of an asset of unknown duration is taken as given
    assert (unprobed["source_start_ms"], unprobed["source_end_ms"]) == (1_000, 2_000)


# ---------------------------------------------------------------------------
# A lane's rows, and a list
# ---------------------------------------------------------------------------


def test_a_lanes_rows_are_parts_of_the_runs_subject():
    rows = [
        {"start_time": 0, "end_time": 2.5, "scene_label": "arrival"},
        {"start_time": 30, "end_time": 31, "assetId": "a2"},
    ]
    out, _ = _run({"itemsSourcePath": "scene_records"}, {"scene_records": rows}, subjects=["a1"])
    assert [(c["asset_id"], c["source_start_ms"], c["source_end_ms"]) for c in out["clips"]] == [
        ("a1", 0, 2_500),
        ("a2", 30_000, 30_500),  # cut to the asset's own end
    ]


def test_items_in_the_parameter_win_over_the_upstream():
    out, _ = _run({"items": ["a2"], "itemsSourcePath": "nowhere"}, {"items": ["a1"]})
    assert out["asset_ids"] == ["a2"]


# ---------------------------------------------------------------------------
# Order and handles
# ---------------------------------------------------------------------------


ITEMS = [_segment("a2", 20, 21), _segment("a1", 30, 31), _segment("a2", 5, 6), "a3"]


@pytest.mark.parametrize(
    ("order", "expected"),
    [
        ("as_given", [("a2", 20_000), ("a1", 30_000), ("a2", 5_000), ("a3", 0)]),
        ("by_asset", [("a2", 5_000), ("a2", 20_000), ("a1", 30_000), ("a3", 0)]),
        ("by_name", [("a1", 30_000), ("a3", 0), ("a2", 5_000), ("a2", 20_000)]),
    ],
)
def test_the_order_of_the_cut(order, expected):
    out, _ = _run({"items": ITEMS, "order": order})
    assert [(c["asset_id"], c["source_start_ms"]) for c in out["clips"]] == expected
    assert [c["index"] for c in out["clips"]] == [1, 2, 3, 4]
    # the record side follows the order
    assert [c["record_start_ms"] for c in out["clips"]] == [
        sum(c["duration_ms"] for c in out["clips"][:i]) for i in range(4)
    ]


def test_handles_widen_a_segment_and_stop_at_the_assets_ends():
    out, _ = _run(
        {"items": [_segment("a1", 1, 2), _segment("a1", 58, 59.5), "a2"], "handlesSeconds": 2}
    )
    start, end, whole = out["clips"]
    assert (start["source_start_ms"], start["source_end_ms"]) == (0, 4_000)
    assert (end["source_start_ms"], end["source_end_ms"]) == (56_000, 60_000)
    # a whole asset has no handles
    assert (whole["source_start_ms"], whole["source_end_ms"]) == (0, 30_500)


def test_the_default_source_timecode_fills_only_what_the_asset_lacks():
    out, _ = _run({"items": ["a1", "a2"], "defaultSourceTimecode": "10:00:00:00"})
    camera, interview = out["clips"]
    assert (camera["source_timecode"], camera["source_timecode_from"]) == ("14:10:00:00", "asset")
    assert (interview["source_timecode"], interview["source_timecode_from"]) == (
        "10:00:00:00",
        "default",
    )
    assert out["summary"]["without_source_timecode"] == 1


@pytest.mark.parametrize(
    ("stored", "written"),
    [
        ({"value": 1_275_000, "rate": 25}, "14:10:00:00"),
        # 29.97 as its exact rate, counted non-drop and then drop frame: one minute of
        # frames lands two frame numbers later when the count skips them.
        ({"value": 1800, "rate": 29.97, "rateNum": 30000, "rateDen": 1001}, "00:01:00:00"),
        (
            {"value": 1800, "rate": 29.97, "rateNum": 30000, "rateDen": 1001, "dropFrame": True},
            "00:01:00;02",
        ),
        # drop frame means nothing at a rate that has none
        ({"value": 1500, "rate": 25, "dropFrame": True}, "00:01:00:00"),
        ({"value": -1, "rate": 25}, None),
        ({"value": 10, "rate": 0}, None),
        ({"value": True, "rate": 25}, None),
        ({"rate": 25}, None),
        # past a day of timecode
        ({"value": 25 * 60 * 60 * 24, "rate": 25}, None),
    ],
)
def test_a_stored_timecode_is_written_out_at_its_own_rate(stored, written):
    assert h._source_timecode({"technical.video": {"timecodeStart": stored}}) == written


def test_the_probed_blocks_answer_before_any_other_namespace():
    metadata = {
        "aaa.custom": {"start_timecode": "09:00:00:00"},
        "technical.general": {"timecodeStart": "02:00:00:00"},
        "technical.video": {"timecodeStart": "01:00:00:00", "frameRate": "23.976"},
    }
    assert h._source_timecode(metadata) == "01:00:00:00"
    assert h._frame_rate({"metadata": metadata}) == 23.976
    del metadata["technical.video"]
    assert h._source_timecode(metadata) == "02:00:00:00"
    assert h._frame_rate({"metadata": metadata}) is None
    del metadata["technical.general"]
    assert h._source_timecode(metadata) == "09:00:00:00"


@pytest.mark.parametrize(
    ("video", "rate"),
    [
        # the exact fraction wins over the rounded number beside it
        ({"frameRate": 30, "frameRateRational": {"numerator": 30000, "denominator": 1001}}, 29.97),
        ({"frameRate": 25, "frameRateRational": {"numerator": 25}}, 25.0),
        ({"frameRate": "23.976"}, 23.976),
        # a block written before the shared shape holds a list
        ([{"frameRate": 50}], 50.0),
        ({"frameRateRational": {"numerator": 0, "denominator": 1}}, None),
        ({}, None),
        ([], None),
    ],
)
def test_the_original_files_rate_answers_when_the_named_block_is_empty(video, rate):
    detail = {
        "metadata": {},
        "representations": [
            {"purposes": ["proxy/viewing"], "technical": {"video": {"frameRate": 12}}},
            {"purposes": ["source/original"], "technical": {"video": video}},
        ],
    }
    assert h._frame_rate(detail) == rate
    # the named block still answers first
    detail["metadata"] = {"technical.video": {"frameRate": 24}}
    assert h._frame_rate(detail) == 24.0


# ---------------------------------------------------------------------------
# What cannot be a clip
# ---------------------------------------------------------------------------


UNUSABLE = [
    {"kind": "entity", "entityId": "ent-1"},
    "a4",
    {
        "kind": "asset_segment",
        "assetId": "a1",
        "extent": {"kind": "page_range", "pageStart": 1, "pageEnd": 2},
    },
    _segment("a1", 90, 95),
]


def test_what_cannot_be_a_clip_is_listed_with_its_reason():
    out, ctx = _run({"items": ["a1", *UNUSABLE]})
    assert [c["asset_id"] for c in out["clips"]] == ["a1"]
    assert [(s["ref_key"].split("#")[0], s["reason"]) for s in out["skipped"]] == [
        ("ENTITY", "an entity has no media"),
        ("ASSET", "the asset's duration is not known, so the whole asset has no end"),
        ("ASEG", "the segment is not a time range"),
        ("ASEG", "the segment starts at 90000 ms, past the asset's end at 60000 ms"),
    ]
    assert out["summary"]["skipped"] == 4
    # an entity is never looked up as an asset
    assert "ent-1" not in ctx.assets.detail_calls
    assert_output_matches_manifest(out, _MANIFEST, label="clips")


def test_fail_stops_on_the_first_unusable_item():
    with pytest.raises(NodeContractError, match=r"4 of 5 items cannot be clips\. First: ENTITY#"):
        _run({"items": ["a1", *UNUSABLE], "onUnusable": "fail"})


def test_no_usable_item_at_all_always_fails():
    with pytest.raises(NodeContractError, match="None of the items can be a clip"):
        _run({"items": UNUSABLE})


def test_more_clips_than_the_ceiling_fails():
    with pytest.raises(NodeContractError, match="3 clips; Max Clips is 2"):
        _run({"items": ["a1", "a2", "a3"], "maxClips": 2})


def test_an_asset_that_cannot_be_read_fails_the_step():
    """A failed read is not "this asset has no name": the step stops."""
    with pytest.raises(RuntimeError, match="status 404"):
        _run({"items": ["a1", "missing"]})


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({}, r"No items: 'itemsSourcePath' \(items\) resolved to nothing"),
        ({"items": ["a1"], "order": "random"}, "order must be one of"),
        ({"items": ["a1"], "onUnusable": "ignore"}, "onUnusable must be one of"),
        ({"items": ["a1"], "handlesSeconds": -1}, "handlesSeconds cannot be negative"),
        ({"items": ["a1"], "defaultSourceTimecode": "1:00"}, "not a HH:MM:SS:FF timecode"),
        ({"items": [{"scene": "x"}]}, "names no asset or entity"),
    ],
)
def test_a_bad_request_is_refused(config, message):
    with pytest.raises(NodeContractError, match=message):
        _run(config)


# ---------------------------------------------------------------------------
# With Write Edit Decision List
# ---------------------------------------------------------------------------


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_the_clips_are_what_write_edl_writes_and_edl_parse_reads_back():
    """The three nodes agree: a collection's items go through Write Edit Decision List's
    own handler, and the reader reads back events that name the same sources over the
    same ranges. A key renamed on one side fails here."""
    nodes = _NODE.parents[1]
    write_edl = _load("write_edl_handler", nodes / "write-edl/1.0.0/src/handler.py")
    reader = _load("edl_parse_cmx3600", nodes / "edl-parse/1.0.0/src/cmx3600.py")

    out, _ = _run({"items": [_segment("a1", 10, 15), _segment("a2", 0, 30), "a3"]})

    class _S3:
        written: dict = {}

        def put_bytes(self, uri, body, content_type):
            self.written[uri] = body

    ctx = _ctx({"title": "Selects", "frameRate": "25"})
    ctx.s3 = _S3()
    written = write_edl.handler.__wrapped__(ctx, NodeInput(data=out)).data
    assert written["clips_without_source_timecode"] == out["summary"]["without_source_timecode"]

    events = reader.parse_edl(ctx.s3.written[written["uri"]].decode(), frame_rate="25").events
    fps, rate = reader.FRAME_RATES["25"]
    assert [e.clip_name for e in events] == ["A001C003", "Interview Wide", "B-roll harbour"]
    assert [e.reel for e in events] == ["A001", "AX", "AX"]
    assert [e.source_file for e in events] == ["A001C003.MOV", "Interview Wide.mp4", None]
    # the camera original is placed by its own timecode: 14:10:00:00 plus ten seconds
    assert events[0].source_in == reader.timecode_to_frames("14:10:10:00", fps, drop_frame=False)
    for event, clip in zip(events, out["clips"], strict=True):
        assert reader.frames_to_ms(event.source_out - event.source_in, rate) == clip["duration_ms"]
    assert written["duration_ms"] == out["total_duration_ms"] == 47_000
