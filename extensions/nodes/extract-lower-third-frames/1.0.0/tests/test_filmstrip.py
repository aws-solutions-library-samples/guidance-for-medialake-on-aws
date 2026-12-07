"""1.4.0 and 1.5.0: frames chosen from a captured filmstrip, the cap strategy, the range.

The filmstrip is the shape ``append-window-filmstrip`` 1.0.0 registers on a live hour: an
``index`` VTT whose cues name ``scrub/{t_ms:08d}.jpg`` and a ``frames.ocr`` prefix holding
the lower-third crop of every frame under the same name. S3 and the Asset Service are
fakes; ffmpeg is made to fail loudly, because filmstrip mode must never decode.
"""

from __future__ import annotations

import io
import json
import logging
import pathlib
from typing import Any

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput, NodePermanentError

ASSET = "01a1431f51d3_d078d073925a"
REP = "rep-filmstrip-0123456789abcdef0123"
BASE = f"s3://derived/tenant/t-1/assets/{ASSET}/representations/{REP}/"
INDEX_URI = f"{BASE}thumbnails-0123456789abcdef.vtt"
MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")


def _vtt(times: list[float], interval: float = 2.0) -> str:
    lines = ["WEBVTT", ""]
    for i, t in enumerate(times):
        ms = round(t * 1000)
        end = ms + round(interval * 1000)
        lines += [
            str(i + 1),
            f"{_ts(ms)} --> {_ts(end)}",
            f"scrub/{ms:08d}.jpg",
            "",
        ]
    return "\n".join(lines) + "\n"


def _ts(ms: int) -> str:
    return (
        f"{ms // 3_600_000:02d}:{(ms // 60_000) % 60:02d}:{(ms // 1000) % 60:02d}.{ms % 1000:03d}"
    )


class _S3Client:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.reads: list[str] = []

    def get_object(self, Bucket: str, Key: str, **_kw: Any):  # noqa: N803
        uri = f"s3://{Bucket}/{Key}"
        self.reads.append(uri)
        return {"Body": io.BytesIO(self.objects[uri])}


class _S3:
    def __init__(self, client: _S3Client) -> None:
        self.client = client


class _Assets:
    def __init__(self, reps: list[dict[str, Any]]) -> None:
        self.reps = reps

    def list_representations(self, asset_id: str) -> list[dict[str, Any]]:
        assert asset_id == ASSET
        return self.reps

    def resolve_subject(self, *_a: Any, **_k: Any):
        raise AssertionError("filmstrip mode must not resolve the subject's bytes")


def _filmstrip_rep(**overrides: Any) -> dict[str, Any]:
    rep = {
        "representationId": REP,
        "purposes": ["still/filmstrip"],
        "version": 7,
        "components": [
            {"role": "index", "locations": [{"uri": INDEX_URI, "origin": "managed"}]},
            {"role": "frames", "locations": [{"uri": f"{BASE}scrub/", "origin": "managed"}]},
            {"role": "frames.ocr", "locations": [{"uri": f"{BASE}ocr/", "origin": "managed"}]},
        ],
    }
    rep.update(overrides)
    return rep


@pytest.fixture(autouse=True)
def _no_ffmpeg(monkeypatch):
    def _boom(*_a: Any, **_k: Any):
        raise AssertionError("filmstrip mode must not run ffmpeg")

    monkeypatch.setattr(h, "_load_ffmpeg_exe", _boom)
    monkeypatch.setattr(h, "_run_ffmpeg", _boom)
    monkeypatch.setattr(h, "S3RangeProxy", _boom)


def _run(
    config: dict[str, Any],
    segments: list[dict[str, Any]],
    *,
    times: list[float] | None = None,
    reps: list[dict[str, Any]] | None = None,
):
    objects = {INDEX_URI: _vtt(times if times is not None else []).encode()}
    client = _S3Client(objects)
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="extract-lower-third-frames",
        instance_id="n_frames",
        version="1.0.0",
        config={"asset_id": ASSET, "frameSource": "filmstrip", **config},
        s3=_S3(client),
        logger=logging.getLogger("extract-lower-third-frames-test"),
    )
    ctx.subject = None  # an optional subject the middleware could not resolve
    ctx.assets = _Assets([_filmstrip_rep()] if reps is None else reps)
    out = h.handler.__wrapped__(ctx, NodeInput(data={"segments": segments}))
    absent = [] if out.data["frames"] else ["frames[].time", "frames[].speaker_id",
                                           "frames[].frameUri", "frames[].targetTime"]  # fmt: skip
    assert_output_matches_manifest(out.data, MANIFEST, absent_ok=absent)
    return out.data, client


