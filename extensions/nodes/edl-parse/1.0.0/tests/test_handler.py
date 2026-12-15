"""edl-parse — the CMX3600 reader, and the handler over fakes.

The list is a synthetic reel of "Example Feature": cuts, a dissolve pair, black, a speed
change, a source known only by its reel, and one nobody can find.
"""

from __future__ import annotations

import io
import logging
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import handler as h
import pytest
from cmx3600 import EdlParseError, frames_to_ms, parse_edl, timecode_to_frames
from node_middleware import NodeContext, NodeInput

EDL = b"""TITLE: EXAMPLE FEATURE REEL 1
FCM: NON-DROP FRAME

001  BL       V     C        00:00:00:00 00:00:02:00 00:59:58:00 01:00:00:00
002  A001C003 V     C        14:10:00:00 14:10:05:00 01:00:00:00 01:00:05:00
* FROM CLIP NAME: A001C003_220101_R1AB.MOV
003  A001C003 V     C        14:10:05:00 14:10:05:00 01:00:05:00 01:00:05:00
003  B002C001 V     D    024 09:00:20:00 09:00:23:00 01:00:05:00 01:00:08:00
* FROM CLIP NAME: A001C003_220101_R1AB.MOV
* TO CLIP NAME: B002C001.MOV
M2   B002C001       048.0                09:00:20:00
004  A001C003 V     C        14:11:00:00 14:11:02:00 01:00:08:00 01:00:10:00
* FROM CLIP NAME: A001C003_220101_R1AB.MOV
005  R3       A     C        02:00:00:00 02:00:03:00 01:00:10:00 01:00:13:00
006  MYSTERY  V     C        03:00:00:00 03:00:01:00 01:00:13:00 01:00:14:00
* SOURCE FILE: /Volumes/RAID/MYSTERY_TAKE.MXF
THIS LINE MEANS NOTHING
"""


class TestTimecode:
    def test_non_drop_frames_count_every_frame(self):
        assert timecode_to_frames("01:00:00:00", 24, drop_frame=False) == 86_400
        assert timecode_to_frames("00:00:01:12", 24, drop_frame=False) == 36

    def test_drop_frame_skips_two_frame_numbers_a_minute_but_not_every_tenth(self):
        # 00:01:00;02 is the first frame of minute one: frames ;00 and ;01 do not exist.
        assert timecode_to_frames("00:01:00;02", 30, drop_frame=True) == 1800
        assert timecode_to_frames("00:10:00;00", 30, drop_frame=True) == 17_982
        assert timecode_to_frames("01:00:00;00", 30, drop_frame=True) == 107_892

    def test_drop_frame_is_ignored_where_it_does_not_exist(self):
        assert timecode_to_frames("00:10:00;00", 24, drop_frame=True) == 14_400

    def test_milliseconds_run_at_the_true_rate(self):
        assert frames_to_ms(24, Fraction(24)) == 1000
        assert frames_to_ms(24, Fraction(24000, 1001)) == 1001

    @pytest.mark.parametrize("tc", ["1:00:00:00", "00:61:00:00", "00:00:00:24"])
    def test_a_bad_timecode_is_refused(self, tc):
        with pytest.raises(EdlParseError):
            timecode_to_frames(tc, 24, drop_frame=False)


class TestTheList:
    @pytest.fixture(scope="class")
    def edl(self):
        return parse_edl(EDL.decode(), frame_rate="24")

    def test_title_events_and_unread_lines(self, edl):
        assert edl.title == "EXAMPLE FEATURE REEL 1"
        assert edl.drop_frame is False
        assert [e.number for e in edl.events] == ["001", "002", "003", "003", "004", "005", "006"]
        assert edl.skipped_lines == [(17, "THIS LINE MEANS NOTHING")]

    def test_a_dissolve_pair_names_its_outgoing_and_incoming_sources(self, edl):
        outgoing, incoming = (e for e in edl.events if e.number == "003")
        assert (outgoing.clip_name, incoming.clip_name) == (
            "A001C003_220101_R1AB.MOV",
            "B002C001.MOV",
        )
        assert (incoming.edit_type, incoming.transition_frames) == ("D", 24)
        # M2 at 48 fps on a 24 fps list is double speed, on the event it follows.
        assert (outgoing.speed, incoming.speed) == (None, 2.0)

    def test_a_source_is_looked_up_by_clip_then_file_then_reel(self, edl):
        first = next(e for e in edl.events if e.number == "002")
        assert first.lookups() == [
            ("clip-name", "A001C003_220101_R1AB.MOV"),
            ("clip-name", "A001C003_220101_R1AB"),
            ("filename", "A001C003_220101_R1AB.MOV"),
            ("reel", "A001C003"),
        ]
        mystery = next(e for e in edl.events if e.number == "006")
        assert mystery.lookups() == [
            ("filename", "MYSTERY_TAKE.MXF"),
            ("clip-name", "MYSTERY_TAKE"),
            ("reel", "MYSTERY"),
        ]

    def test_black_has_no_source(self, edl):
        black = edl.events[0]
        assert black.is_black and black.lookups() == []

    def test_an_unknown_rate_is_refused(self):
        with pytest.raises(EdlParseError, match="frame rate"):
            parse_edl(EDL.decode(), frame_rate="23.98")


