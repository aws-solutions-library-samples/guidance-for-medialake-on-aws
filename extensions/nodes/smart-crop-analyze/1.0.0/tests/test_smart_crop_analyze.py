"""smart-crop-analyze 1.0.0: centre track → draft crop plans."""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from analysis import box_for_centre, derive_spans, parse_centre_items, spans_to_items
from handler import _ratios, handler, normalize_ratio
from inference_capture import (
    AnalysisJobFailed,
    TrackLost,
    build_analysis_job,
    capture_track,
)
from medialake_node_core.output_contract import assert_output_matches_manifest
from node_middleware import NodeContext, NodeInput, NodePermanentError

_MANIFEST = json.loads(
    (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text(encoding="utf-8")
)


def _item(pts: int, x: int, y: int = 5000) -> dict[str, Any]:
    return {
        "pts": pts,
        "metadata": {
            "smartCropping": {
                "crop": {"centerPoint": {"scale": 10000, "xPosition": x, "yPosition": y}}
            }
        },
    }


def _track(duration_ms: int, x_at) -> list[dict[str, Any]]:
    return [_item(t, x_at(t)) for t in range(0, duration_ms + 1, 40)]


# ---------------------------------------------------------------------------
# analysis
# ---------------------------------------------------------------------------


class TestAnalysis:
    def test_parse_scales_sorts_and_dedupes(self) -> None:
        points = parse_centre_items([_item(80, 3000), _item(0, 2000), _item(80, 3500), {"pts": 1}])
        assert [(p.t_ms, p.x) for p in points] == [(0, 0.2), (80, 0.35)]

    def test_shots_make_one_span_each_at_the_median(self) -> None:
        points = parse_centre_items(_track(6000, lambda t: 2000 if t < 3000 else 8000))
        spans = derive_spans(points, start_ms=0, end_ms=6000, cuts_ms=[3000, 9000])
        assert [(s.start_ms, s.end_ms) for s in spans] == [(0, 3000), (3000, 6000)]
        assert [round(s.x, 2) for s in spans] == [0.2, 0.8]
        assert all(s.confidence == 1.0 for s in spans)

    def test_without_shots_similar_windows_merge(self) -> None:
        points = parse_centre_items(_track(8000, lambda t: 5000 if t < 6000 else 9000))
        spans = derive_spans(points, start_ms=0, end_ms=8000)
        assert [(s.start_ms, s.end_ms) for s in spans] == [(0, 6000), (6000, 8000)]

    def test_a_median_ignores_a_brief_jump(self) -> None:
        points = parse_centre_items(_track(2000, lambda t: 9000 if 400 <= t < 600 else 3000))
        (span,) = derive_spans(points, start_ms=0, end_ms=2000, cuts_ms=[])
        assert round(span.x, 2) == 0.3

    def test_box_is_centred_and_clamped(self) -> None:
        r = Fraction(9, 16)
        assert box_for_centre(0.5, 0.5, ratio=r, source_width=1920, source_height=1080) == {
            "x": 656,
            "y": 0,
            "width": 606,
            "height": 1080,
        }
        assert box_for_centre(0.0, 0.5, ratio=r, source_width=1920, source_height=1080)["x"] == 0
        right = box_for_centre(1.0, 0.5, ratio=r, source_width=1920, source_height=1080)
        assert right["x"] + right["width"] <= 1920

    def test_items_are_contiguous_inference_spans(self) -> None:
        points = parse_centre_items(_track(4000, lambda t: 5000))
        spans = derive_spans(points, start_ms=0, end_ms=4000, cuts_ms=[1500])
        items = spans_to_items(spans, ratio=Fraction(1, 1), source_width=1920, source_height=1080)
        starts = [i["timeRange"]["start_time"]["value"] for i in items]
        durations = [i["timeRange"]["duration"]["value"] for i in items]
        assert starts == [0, 1500] and starts[1] == starts[0] + durations[0]
        assert items[0]["payload"]["cropSource"] == "inference"
        assert items[0]["payload"]["cropWidth"] == 1080

    def test_no_centres_is_an_error(self) -> None:
        with pytest.raises(ValueError, match="no region"):
            derive_spans([], start_ms=0, end_ms=10)


# ---------------------------------------------------------------------------
# ratios
# ---------------------------------------------------------------------------


class TestRatios:
    def test_presets_in_any_spelling(self) -> None:
        assert normalize_ratio("18:32") == ("9x16", Fraction(9, 16))
        assert normalize_ratio("2:2") == ("1x1", Fraction(1, 1))

    @pytest.mark.parametrize("raw", ["16:9", "21:9", "abc", "5:7"])
    def test_landscape_and_bad_are_refused(self, raw: str) -> None:
        with pytest.raises(ValueError):
            normalize_ratio(raw)

    def test_list_merges_without_duplicates(self) -> None:
        keys = [k for k, _ in _ratios({"aspect_ratios": ["9x16", "18:32", "1x1"]})]
        assert keys == ["9x16", "1x1"]
        assert [k for k, _ in _ratios({})] == ["9x16"]


# ---------------------------------------------------------------------------
# capture
# ---------------------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def _job(status: str, state: str | None) -> dict[str, Any]:
    job: dict[str, Any] = {"Job": {"Status": status}}
    if state:
        job["Job"]["ElementalInferenceConfiguration"] = {
            "Feeds": [
                {
                    "Arn": "arn:aws:elemental-inference:us-east-1:1:feed/abc",
                    "FeedManagementState": state,
                }
            ]
        }
    return job


def _clients(job_states: list[tuple[str, str | None]]):
    mc = MagicMock()
    mc.get_job.side_effect = [_job(s, f) for s, f in job_states]
    ei = MagicMock()
    ei.get_feed.return_value = {
        "dataEndpoints": ["https://x.elemental-inference-data.us-east-1.api.aws/"],
        "outputs": [{"name": "mediaconvertCropping", "outputConfig": {"cropping": {}}}],
    }
    return mc, ei


class TestMetadataWindow:
    """The read goes through ctx.http, signed for the data plane; throttling is ctx.http's."""

    def _http(self, status, payload=None, text=""):
        http = MagicMock()
        http.post.return_value = MagicMock(
            status_code=status, json=MagicMock(return_value=payload), text=text
        )
        return http

    def test_posts_the_window_signed_for_elemental_inference(self) -> None:
        from inference_capture import metadata_window

        http = self._http(200, {"items": [{"pts": 40}]})
        items = metadata_window(
            "x.elemental-inference-data.us-east-1.api.aws",
            "abc",
            "mediaconvertCropping",
            0,
            30_000,
            Fraction(25),
            http=http,
        )
        assert items == [{"pts": 40}]
        url = http.post.call_args.args[0]
        kwargs = http.post.call_args.kwargs
        assert (
            url
            == "https://x.elemental-inference-data.us-east-1.api.aws/v1/feed/abc/input/0/metadata"
        )
        assert kwargs["sign"] == "elemental-inference"
        assert kwargs["json"]["timeSpecification"]["ptsBased"] == {
            "startPts": 0,
            "endPts": 30_000,
            "timescale": 1000,
        }

    def test_not_yet_available_is_none(self) -> None:
        from inference_capture import metadata_window

        assert metadata_window("e", "f", "o", 0, 1, Fraction(25), http=self._http(404)) is None

    def test_another_error_status_is_raised_with_its_body(self) -> None:
        from inference_capture import metadata_window

        with pytest.raises(RuntimeError, match=r"\(400\): bad window"):
            metadata_window(
                "e", "f", "o", 0, 1, Fraction(25), http=self._http(400, text="bad window")
            )

    def test_a_throttling_error_from_ctx_http_propagates_unchanged(self) -> None:
        """Regression (test deployment): the node failed on its first 429. ctx.http now retries it and
        raises ThrottlingError when it persists, which the middleware classifies as
        NodeThrottledError; the node must not swallow or re-wrap it."""
        from inference_capture import metadata_window
        from medialake_node_core.errors import NodeThrottledError, classify_error
        from medialake_node_core.http_client import ThrottlingError

        http = MagicMock()
        http.post.side_effect = ThrottlingError("throttled")
        with pytest.raises(ThrottlingError) as raised:
            metadata_window("e", "f", "o", 0, 1, Fraction(25), http=http)
        assert classify_error(raised.value)[0] is NodeThrottledError


class TestCapture:
    def test_reads_until_covered_and_stable(self) -> None:
        mc, ei = _clients([("PROGRESSING", "ASSOCIATED")] * 4)
        full = _track(10_000, lambda t: 5000)
        reads = iter([None, full[:100], full, full])
        clock = _Clock()

        def read(endpoint, feed_id, name, a, b, rate, *, http):
            assert (feed_id, name) == ("abc", "mediaconvertCropping")
            assert b - a <= 30_000
            return next(reads)

        track = capture_track(
            mediaconvert=mc,
            inference=ei,
            job_id="j",
            duration_ms=10_000,
            frame_rate=Fraction(25),
            http=MagicMock(),
            deadline=100,
            clock=clock,
            sleep=clock.sleep,
            read_window=read,
        )
        assert len(track.items) == len(full) and track.reads == 4
        ei.get_feed.assert_called_once_with(id="abc")

    def test_a_long_range_is_read_in_30s_windows(self) -> None:
        mc, ei = _clients([("PROGRESSING", "ASSOCIATED")] * 2)
        windows: list[tuple[int, int]] = []
        full = _track(70_000, lambda t: 5000)

        def read(endpoint, feed_id, name, a, b, rate, *, http):
            windows.append((a, b))
            return [i for i in full if a <= i["pts"] < b]

        clock = _Clock()
        capture_track(
            mediaconvert=mc,
            inference=ei,
            job_id="j",
            duration_ms=70_000,
            frame_rate=Fraction(25),
            http=MagicMock(),
            deadline=100,
            clock=clock,
            sleep=clock.sleep,
            read_window=read,
        )
        assert windows[:3] == [(0, 30_000), (30_000, 60_000), (60_000, 70_001)]

    def test_a_completed_job_accepts_its_last_covering_read(self) -> None:
        mc, ei = _clients([("PROGRESSING", "ASSOCIATED"), ("COMPLETE", "DELETED")])
        full = _track(5000, lambda t: 5000)
        clock = _Clock()
        track = capture_track(
            mediaconvert=mc,
            inference=ei,
            job_id="j",
            duration_ms=5000,
            frame_rate=Fraction(25),
            http=MagicMock(),
            deadline=100,
            clock=clock,
            sleep=clock.sleep,
            read_window=lambda *a, **k: full,
        )
        assert track.job_status == "COMPLETE"

    def test_a_job_that_ends_first_loses_the_track(self) -> None:
        mc, ei = _clients([("PROGRESSING", None), ("COMPLETE", "DELETED")])
        clock = _Clock()
        with pytest.raises(TrackLost):
            capture_track(
                mediaconvert=mc,
                inference=ei,
                job_id="j",
                duration_ms=5000,
                frame_rate=Fraction(25),
                http=MagicMock(),
                deadline=100,
                clock=clock,
                sleep=clock.sleep,
                read_window=lambda *a, **k: None,
            )

    def test_a_failed_job_is_reported(self) -> None:
        mc, ei = _clients([("ERROR", None)])
        clock = _Clock()
        with pytest.raises(AnalysisJobFailed):
            capture_track(
                mediaconvert=mc,
                inference=ei,
                job_id="j",
                duration_ms=5000,
                frame_rate=Fraction(25),
                http=MagicMock(),
                deadline=100,
                clock=clock,
                sleep=clock.sleep,
                read_window=lambda *a, **k: None,
            )

    def test_the_deadline_stops_waiting(self) -> None:
        mc, ei = _clients([("PROGRESSING", "ASSOCIATED")] * 200)
        clock = _Clock()
        with pytest.raises(TimeoutError):
            capture_track(
                mediaconvert=mc,
                inference=ei,
                job_id="j",
                duration_ms=5000,
                frame_rate=Fraction(25),
                http=MagicMock(),
                deadline=5,
                clock=clock,
                sleep=clock.sleep,
                read_window=lambda *a, **k: None,
            )

    def test_the_analysis_job_is_small_smart_crop_without_acceleration(self) -> None:
        req = build_analysis_job(
            source_uri="s3://b/k.mp4",
            role_arn="r",
            queue_arn="q",
            destination="s3://d/",
            clip={"StartTimecode": "00:00:01:00"},
            tags={},
            slow=False,
        )
        outputs = req["Settings"]["OutputGroups"][0]["Outputs"]
        assert [o["VideoDescription"]["ScalingBehavior"] for o in outputs] == ["SMART_CROP"]
        assert req["AccelerationSettings"] == {"Mode": "DISABLED"} and req["Queue"] == "q"
        assert req["Settings"]["Inputs"][0]["InputClippings"] == [{"StartTimecode": "00:00:01:00"}]
        slow = build_analysis_job(
            source_uri="s3://b/k.mp4",
            role_arn="r",
            queue_arn="",
            destination="s3://d/",
            clip=None,
            tags={},
            slow=True,
        )
        assert len(slow["Settings"]["OutputGroups"][0]["Outputs"]) == 2 and "Queue" not in slow


# ---------------------------------------------------------------------------
# handler
# ---------------------------------------------------------------------------


def _ctx(config: dict[str, Any]) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p1",
        execution_id="e1",
        instance_id="n_sca",
        correlation_id="c1",
        node_id="smart-crop-analyze",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        data_bucket="data",
        execution_prefix="executions/default/p1/e1/",
        logger=None,
        s3=None,
    )
    ctx.assets = MagicMock()
    ctx.assets.list_segments.return_value = [
        {"startMs": 0, "endMs": 3000},
        {"startMs": 3000, "endMs": 6000},
    ]
    ctx.http = MagicMock()
    return ctx