def _otio(start: float, duration: float, speaker: str) -> dict[str, Any]:
    """A segment as load-output 1.4.0 writes it (rate 1, seconds)."""
    return {
        "timeRange": {
            "start_time": {"value": start, "rate": 1},
            "duration": {"value": duration, "rate": 1},
        },
        "payload": {"speaker": speaker, "label": "..."},
    }


#: The VoD mapping the live hour pipeline copies.
OTIO = {"startField": "timeRange.start_time.value", "speakerField": "payload.speaker"}
EVERY_2S = [float(t) for t in range(0, 120, 2)]


# ---------------------------------------------------------------------------
# nearest_turn
# ---------------------------------------------------------------------------


class TestNearestTurn:
    def test_each_target_takes_the_nearest_captured_frame(self):
        segments = [_otio(0, 30, "w01_spk_0"), _otio(30, 30, "w01_spk_1")]
        data, client = _run({**OTIO, "offsetsSeconds": [3, 7, 12]}, segments, times=EVERY_2S)

        assert data["frame_source"] == "filmstrip"
        assert data["frame_selection"] == "nearest_turn"
        assert data["source_uri"] == INDEX_URI
        assert client.reads == [INDEX_URI]
        # Targets 3, 7, 12, 33, 37, 42 -> frames 2|4, 6|8, 12, 32|34, 36|38, 42 (ties go left).
        assert [(f["time"], f["targetTime"]) for f in data["frames"]] == [
            (2.0, 3.0), (6.0, 7.0), (12.0, 12.0), (32.0, 33.0), (36.0, 37.0), (42.0, 42.0)
        ]  # fmt: skip
        assert [f["speaker_id"] for f in data["frames"]] == ["w01_spk_0"] * 3 + ["w01_spk_1"] * 3

    def test_frame_uri_is_the_managed_ocr_crop_used_in_place(self):
        data, _ = _run({**OTIO, "offsetsSeconds": [12]}, [_otio(0, 30, "a")], times=EVERY_2S)
        assert data["frames"][0]["frameUri"] == f"{BASE}ocr/00012000.jpg"

    def test_another_frames_component_can_be_named(self):
        data, _ = _run(
            {**OTIO, "offsetsSeconds": [12], "filmstripComponentRole": "frames"},
            [_otio(0, 30, "a")],
            times=EVERY_2S,
        )
        assert data["frames"][0]["frameUri"] == f"{BASE}scrub/00012000.jpg"

    def test_a_target_beyond_the_tolerance_is_dropped(self):
        # A window that never ran: no frames between 10 s and 20 s.
        times = [0.0, 2.0, 4.0, 6.0, 8.0, 20.0, 22.0]
        data, _ = _run(
            {**OTIO, "offsetsSeconds": [3, 7, 12, 15], "filmstripToleranceSeconds": 1.5},
            [_otio(0, 60, "a")],
            times=times,
        )
        assert [f["targetTime"] for f in data["frames"]] == [3.0, 7.0]
        assert data["target_count"] == 4
        assert data["dropped_no_frame"] == 2

    def test_two_targets_on_the_same_frame_for_one_speaker_keep_one(self):
        # Offsets 3 and 3.4 both land on the frame at 4 s (tolerance 1.5).
        times = [0.0, 4.0, 8.0]
        data, _ = _run({**OTIO, "offsetsSeconds": [3.4, 3]}, [_otio(0, 60, "a")], times=times)
        assert [f["time"] for f in data["frames"]] == [4.0]
        assert data["target_count"] == 2 and data["dropped_no_frame"] == 0

    def test_the_same_frame_for_two_speakers_is_kept_for_each(self):
        # A 1 s turn's midpoint (0.5 s) and the next turn's offset (2 s) share one frame.
        segments = [_otio(0, 1, "a"), _otio(1, 60, "b")]
        data, _ = _run({**OTIO, "offsetsSeconds": [1]}, segments, times=[2.0])
        assert [(f["time"], f["speaker_id"]) for f in data["frames"]] == [(2.0, "a"), (2.0, "b")]


# ---------------------------------------------------------------------------
# every / every_nth / every_seconds
# ---------------------------------------------------------------------------