# ---------------------------------------------------------------------------
# The handler
# ---------------------------------------------------------------------------


class _FakeS3Client:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def head_object(self, Bucket: str, Key: str):  # noqa: N803
        return {"ContentLength": len(self.body)}

    def get_object(self, Bucket: str, Key: str):  # noqa: N803
        return {"Body": io.BytesIO(self.body)}


class _FakeAssets:
    """The Asset Service as edl-parse calls it."""

    #: (scope, value as looked up) → asset ids carrying it.
    CARRIED = {
        ("clip-name", "A001C003_220101_R1AB"): ["clip-a"],
        ("clip-name", "B002C001"): ["clip-b"],
        # A reel names a whole camera roll: two clips carry it.
        ("reel", "MYSTERY"): ["clip-x", "clip-y"],
        ("reel", "R3"): ["sound-3"],
    }

    def __init__(self) -> None:
        self.lookups: list[tuple[str, list[str]]] = []
        self.sets: list[dict] = []

    def resolve_subject(self, asset_id: str, *, accepts: list[str]):
        uri = f"s3://content/{asset_id}/reel1.edl"
        return SimpleNamespace(primary=lambda: SimpleNamespace(uri=uri))

    def lookup_identifiers(self, scope: str, values: list[str]) -> dict[str, list[str]]:
        self.lookups.append((scope, values))
        return {v: list(self.CARRIED.get((scope, v), [])) for v in values}

    def put_relationship_set(self, asset_id, *, relationship_type, producer, edges):
        self.sets.append(
            {"asset_id": asset_id, "type": relationship_type, "producer": producer, "edges": edges}
        )
        return {"created": len(edges), "updated": 0, "unchanged": 0, "removed": 0}


def _ctx(*, config: dict | None = None, body: bytes = EDL, subjects=("cut-1",)) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="edl-parse",
        instance_id="n_edl",
        version="1.0.0",
        node_run_id="nr-1",
        config={"edl_asset_id": "edl-1", **(config or {})},
        s3=SimpleNamespace(client=_FakeS3Client(body)),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )
    ctx.assets = _FakeAssets()
    ctx.subject_asset_ids = list(subjects)
    return ctx


def _run(ctx: NodeContext) -> dict:
    return h.handler.__wrapped__(ctx, NodeInput(data={})).data