def _input(width: int = 1920, height: int = 1080) -> NodeInput:
    return NodeInput(
        data={
            "asset_id": "asset-42",
            "source_uri": "s3://ingest/clip.mp4",
            "technical": {
                "video": [{"width": width, "height": height, "frameRate": 25}],
                "general": {"duration_seconds": 6.0},
            },
        }
    )


_ENV = {
    "AWS_REGION": "us-east-1",
    "MEDIACONVERT_EXECUTION_ROLE_ARN": "arn:aws:iam::1:role/MediaConvert",
    "MEDIACONVERT_QUEUE_ARN": "arn:q",
}


class TestHandler:
    @patch("handler.capture_track")
    @patch("boto3.client")
    def test_one_job_drafts_every_requested_ratio(self, boto_client, capture) -> None:
        capture.return_value = MagicMock(
            items=_track(6000, lambda t: 2000 if t < 3000 else 8000), reads=3, feed_arn="arn:feed"
        )
        mc = MagicMock()
        mc.create_job.return_value = {"Job": {"Id": "job-1"}}
        boto_client.side_effect = lambda name, **k: mc if name == "mediaconvert" else MagicMock()
        with patch.dict("os.environ", _ENV):
            out = handler.__wrapped__(_ctx({"aspect_ratios": ["9x16", "1x1"]}), _input())
        mc.create_job.assert_called_once()
        lanes = out.data["lanes"]
        assert set(lanes) == {"9x16", "4x5", "3x4", "1x1", "2x3"}
        assert lanes["4x5"] == [] and len(lanes["9x16"]) == 2 and len(lanes["1x1"]) == 2
        first = lanes["9x16"]
        assert [i["timeRange"]["start_time"]["value"] for i in first] == [0, 3000]
        assert first[0]["payload"]["cropX"] < first[1]["payload"]["cropX"]
        assert first[0]["payload"]["cropSource"] == "inference"
        assert out.data["span_source"] == "shots"
        assert [d["namespace"] for d in out.data["drafts"]] == [
            "reframe.crop.9x16",
            "reframe.crop.1x1",
        ]
        assert_output_matches_manifest(out.data, _MANIFEST, handle="drafts")

    @patch("handler.capture_track")
    @patch("boto3.client")
    def test_a_lost_track_retries_once_with_a_slower_job(self, boto_client, capture) -> None:
        capture.side_effect = [
            TrackLost("ended"),
            MagicMock(items=_track(6000, lambda t: 5000), reads=2, feed_arn="arn:feed"),
        ]
        mc = MagicMock()
        mc.create_job.return_value = {"Job": {"Id": "job-1"}}
        boto_client.side_effect = lambda name, **k: mc if name == "mediaconvert" else MagicMock()
        with patch.dict("os.environ", _ENV):
            handler.__wrapped__(_ctx({}), _input())
        assert mc.create_job.call_count == 2
        second = mc.create_job.call_args_list[1].kwargs
        assert len(second["Settings"]["OutputGroups"][0]["Outputs"]) == 2

    def test_landscape_ratios_are_refused_before_anything_runs(self) -> None:
        with patch.dict("os.environ", _ENV), pytest.raises(NodePermanentError, match="landscape"):
            handler.__wrapped__(_ctx({"aspect_ratios": ["16x9"]}), _input())

    def test_unsupported_region_is_refused(self) -> None:
        env = {**_ENV, "AWS_REGION": "eu-central-1"}
        with patch.dict("os.environ", env), pytest.raises(NodePermanentError, match="eu-central-1"):
            handler.__wrapped__(_ctx({}), _input())

    def test_missing_media_facts_are_refused(self) -> None:
        bare = NodeInput(data={"asset_id": "a", "source_uri": "s3://ingest/x.mp4"})
        with (
            patch.dict("os.environ", _ENV),
            pytest.raises(NodePermanentError, match="source-media-info"),
        ):
            handler.__wrapped__(_ctx({}), bare)

    def test_a_long_range_is_refused(self) -> None:
        data = _input().data
        data["technical"]["general"]["duration_seconds"] = 3600
        with patch.dict("os.environ", _ENV), pytest.raises(NodePermanentError, match="moment"):
            handler.__wrapped__(_ctx({}), NodeInput(data=data))