class TestDirectSelections:
    SEGMENTS = [_otio(0, 20, "a"), _otio(30, 20, "b")]  # silence 20-30 s, nothing after 50 s

    def test_every_frame_takes_the_covering_segments_speaker(self):
        data, _ = _run({**OTIO, "frameSelection": "every"}, self.SEGMENTS, times=EVERY_2S[:30])
        speakers = {f["time"]: f["speaker_id"] for f in data["frames"]}
        assert speakers[0.0] == "a" and speakers[18.0] == "a"
        assert speakers[30.0] == "b" and speakers[48.0] == "b"
        # 20-28 s: no segment covers them and no turn starts within 1.5 s.
        assert 22.0 not in speakers
        assert data["dropped_no_speaker"] == 5 + 5  # 20..28 and 50..58
        assert all(f["targetTime"] == f["time"] for f in data["frames"])

    def test_a_frame_with_no_segment_takes_a_turn_starting_within_the_tolerance(self):
        data, _ = _run(
            {**OTIO, "frameSelection": "every", "filmstripToleranceSeconds": 2.5},
            self.SEGMENTS,
            times=[28.0],
        )
        assert [(f["time"], f["speaker_id"]) for f in data["frames"]] == [(28.0, "b")]

    def test_every_nth(self):
        data, _ = _run(
            {**OTIO, "frameSelection": "every_nth", "selectionEveryN": 5},
            [_otio(0, 200, "a")],
            times=EVERY_2S,
        )
        assert [f["time"] for f in data["frames"]] == [0.0, 10.0, 20.0, 30.0, 40.0, 50.0,
                                                       60.0, 70.0, 80.0, 90.0, 100.0, 110.0]  # fmt: skip

    def test_every_seconds_takes_the_first_frame_at_or_after_each_multiple(self):
        times = [1.0, 3.0, 9.0, 31.0, 33.0, 41.0]
        data, _ = _run(
            {**OTIO, "frameSelection": "every_seconds", "selectionEverySeconds": 10},
            [_otio(0, 200, "a")],
            times=times,
        )
        # 0 -> 1, 10 -> 31, 20 -> 31 (same frame, once), 30 -> 31, 40 -> 41.
        assert [f["time"] for f in data["frames"]] == [1.0, 31.0, 41.0]

    def test_flat_segments_with_an_end_assign_speakers(self):
        segments = [
            {"start": 0.0, "end": 10.0, "speaker_id": "x"},
            {"start": 10.0, "end": 20.0, "speaker_id": "y"},
        ]
        data, _ = _run({"frameSelection": "every"}, segments, times=[4.0, 14.0])
        assert [f["speaker_id"] for f in data["frames"]] == ["x", "y"]


# ---------------------------------------------------------------------------
# The cap
# ---------------------------------------------------------------------------


class TestCap:
    def _targets(self, n: int) -> list[dict[str, Any]]:
        return [{"time": float(i), "speaker_id": "a"} for i in range(n)]

    def test_even_uses_the_index_formula(self):
        kept = h.cap_targets(self._targets(10), 4, "even")
        assert [t["time"] for t in kept] == [0.0, 3.0, 6.0, 9.0]  # round(i*9/3)

    def test_even_keeps_everything_when_n_is_at_most_m(self):
        assert h.cap_targets(self._targets(3), 3, "even") == self._targets(3)
        assert h.cap_targets(self._targets(2), 5, "even") == self._targets(2)

    def test_even_with_one_frame_keeps_the_first(self):
        assert h.cap_targets(self._targets(7), 1, "even") == [self._targets(7)[0]]

    def test_first_truncates(self):
        assert h.cap_targets(self._targets(10), 3, "first") == self._targets(3)

    def test_even_spreads_filmstrip_frames_over_the_hour(self):
        data, _ = _run(
            {**OTIO, "frameSelection": "every", "capStrategy": "even", "maxFrames": 3},
            [_otio(0, 200, "a")],
            times=EVERY_2S,
        )
        # Indices round(i * 59 / 2): 0, 30, 59.
        assert [f["time"] for f in data["frames"]] == [0.0, 60.0, 118.0]
        assert data["target_count"] == 60 and data["capped_count"] == 57

    def test_decode_mode_even_cap_spreads_the_grabs(self, monkeypatch):
        """Decode mode honours capStrategy too; 'first' (the default) stays 1.3.0."""
        calls: list[float] = []

        def _fake_extract(_url, time_seconds, _vf, dst_path):
            calls.append(time_seconds)
            with open(dst_path, "wb") as fh:
                fh.write(b"\xff\xd8")
            return True

        class _Proxy:
            def __init__(self, *_a):
                pass

            def __enter__(self):
                return "http://127.0.0.1:1/source"

            def __exit__(self, *_a):
                return None

        monkeypatch.setattr(h, "_extract_one_frame", _fake_extract)
        monkeypatch.setattr(h, "S3RangeProxy", _Proxy)
        segments = [{"start": i * 30.0, "speaker_id": f"s{i}"} for i in range(10)]
        ctx = NodeContext(
            pipeline_id="p-1",
            execution_id="e-1",
            correlation_id="c-1",
            tenant_id="t-1",
            node_id="extract-lower-third-frames",
            instance_id="n_frames",
            version="1.0.0",
            config={
                "asset_id": ASSET,
                "source_uri": "s3://src/o.mp4",
                "offsetsSeconds": [3],
                "maxFrames": 4,
                "capStrategy": "even",
                "concurrency": 1,
            },
            s3=type(
                "S3",
                (),
                {
                    "client": object(),
                    "node_artifact_uri": lambda self, i, n: f"s3://data/{i}/{n}",
                    "put_bytes": lambda self, *a: None,
                },
            )(),
            logger=logging.getLogger("t"),
        )
        out = h.handler.__wrapped__(ctx, NodeInput(data={"segments": segments}))
        assert calls == [3.0, 93.0, 183.0, 273.0]
        assert out.data["frame_source"] == "decode"
        assert out.data["target_count"] == 10 and out.data["capped_count"] == 6
        assert_output_matches_manifest(out.data, MANIFEST, absent_ok=["frames[].targetTime"])