class TestHandler:
    def test_one_edge_per_source_carrying_every_event_that_uses_it(self):
        ctx = _ctx(config={"record_start": "01:00:00:00"})
        out = _run(ctx)
        [written] = ctx.assets.sets
        assert (written["asset_id"], written["type"], written["producer"]) == (
            "cut-1",
            "DERIVED_FROM",
            "edl:edl-1",
        )
        edges = {e["targetAssetId"]: e["metadata"] for e in written["edges"]}
        assert sorted(edges) == ["clip-a", "clip-b", "sound-3"]
        # A001C003 is used twice — two events on ONE edge, in record order, ms from the
        # cut's first frame; its source range stays in its own timecode.
        assert [ev["event"] for ev in edges["clip-a"]["events"]] == ["002", "004"]
        assert edges["clip-a"]["events"][0]["recordRange"] == {"startMs": 0, "endMs": 5000}
        assert edges["clip-a"]["events"][0]["sourceRange"] == {
            "startMs": 51_000_000,
            "endMs": 51_005_000,
        }
        assert edges["clip-a"]["reel"] == "A001C003"
        assert edges["clip-a"]["clipName"] == "A001C003_220101_R1AB.MOV"
        dissolve = edges["clip-b"]["events"][0]
        assert (dissolve["editType"], dissolve["speed"]) == ("D", 2.0)
        assert out["summary"] == {
            "events": 7,
            "black": 1,
            # The zero-length outgoing half of the dissolve.
            "skipped": 1,
            "resolved": 4,
            "unresolved": 1,
            "sources": 3,
            "unread_lines": 1,
        }
        assert out["set"] == {"created": 3, "updated": 0, "unchanged": 0, "removed": 0}

    def test_a_name_several_assets_share_is_reported_not_guessed(self):
        out = _run(_ctx())
        [mystery] = out["unresolved"]
        assert mystery["event"] == "006"
        assert mystery["reason"] == "reel 'MYSTERY' names 2 assets"

    def test_by_default_the_cut_starts_at_the_earliest_record_in(self):
        ctx = _ctx()
        _run(ctx)
        edges = {e["targetAssetId"]: e["metadata"] for e in ctx.assets.sets[0]["edges"]}
        # The black leader at 00:59:58:00 is the cut's first frame.
        assert edges["clip-a"]["events"][0]["recordRange"] == {"startMs": 2000, "endMs": 7000}

    def test_each_scope_is_looked_up_once_for_every_name_in_the_list(self):
        ctx = _ctx()
        _run(ctx)
        assert [scope for scope, _ in ctx.assets.lookups] == ["clip-name", "filename", "reel"]
        reels = dict(ctx.assets.lookups)["reel"]
        assert reels == ["A001C003", "B002C001", "MYSTERY", "R3"]

    def test_a_dry_run_writes_nothing(self):
        ctx = _ctx(config={"write_mode": "dry_run"})
        out = _run(ctx)
        assert ctx.assets.sets == []
        assert out["set"] is None and out["summary"]["sources"] == 3

    def test_a_run_form_field_left_alone_falls_back_to_its_default(self):
        # The run form leaves an optional field it was not given as its reference.
        ctx = _ctx(
            config={
                "frame_rate": "{{nodes.manual_trigger.output.params.frameRate}}",
                "record_start": "{{nodes.manual_trigger.output.params.recordStart}}",
                "write_mode": "  ",
            }
        )
        out = _run(ctx)
        assert (out["frame_rate"], out["write_mode"]) == ("24", "write")
        edges = {e["targetAssetId"]: e["metadata"] for e in ctx.assets.sets[0]["edges"]}
        assert edges["clip-a"]["events"][0]["recordRange"] == {"startMs": 2000, "endMs": 7000}

    def test_a_numeric_frame_rate_is_read_not_defaulted(self):
        out = _run(_ctx(config={"frame_rate": 25, "record_start": "01:00:00:00"}))
        assert out["frame_rate"] == "25"
        with pytest.raises(EdlParseError, match="not one of"):
            _run(_ctx(config={"frame_rate": 23.98}))

    def test_without_an_edl_the_step_fails_with_the_remedy(self):
        ctx = _ctx()
        ctx.config.pop("edl_asset_id")
        with pytest.raises(h.MissingEdlError, match="set edl_asset_id"):
            _run(ctx)

    def test_text_that_is_not_an_edl_is_refused(self):
        with pytest.raises(EdlParseError, match="no events"):
            _run(_ctx(body=b"Dear diary,\nnothing here."))

    def test_the_cut_is_never_its_own_source(self):
        ctx = _ctx(subjects=("clip-a",))
        out = _run(ctx)
        assert "clip-a" not in {e["targetAssetId"] for e in ctx.assets.sets[0]["edges"]}
        assert out["summary"]["unresolved"] == 3


from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


class TestOutputContract:
    def test_a_write(self):
        assert_output_matches_manifest(_run(_ctx()), _MANIFEST, label="write")

    def test_a_dry_run(self):
        # A dry run writes nothing, so there is no change to report: `set` is null.
        assert_output_matches_manifest(
            _run(_ctx(config={"write_mode": "dry_run"})),
            _MANIFEST,
            label="dry run",
            absent_ok=["set.created", "set.updated", "set.unchanged", "set.removed"],
        )