# ---------------------------------------------------------------------------
# No filmstrip, validation, manifest
# ---------------------------------------------------------------------------


class TestNoFilmstrip:
    def test_no_representation_emits_no_frames(self):
        data, client = _run({**OTIO}, [_otio(0, 30, "a")], reps=[])
        assert data["frames"] == [] and data["frame_count"] == 0
        assert data["source_uri"] is None and client.reads == []

    def test_a_filmstrip_without_the_ocr_component_emits_no_frames(self):
        rep = _filmstrip_rep()
        rep["components"] = rep["components"][:2]
        data, _ = _run({**OTIO}, [_otio(0, 30, "a")], reps=[rep], times=EVERY_2S)
        assert data["frames"] == []

    def test_a_named_representation_that_is_absent_emits_no_frames(self):
        data, _ = _run(
            {**OTIO, "filmstripRepresentationId": "rep-other"}, [_otio(0, 30, "a")], times=EVERY_2S
        )
        assert data["frames"] == []

    def test_a_named_representation_is_read_over_another_filmstrip(self):
        other = _filmstrip_rep(representationId="rep-vod-filmstrip")
        other["components"] = []
        data, _ = _run(
            {**OTIO, "filmstripRepresentationId": REP, "offsetsSeconds": [12]},
            [_otio(0, 30, "a")],
            reps=[other, _filmstrip_rep()],
            times=EVERY_2S,
        )
        assert data["frame_count"] == 1


class TestValidation:
    @pytest.mark.parametrize(
        "overrides",
        [
            {"frameSource": "vtt"},
            {"frameSelection": "random"},
            {"capStrategy": "middle"},
            {"filmstripToleranceSeconds": 0},
            {"filmstripToleranceSeconds": 11},
            {"selectionEveryN": 0},
            {"selectionEveryN": 2.5},
            {"selectionEverySeconds": 601},
        ],
    )
    def test_refused(self, overrides):
        with pytest.raises(NodePermanentError):
            _run({**OTIO, **overrides}, [_otio(0, 30, "a")], times=EVERY_2S)

    def test_decode_mode_refuses_a_direct_selection(self):
        ctx = NodeContext(
            pipeline_id="p-1",
            execution_id="e-1",
            correlation_id="c-1",
            tenant_id="t-1",
            node_id="extract-lower-third-frames",
            instance_id="n_frames",
            version="1.0.0",
            config={"asset_id": ASSET, "frameSelection": "every"},
        )
        with pytest.raises(NodePermanentError, match="filmstrip"):
            h.handler.__wrapped__(ctx, NodeInput(data={"segments": []}))


class TestManifest:
    def test_the_subject_is_optional(self):
        assert MANIFEST["version"] == "1.0.0"
        assert MANIFEST["consumes"]["subject"] == "optional"
        assert tuple(MANIFEST["consumes"]["accepts"]) == h.DEFAULT_SOURCE_ACCEPTS

    def test_new_parameters_and_their_defaults(self):
        params = {p["name"]: p for p in MANIFEST["parameters"]}
        assert params["frameSource"]["default"] == "decode"
        assert params["filmstripRepresentationId"]["default"] == ""
        assert params["filmstripComponentRole"]["default"] == "frames.ocr"
        assert params["filmstripToleranceSeconds"]["default"] == 1.5
        assert (
            params["filmstripToleranceSeconds"]["min"],
            params["filmstripToleranceSeconds"]["max"],
        ) == (0.1, 10.0)
        assert params["frameSelection"]["default"] == "nearest_turn"
        assert [o["value"] for o in params["frameSelection"]["options"]] == list(h.FRAME_SELECTIONS)
        assert params["selectionEveryN"]["default"] == 5
        assert params["selectionEverySeconds"]["default"] == 10
        assert params["capStrategy"]["default"] == "first"


def test_vtt_parsing_reads_hour_long_timestamps_and_skips_headers():
    text = "WEBVTT\n\nNOTE hi\n\n1\n00:59:58.000 --> 01:00:00.000\nscrub/03598000.jpg\n\n"
    assert h.parse_vtt_cues(text) == [(3598.0, "scrub/03598000.jpg")]


# ---------------------------------------------------------------------------
# 1.5.0: a range and a cap per window
# ---------------------------------------------------------------------------


class TestRangeAndWindowCap:
    def test_only_targets_inside_the_range_are_read(self):
        segments = [_otio(0, 30, "a"), _otio(30, 30, "b"), _otio(60, 60, "c")]
        data, _ = _run(
            {**OTIO, "offsetsSeconds": [3], "fromMs": 30_000, "toMs": 60_000},
            segments,
            times=EVERY_2S,
        )
        assert [f["speaker_id"] for f in data["frames"]] == ["b"]
        assert data["target_count"] == 3
        assert data["out_of_range_count"] == 2
        assert data["capped_count"] == 0

    def test_an_open_end_reads_to_the_last_frame(self):
        segments = [_otio(0, 30, "a"), _otio(30, 30, "b")]
        data, _ = _run(
            {**OTIO, "offsetsSeconds": [3], "fromMs": "30000", "toMs": ""},
            segments,
            times=EVERY_2S,
        )
        assert [f["speaker_id"] for f in data["frames"]] == ["b"]

    def test_the_cap_applies_per_window(self):
        data, _ = _run(
            {
                **OTIO,
                "frameSelection": "every",
                "maxFramesPerWindow": 3,
                "capStrategy": "even",
            },
            [_otio(0, 120, "a")],
            times=EVERY_2S,
        )
        # Two 60 s windows of 30 frames each; even keeps indices 0, round(14.5) = 14 and 29.
        assert [f["time"] for f in data["frames"]] == [0.0, 28.0, 58.0, 60.0, 88.0, 118.0]
        assert data["capped_count"] == 54

    def test_max_frames_still_bounds_the_run(self):
        data, _ = _run(
            {**OTIO, "frameSelection": "every", "maxFramesPerWindow": 10, "maxFrames": 4},
            [_otio(0, 120, "a")],
            times=EVERY_2S,
        )
        assert len(data["frames"]) == 4

    @pytest.mark.parametrize(
        "overrides",
        [
            {"fromMs": "{{nodes.prepare.output.from_ms}}"},
            {"fromMs": -1},
            {"fromMs": 60_000, "toMs": 30_000},
            {"maxFramesPerWindow": 1.5},
            {"windowSeconds": 0},
        ],
    )
    def test_bad_range_settings_are_permanent(self, overrides):
        with pytest.raises(NodePermanentError):
            _run({**OTIO, **overrides}, [_otio(0, 30, "a")], times=EVERY_2S)

    def test_the_range_helpers(self):
        targets = [{"time": float(t), "speaker_id": "a"} for t in range(0, 180, 10)]
        assert [t["time"] for t in h.range_targets(targets, 30.0, 60.0)] == [30.0, 40.0, 50.0]
        assert h.range_targets(targets, None, None) == targets
        kept = h.cap_per_window(targets, 2, 60.0, "first")
        assert [t["time"] for t in kept] == [0.0, 10.0, 60.0, 70.0, 120.0, 130.0]
        assert h.cap_per_window(targets, 0, 60.0, "first") == targets

    def test_the_new_settings_default_to_off(self):
        params = {p["name"]: p for p in MANIFEST["parameters"]}
        assert params["fromMs"]["default"] == "" and params["toMs"]["default"] == ""
        assert params["maxFramesPerWindow"]["default"] == 0
        assert params["windowSeconds"]["default"] == 60
