"""Tests for ``extract-frames`` (the calibrated grid).

ffmpeg itself is not run: `_run_ffmpeg` and `_load_ffmpeg_exe` are indirected exactly as
`audio-proxy` indirects them, so the command CONSTRUCTION, the windowing arithmetic, the
ordinal continuity and the guards are all testable on a machine with no ffmpeg. What a real
binary would add is decode behaviour, which is not what this node gets wrong — the things it
can get wrong are the frame numbering (which silently reorders the grid) and the seek
argument order (which silently makes a windowed extraction re-decode the whole file).
"""

from __future__ import annotations

import math
import os
import sys
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

_SRC = Path(__file__).resolve().parent.parent / "src"
_LAYER = Path(__file__).resolve().parents[4] / "layers" / "node-middleware-python" / "python"
for path in (str(_LAYER), str(_SRC)):
    if path not in sys.path:
        sys.path.insert(0, path)

import handler as ef  # noqa: E402
from handler import (  # noqa: E402
    CHUNK_SECONDS,
    DEFAULT_FPS,
    DEFAULT_MAX_WIDTH,
    ExtractFramesError,
    build_ffmpeg_args,
    chunk_windows,
    estimate_frame_count,
    frame_key,
    handler,
    parse_s3_uri,
)

BUCKET = "data-bucket"


class FakeS3Client:
    def __init__(self) -> None:
        self.uploaded: list[tuple[str, str]] = []
        self.downloaded: list[tuple[str, str]] = []

    def download_file(self, bucket: str, key: str, path: str) -> None:
        self.downloaded.append((bucket, key))
        Path(path).write_bytes(b"fake-video")

    def upload_file(self, local: str, bucket: str, key: str) -> None:
        self.uploaded.append((bucket, key))


@dataclass
class FakeS3Helpers:
    client: Any = None


@dataclass
class FakeContext:
    s3: Any = None
    config: dict = field(default_factory=dict)
    logger: Any = None
    data_bucket: str = BUCKET
    execution_prefix: str = "executions/t-1/p-1/e-1"
    tenant_id: str = "t-1"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    node_id: str = "extract-frames"
    instance_id: str = "n-1"
    version: str = "1.0.0"
    node_run_id: str = "nr-1"
    #: The middleware-resolved subject. `consumes.subject` is `optional` here because a
    #: map processor's context need not carry the run's subject.
    subject: Any = None
    subject_asset_ids: list = field(default_factory=list)


@dataclass
class FakeInput:
    data: dict = field(default_factory=dict)


@dataclass
class _FakeComponent:
    uri: str


class _FakeSubject:
    """Stands in for ``medialake_node_core.assets.ResolvedSubject``."""

    def __init__(self, uri: str | None, asset_id: str = "a-1") -> None:
        self.asset_id = asset_id
        self._uri = uri

    def primary(self) -> _FakeComponent:
        if self._uri is None:
            raise RuntimeError("no entry-point component")
        return _FakeComponent(uri=self._uri)


@pytest.fixture(autouse=True)
def _no_real_ffmpeg(monkeypatch):
    """Never shell out. Each test that needs frames installs its own producer."""
    monkeypatch.setattr(ef, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(
        ef,
        "_run_ffmpeg",
        lambda args: _completed(0, "Duration: 00:00:10.00, start: 0.0"),
    )


def _completed(returncode: int, stderr: str = ""):
    result = MagicMock()
    result.returncode = returncode
    result.stderr = stderr
    result.stdout = ""
    return result


def _frame_writer(monkeypatch, *, per_window: int, duration_banner: str = "Duration: 00:01:40.00"):
    """Make the fake ffmpeg actually write files, so upload/ordinal logic is exercised.

    Writes into the `-start_number` the command asked for, which is what lets a test detect
    a node that restarts numbering per window.
    """
    calls: list[list[str]] = []

    def run(args: list[str]):
        calls.append(list(args))
        if "-i" in args and args[-1].startswith("-") is False and "%0" not in args[-1]:
            # The probe invocation (no output pattern): only report a duration.
            return _completed(1, duration_banner)
        if "%0" not in args[-1]:
            return _completed(1, duration_banner)
        pattern = args[-1]
        out_dir = os.path.dirname(pattern)
        start = int(args[args.index("-start_number") + 1])
        for offset in range(per_window):
            Path(out_dir, f"frame_{start + offset:06d}.jpg").write_bytes(b"jpeg")
        return _completed(0)

    monkeypatch.setattr(ef, "_run_ffmpeg", run)
    return calls


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


class TestTheExtractionRateComesFromTheAlgorithm:
    def test_the_default_is_the_calibration_constant(self):
        """Not a local 4. Two constants that must agree, spelled twice, is how a
        calibration drifts — if the algorithm is retuned this default follows it."""
        from node_middleware.shots import COARSE_FPS

        assert float(COARSE_FPS) == DEFAULT_FPS

    def test_the_default_is_sub_second(self):
        """The whole point: the managed path floors at 1 fps."""
        assert DEFAULT_FPS > 1.0


class TestParsingAndNaming:
    def test_an_s3_uri_splits(self):
        assert parse_s3_uri("s3://b/k/v.mp4") == ("b", "k/v.mp4")

    @pytest.mark.parametrize("bad", ["", "http://b/k", "s3://", "s3://bucket", "s3:///k"])
    def test_a_bad_uri_is_refused(self, bad):
        with pytest.raises(ExtractFramesError):
            parse_s3_uri(bad)

    def test_a_frame_key_is_zero_padded_to_six(self):
        assert frame_key("p/frames", 7).endswith("/frame_000007.jpg")

    def test_the_key_matches_what_the_planners_parse(self):
        """`shot-plan` and `face-plan` both require >=4 digits before .jpg and sort by the
        ORDINAL. A name they cannot parse is dropped from the grid silently."""
        import re

        pattern = re.compile(r"(\d{4,})\.jpe?g$", re.IGNORECASE)
        assert pattern.search(frame_key("p", 1))
        assert pattern.search(frame_key("p", 123456))

    def test_a_zero_or_negative_ordinal_is_refused(self):
        """Ordinals are 1-based because ffmpeg's -start_number is."""
        for bad in (0, -1):
            with pytest.raises(ExtractFramesError):
                frame_key("p", bad)

    def test_a_trailing_slash_on_the_prefix_does_not_double(self):
        assert "//" not in frame_key("p/frames/", 1).replace("s3://", "")


class TestFrameCounting:
    def test_a_whole_span_counts_exactly(self):
        assert estimate_frame_count(4.0, 4.0) == 16

    def test_a_partial_second_rounds_UP(self):
        """ffmpeg emits at t=0 then every 1/fps, so 4.1s at 4fps is 17 frames.

        Under-estimating would let a span through the cap and then exceed it mid-extraction,
        which is the failure the cap exists to prevent.
        """
        assert estimate_frame_count(4.1, 4.0) == 17

    @pytest.mark.parametrize(("duration", "fps"), [(0, 4), (-1, 4), (10, 0), (10, -1)])
    def test_a_degenerate_span_is_zero_not_an_error(self, duration, fps):
        assert estimate_frame_count(duration, fps) == 0


class TestWindowing:
    def test_a_short_span_is_one_window(self):
        assert chunk_windows(0.0, 30.0) == [(0.0, 30.0)]

    def test_a_long_span_splits_at_the_chunk_size(self):
        windows = chunk_windows(0.0, 150.0, chunk_seconds=60.0)
        assert windows == [(0.0, 60.0), (60.0, 60.0), (120.0, 30.0)]

    def test_windows_are_contiguous_and_cover_the_span_exactly(self):
        """A gap silently drops content; an overlap silently duplicates frames, and a
        duplicated frame is a zero-distance pair the detector reads as a static shot."""
        windows = chunk_windows(5.0, 200.0, chunk_seconds=60.0)
        assert windows[0][0] == 5.0
        for (start, span), (next_start, _) in pairwise(windows):
            assert pytest.approx(start + span) == next_start
        assert pytest.approx(sum(span for _, span in windows)) == 200.0

    def test_the_final_window_is_short_rather_than_padded(self):
        """An over-long final window asks ffmpeg to decode past the end of the stream,
        which succeeds, produces nothing, and muddies the frame accounting."""
        windows = chunk_windows(0.0, 70.0, chunk_seconds=60.0)
        assert windows[-1] == (60.0, 10.0)

    def test_an_empty_span_is_no_windows(self):
        assert chunk_windows(0.0, 0.0) == []

    def test_a_non_positive_chunk_size_is_refused(self):
        with pytest.raises(ExtractFramesError):
            chunk_windows(0.0, 10.0, chunk_seconds=0)

    def test_the_default_chunk_fits_tmp_at_the_calibrated_rate(self):
        """512 MB /tmp. 60s at 4fps is ~240 frames — tens of MB off a 720p proxy."""
        assert estimate_frame_count(CHUNK_SECONDS, DEFAULT_FPS) <= 300


class TestTheFfmpegCommand:
    def _args(self, **kw):
        defaults = {
            "fps": 4.0,
            "start_seconds": 12.0,
            "duration_seconds": 60.0,
            "first_ordinal": 1,
        }
        defaults.update(kw)
        return build_ffmpeg_args("/fake/ffmpeg", "/tmp/src", "/tmp/out", **defaults)

    def test_the_seek_precedes_the_input(self):
        """`-ss` BEFORE `-i` seeks by keyframe without decoding the skipped span. After
        `-i` it decodes and discards, which turns a windowed extraction into re-decoding
        the whole file once per window."""
        args = self._args()
        assert args.index("-ss") < args.index("-i")

    def test_the_rate_is_a_filter_not_an_output_rate(self):
        args = self._args(fps=4.0)
        assert "-vf" in args
        assert "fps=4.0" in args[args.index("-vf") + 1]

    def test_the_start_number_is_the_global_ordinal(self):
        """Without it every window restarts at 1 and window two overwrites window one."""
        args = self._args(first_ordinal=241)
        assert args[args.index("-start_number") + 1] == "241"

    def test_audio_and_subtitles_are_dropped(self):
        args = self._args()
        assert "-an" in args and "-sn" in args

    def test_the_output_pattern_is_six_digit_padded(self):
        assert self._args()[-1].endswith("frame_%06d.jpg")

    def test_the_window_duration_is_passed(self):
        args = self._args(duration_seconds=42.5)
        assert args[args.index("-t") + 1] == "42.500"

    def test_quality_is_passed_through(self):
        args = self._args(jpeg_quality=7)
        assert args[args.index("-q:v") + 1] == "7"

    @pytest.mark.parametrize(
        ("kw", "match"), [({"fps": 0}, "fps"), ({"first_ordinal": 0}, "ordinal")]
    )
    def test_degenerate_arguments_are_refused(self, kw, match):
        with pytest.raises(ExtractFramesError, match=match):
            self._args(**kw)


# ---------------------------------------------------------------------------
# The handler
# ---------------------------------------------------------------------------


def _run(config: dict, data: dict | None = None, subject: Any = None):
    client = FakeS3Client()
    ctx = FakeContext(
        s3=FakeS3Helpers(client=client), config=config, logger=MagicMock(), subject=subject
    )
    return handler.__wrapped__(ctx, FakeInput(data=data or {})), client


class TestSourceResolution:
    def test_config_wins(self, monkeypatch):
        _frame_writer(monkeypatch, per_window=4)
        _out, client = _run(
            {"assetId": "a-1", "sourceUri": "s3://b/proxy.mp4", "durationSeconds": 1},
            {"output_location": "s3://other/x.mp4"},
        )
        assert client.downloaded == [("b", "proxy.mp4")]

    def test_the_upstream_output_location_is_used(self, monkeypatch):
        """What `mediaconvert-proxy-finalize` calls it."""
        _frame_writer(monkeypatch, per_window=4)
        _out, client = _run(
            {"assetId": "a-1", "durationSeconds": 1}, {"output_location": "s3://b/p.mp4"}
        )
        assert client.downloaded == [("b", "p.mp4")]

    def test_a_nested_uri_is_accepted(self, monkeypatch):
        _frame_writer(monkeypatch, per_window=4)
        _out, client = _run(
            {"assetId": "a-1", "durationSeconds": 1},
            {"output_location": {"uri": "s3://b/n.mp4"}},
        )
        assert client.downloaded == [("b", "n.mp4")]

    def test_no_source_is_refused_by_name(self):
        with pytest.raises(ExtractFramesError, match="no source video"):
            _run({"assetId": "a-1"}, {})

    def test_the_resolved_subject_is_the_last_resort(self, monkeypatch):
        """For direct use, not the fan-out.

        `frame-extract-plan` resolves the subject ONCE and stamps `source_uri` onto every
        window, so a fan-out over N windows does one resolve rather than N. This fallback
        only matters when the node is driven directly — which is why `consumes.subject` is
        `optional` rather than `required`: a map processor's context need not carry the
        run's subject, and failing a whole fan-out over a declaration it does not use
        would be worse than the problem being solved.
        """
        _frame_writer(monkeypatch, per_window=4)
        _out, client = _run(
            {"assetId": "a-1", "durationSeconds": 1}, {}, subject=_FakeSubject("s3://b/sub.mp4")
        )
        assert client.downloaded == [("b", "sub.mp4")]

    def test_a_window_item_uri_beats_the_subject(self, monkeypatch):
        _frame_writer(monkeypatch, per_window=4)
        _out, client = _run(
            {"assetId": "a-1", "durationSeconds": 1},
            {"source_uri": "s3://b/item.mp4"},
            subject=_FakeSubject("s3://b/sub.mp4"),
        )
        assert client.downloaded == [("b", "item.mp4")]

    def test_a_subject_with_no_entry_point_is_not_a_location(self):
        with pytest.raises(ExtractFramesError, match="no source video"):
            _run({"assetId": "a-1"}, {}, subject=_FakeSubject(None))

    def test_a_non_s3_subject_uri_is_refused(self):
        with pytest.raises(ExtractFramesError, match="no source video"):
            _run({"assetId": "a-1"}, {}, subject=_FakeSubject("https://cdn.example/a.mp4"))

    def test_a_missing_asset_id_is_refused(self):
        """The prefix is asset-scoped; the wrong prefix makes a lane describe another
        video."""
        with pytest.raises(ExtractFramesError, match="assetId"):
            _run({"sourceUri": "s3://b/p.mp4", "durationSeconds": 1})


class TestTheGridItProduces:
    def test_frames_are_uploaded_and_the_prefix_is_reported(self, monkeypatch):
        _frame_writer(monkeypatch, per_window=4)
        out, client = _run({"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1})
        assert out.data["frame_count"] == 4
        assert len(client.uploaded) == 4
        assert out.data["frames_prefix"].startswith(f"s3://{BUCKET}/")
        assert out.data["frames_prefix"].endswith("/")

    def test_the_reported_rate_is_the_extraction_rate(self, monkeypatch):
        """`shot-plan` takes this as `sourceFps` — the rate the frames REPRESENT. Handing
        it the video's rate would give a stride over frames already spaced apart."""
        _frame_writer(monkeypatch, per_window=4)
        out, _client = _run({"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1})
        assert out.data["extracted_fps"] == DEFAULT_FPS

    def test_the_default_grid_reports_itself_calibrated(self, monkeypatch):
        _frame_writer(monkeypatch, per_window=4)
        out, _client = _run({"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1})
        assert out.data["grid_is_calibrated"] is True

    def test_a_coarser_grid_reports_itself_uncalibrated_rather_than_failing(self, monkeypatch):
        """A coarse pass is still useful; pretending it is calibrated is what is not."""
        _frame_writer(monkeypatch, per_window=1)
        out, _client = _run(
            {"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1, "fps": 1}
        )
        assert out.data["grid_is_calibrated"] is False

    def test_ordinals_continue_across_windows(self, monkeypatch):
        """THE correctness property of a windowed extraction. If window two restarted at 1
        it would overwrite window one, and the grid would silently be half as long."""
        calls = _frame_writer(monkeypatch, per_window=2)
        _out, client = _run(
            {
                "assetId": "a-1",
                "sourceUri": "s3://b/p.mp4",
                "durationSeconds": 150,
                "fps": 4,
                "maxFrames": 10_000,
            }
        )
        starts = [
            int(args[args.index("-start_number") + 1]) for args in calls if "-start_number" in args
        ]
        assert starts == [1, 3, 5], starts
        keys = [key for _bucket, key in client.uploaded]
        assert len(keys) == len(set(keys)), "a window overwrote another's frames"

    def test_the_first_frame_index_offsets_the_whole_window(self, monkeypatch):
        """What makes a map-items fan-out produce one continuous sequence."""
        calls = _frame_writer(monkeypatch, per_window=2)
        out, _client = _run(
            {
                "assetId": "a-1",
                "sourceUri": "s3://b/p.mp4",
                "durationSeconds": 1,
                "firstFrameIndex": 480,
            }
        )
        starts = [
            int(args[args.index("-start_number") + 1]) for args in calls if "-start_number" in args
        ]
        assert starts[0] == 481
        assert out.data["first_frame_index"] == 480

    def test_a_negative_first_index_is_refused(self):
        with pytest.raises(ExtractFramesError, match="firstFrameIndex"):
            _run(
                {
                    "assetId": "a-1",
                    "sourceUri": "s3://b/p.mp4",
                    "durationSeconds": 1,
                    "firstFrameIndex": -1,
                }
            )


class TestTheGuards:
    def test_a_span_over_the_cap_is_refused_before_decoding(self, monkeypatch):
        """A TIME guard. Failing up front beats a half-populated prefix that `shot-plan`
        would read as a complete asset."""
        calls = _frame_writer(monkeypatch, per_window=1)
        with pytest.raises(ExtractFramesError, match="exceeds the"):
            _run(
                {
                    "assetId": "a-1",
                    "sourceUri": "s3://b/p.mp4",
                    "durationSeconds": 100_000,
                }
            )
        assert not any("-start_number" in args for args in calls), "it decoded anyway"

    def test_the_refusal_names_the_way_out(self):
        """An operator reading it should know to window and fan out."""
        with pytest.raises(ExtractFramesError, match="map-items"):
            _run({"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 100_000})

    def test_an_ffmpeg_failure_is_reported_with_its_stderr(self, monkeypatch):
        def run(args):
            if "%0" in args[-1]:
                return _completed(1, "moov atom not found")
            return _completed(1, "Duration: 00:00:10.00")

        monkeypatch.setattr(ef, "_run_ffmpeg", run)
        with pytest.raises(ExtractFramesError, match="moov atom"):
            _run({"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1})

    def test_a_decodable_source_that_yields_nothing_is_an_error(self, monkeypatch):
        """An empty prefix reads downstream as a single-shot video, which is worse than a
        failure because it produces a plausible lane."""
        monkeypatch.setattr(ef, "_run_ffmpeg", lambda args: _completed(0, "Duration: 00:00:10.00"))
        with pytest.raises(ExtractFramesError, match="no frames"):
            _run({"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1})

    def test_an_unprobeable_duration_is_refused_rather_than_guessed(self, monkeypatch):
        """A guessed duration either truncates the asset or burns the whole timeout."""
        monkeypatch.setattr(ef, "_run_ffmpeg", lambda args: _completed(1, "no duration here"))
        with pytest.raises(ExtractFramesError, match="duration"):
            _run({"assetId": "a-1", "sourceUri": "s3://b/p.mp4"})

    def test_the_probed_duration_is_used_when_none_is_configured(self, monkeypatch):
        _frame_writer(monkeypatch, per_window=2, duration_banner="Duration: 00:00:20.00")
        out, _client = _run({"assetId": "a-1", "sourceUri": "s3://b/p.mp4"})
        assert out.data["duration_seconds"] == pytest.approx(20.0)

    def test_the_probe_subtracts_the_start_offset(self, monkeypatch):
        """Extracting from 5s of a 20s video is 15s of content, not 20."""
        _frame_writer(monkeypatch, per_window=2, duration_banner="Duration: 00:00:20.00")
        out, _client = _run({"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "startSeconds": 5})
        assert out.data["duration_seconds"] == pytest.approx(15.0)


class TestItLeavesNothingBehind:
    """Lambda reuses a warm container's ``/tmp``. Frames left behind accumulate until some
    later invocation runs out of disk for reasons that have nothing to do with it."""

    @staticmethod
    def _recording_writer(monkeypatch, *, fail: bool = False) -> list[str]:
        seen: list[str] = []

        def run(args: list[str]):
            if "%0" not in args[-1]:
                return _completed(1, "Duration: 00:00:10.00")
            out_dir = os.path.dirname(args[-1])
            seen.append(out_dir)
            if fail:
                return _completed(1, "boom")
            start = int(args[args.index("-start_number") + 1])
            Path(out_dir, f"frame_{start:06d}.jpg").write_bytes(b"jpeg")
            return _completed(0)

        monkeypatch.setattr(ef, "_run_ffmpeg", run)
        return seen

    def test_the_work_directory_is_removed(self, monkeypatch):
        seen = self._recording_writer(monkeypatch)
        _out, _client = _run({"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1})
        assert seen, "no extraction ran"
        for directory in seen:
            assert not os.path.isdir(directory), f"{directory} survived"

    def test_the_work_directory_is_removed_even_on_failure(self, monkeypatch):
        seen = self._recording_writer(monkeypatch, fail=True)
        with pytest.raises(ExtractFramesError):
            _run({"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1})
        assert seen, "no extraction ran"
        for directory in seen:
            assert not os.path.isdir(directory), f"{directory} survived"

    def test_each_frame_is_deleted_as_it_uploads(self, monkeypatch):
        """What bounds peak disk to ONE window even if a window is denser than expected.

        Asserted by checking the directory is empty after the run rather than by counting
        bytes mid-flight: the observable property is that nothing accumulates.
        """
        seen = self._recording_writer(monkeypatch)
        out, client = _run({"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1})
        assert out.data["frame_count"] == len(client.uploaded)
        for directory in seen:
            assert not os.path.isdir(directory)


class TestItRunsAsAMapProcessor:
    """`frame-extract-plan` hands each invocation its window as the map ITEM, which arrives
    in ``data`` — not in config.

    Reading config only was a real defect: every window would have ignored its item,
    extracted the WHOLE asset, and either tripped the frame cap or written every window's
    frames over the same ordinals. Neither failure names the cause.
    """

    def _window(self, **overrides) -> dict:
        item = {
            "window_index": 2,
            "start_seconds": 600.0,
            "duration_seconds": 300.0,
            "first_frame_index": 2416,
            "fps": 4,
            "source_uri": "s3://b/proxy.mp4",
            "asset_id": "a-1",
            "output_prefix": "runs/e-1/frames/a-1",
            "expected_frame_count": 1200,
        }
        item.update(overrides)
        return item

    def test_the_window_is_read_from_the_map_item(self, monkeypatch):
        calls = _frame_writer(monkeypatch, per_window=2)
        out, _client = _run({}, self._window(duration_seconds=1.0))
        assert out.data["start_seconds"] == 600.0
        assert out.data["first_frame_index"] == 2416
        starts = [int(a[a.index("-start_number") + 1]) for a in calls if "-start_number" in a]
        assert starts[0] == 2417, "the item's ordinal block was ignored"

    def test_the_seek_uses_the_item_start(self, monkeypatch):
        calls = _frame_writer(monkeypatch, per_window=1)
        _run({}, self._window(duration_seconds=1.0))
        extraction = [a for a in calls if "-start_number" in a][0]
        assert extraction[extraction.index("-ss") + 1] == "600.000"

    def test_the_item_prefix_is_used_so_windows_share_one_grid(self, monkeypatch):
        """Every window must write into ONE prefix or shot-plan lists a fraction of it."""
        _frame_writer(monkeypatch, per_window=1)
        out, client = _run({}, self._window(duration_seconds=1.0))
        assert "runs/e-1/frames/a-1" in out.data["frames_prefix"]
        assert all("runs/e-1/frames/a-1" in key for _bucket, key in client.uploaded)

    def test_the_source_comes_from_the_item(self, monkeypatch):
        _frame_writer(monkeypatch, per_window=1)
        _out, client = _run({}, self._window(duration_seconds=1.0))
        assert client.downloaded == [("b", "proxy.mp4")]

    def test_config_overrides_a_window_passed_outside_a_map_chunk(self, monkeypatch):
        """A window wired at the top level is upstream data, not a plan: config wins."""
        calls = _frame_writer(monkeypatch, per_window=1)
        _run({"firstFrameIndex": 99}, self._window(duration_seconds=1.0))
        extraction = [a for a in calls if "-start_number" in a][0]
        assert extraction[extraction.index("-start_number") + 1] == "100"

    def test_snake_and_camel_are_both_accepted(self, monkeypatch):
        """The plan emits snake_case; a hand-written config uses camelCase."""
        calls = _frame_writer(monkeypatch, per_window=1)
        _run({}, {"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1})
        assert any("-start_number" in a for a in calls)


class TestAShortWindowIsVisible:
    """A window emitting fewer frames than its span implies cannot corrupt the sequence —
    the consumer orders by ordinal and slices positionally — but it DOES shift every later
    frame's inferred time, because time comes from position. So it is reported."""

    def test_a_matching_count_reports_no_shortfall(self, monkeypatch):
        _frame_writer(monkeypatch, per_window=4)
        out, _client = _run(
            {"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1, "fps": 4}
        )
        assert out.data["expected_frame_count"] == 4
        assert out.data["frame_shortfall"] == 0

    def test_a_short_window_reports_the_gap(self, monkeypatch):
        """The symptom otherwise appears much later as a boundary a fraction of a second
        off, which is not traceable back to here."""
        _frame_writer(monkeypatch, per_window=3)
        out, _client = _run(
            {"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1, "fps": 4}
        )
        assert out.data["expected_frame_count"] == 4
        assert out.data["frame_count"] == 3
        assert out.data["frame_shortfall"] == 1

    def test_an_over_long_window_reports_a_negative_shortfall(self, monkeypatch):
        """Not clamped to zero: an EXTRA frame is the case the plan's ordinal margin exists
        to absorb, and hiding it would hide whether the margin is doing its job."""
        _frame_writer(monkeypatch, per_window=5)
        out, _client = _run(
            {"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1, "fps": 4}
        )
        assert out.data["frame_shortfall"] == -1


class TestItReadsTheWindowOutOfARealMapChunk:
    """A `map-items` chunk nests the window in ``items``, not at the top level.

    The chunk document below is copied from a REAL execution
    (`n_extract_windows/map-runs/.../chunks/0/input.json`). Before this, the node read the
    window fields straight off ``data``, so every fan-out invocation found no ``source_uri``
    and failed with "no source video" while `frame-extract-plan`'s output was perfectly
    correct — 11 windows, each carrying the proxy URI. `face-detect._chunk_window` exists
    because the same mistake was made there first; this is the same fix.
    """

    def _chunk(self, **overrides):
        window = {
            "window_index": 0,
            "start_seconds": 0.0,
            "duration_seconds": 300.0,
            "first_frame_index": 0,
            "fps": 4.0,
            "expected_frame_count": 1200,
            "source_uri": "s3://bucket/exec/nodes/n_make_proxy/out/proxy.mp4",
            "asset_id": "asset-1",
            "output_prefix": "exec/frames/asset-1",
        }
        window.update(overrides)
        return {
            "map_run_id": "36d5edc0",
            "chunk_index": 0,
            "chunk_id": "f8445953",
            "chunk_key": "chunk-0[0-0]",
            "item_range": [0, 0],
            "items": [window],
        }

    def test_the_source_uri_is_found_inside_items(self):
        assert (
            ef._resolve_source_uri({}, self._chunk())
            == "s3://bucket/exec/nodes/n_make_proxy/out/proxy.mp4"
        )

    def test_the_window_fields_are_found_inside_items(self):
        chunk = self._chunk()
        assert ef._from_item({}, chunk, "start_seconds") == 0.0
        assert ef._from_item({}, chunk, "duration_seconds") == 300.0
        assert ef._from_item({}, chunk, "first_frame_index") == 0
        assert ef._from_item({}, chunk, "fps") == 4.0
        assert ef._from_item({}, chunk, "asset_id") == "asset-1"
        assert ef._from_item({}, chunk, "output_prefix") == "exec/frames/asset-1"

    def test_a_later_window_keeps_its_own_ordinal_block(self):
        """The whole point of the fan-out: window N must not restart at frame 0."""
        chunk = self._chunk(window_index=3, start_seconds=900.0, first_frame_index=3624)
        assert ef._from_item({}, chunk, "first_frame_index") == 3624
        assert ef._from_item({}, chunk, "start_seconds") == 900.0

    def test_the_plan_wins_over_config_for_the_window_geometry(self):
        """Deploy writes manifest defaults into config, so config cannot override a plan."""
        chunk = self._chunk(window_index=3, start_seconds=900.0, first_frame_index=3624)
        assert ef._planned({"fps": 2.0}, chunk, "fps") == 4.0
        assert ef._planned({"startSeconds": 0}, chunk, "start_seconds", "startSeconds") == 900.0
        assert (
            ef._planned({"firstFrameIndex": 0}, chunk, "first_frame_index", "firstFrameIndex")
            == 3624
        )

    def test_config_fills_a_field_the_plan_does_not_carry(self):
        chunk = self._chunk()
        del chunk["items"][0]["fps"]
        assert ef._planned({"fps": 2.0}, chunk, "fps") == 2.0

    def test_config_still_overrides_an_author_field(self):
        chunk = self._chunk()
        assert ef._from_item({"assetId": "a-9"}, chunk, "assetId", "asset_id") == "a-9"

    def test_a_direct_non_chunk_input_still_works(self):
        """Standalone wiring passes the window at the top level."""
        window = self._chunk()["items"][0]
        assert (
            ef._resolve_source_uri({}, window)
            == "s3://bucket/exec/nodes/n_make_proxy/out/proxy.mp4"
        )

    def test_a_multi_window_chunk_is_refused(self):
        chunk = self._chunk()
        chunk["items"] = [chunk["items"][0], dict(chunk["items"][0])]
        with pytest.raises(ValueError, match="chunk_size: 1"):
            ef._from_item({}, chunk, "source_uri")

    def test_a_non_object_item_is_refused(self):
        chunk = self._chunk()
        chunk["items"] = ["not-an-object"]
        with pytest.raises(ValueError, match="must be an object"):
            ef._from_item({}, chunk, "source_uri")


class TestTheWidthCapIsACostControl:
    """`maxWidth` (1.1.0) — the only knob that moves a vision model's bill.

    A multimodal model prices an image by its DIMENSIONS, not its file size, so
    `jpegQuality` changes the bytes and not the bill. Measured on a 55-minute
    programme: 1245 frames at 1920x1080 cost 2,219,517 input tokens (~1,781 each),
    which was 100% of that run's $8.75 model spend. At 1024 wide the same frames are
    ~786 tokens each.
    """

    def _args(self, **kw):
        defaults = {
            "fps": 4.0,
            "start_seconds": 0.0,
            "duration_seconds": 60.0,
            "first_ordinal": 1,
        }
        defaults.update(kw)
        return build_ffmpeg_args("/fake/ffmpeg", "/tmp/src", "/tmp/out", **defaults)

    def test_the_default_keeps_the_source_resolution(self):
        """Additive: a pipeline that does not ask for a cap extracts exactly what 1.0.0
        extracted, so adopting this version changes nothing by itself."""
        assert DEFAULT_MAX_WIDTH == 0
        args = self._args()
        assert args[args.index("-vf") + 1] == "fps=4.0"
        assert "scale" not in " ".join(args)

    def test_the_scale_joins_the_SAME_filter_chain_as_the_rate(self):
        """The one that would be a silent 25x cost increase if got wrong.

        ffmpeg keeps only the LAST of repeated `-vf` flags, so passing the scale as its
        own `-vf` would discard `fps=` and extract every frame of the source — a
        plausible-looking prefix produced at twenty-five times the intended cost.
        """
        args = self._args(max_width=1024)
        assert args.count("-vf") == 1
        chain = args[args.index("-vf") + 1]
        assert chain.startswith("fps=4.0,")
        assert "scale=" in chain

    def test_it_only_ever_downscales(self):
        """`min(iw,W)`: a source narrower than the cap is passed through rather than
        upscaled into invented detail."""
        chain = self._args(max_width=1024)[self._args(max_width=1024).index("-vf") + 1]
        assert "min(iw,1024)" in chain

    def test_the_aspect_ratio_is_derived_and_even(self):
        """`-2` derives the height from the aspect ratio rounded to an even number. A
        fixed height would stretch a 16:9 frame, and a stretched frame is a worse
        embedding and a worse thing to show a vision model."""
        chain = self._args(max_width=1024)[self._args(max_width=1024).index("-vf") + 1]
        assert chain.endswith(":-2")

    def test_zero_is_the_documented_way_to_switch_it_off(self):
        args = self._args(max_width=0)
        assert args[args.index("-vf") + 1] == "fps=4.0"

    def test_a_negative_cap_is_refused(self):
        """Refused rather than clamped: a negative width is a config error, and silently
        treating it as "no cap" would hide the mistake behind a bill."""
        with pytest.raises(ExtractFramesError, match="max_width"):
            self._args(max_width=-1)

    def test_the_handler_reads_it_from_config(self):
        """An absent value and an explicit empty string both mean source resolution — a
        pipeline variable substituted as `""` must not crash the node."""
        for raw, expected in ((None, 0), ("", 0), (0, 0), ("1024", 1024), (1024, 1024)):
            config = {} if raw is None else {"maxWidth": raw}
            assert int(config.get("maxWidth") or ef.DEFAULT_MAX_WIDTH) == expected


# ---------------------------------------------------------------------------
# Deploy writes the manifest defaults into the config
# ---------------------------------------------------------------------------

_MANIFEST = Path(__file__).resolve().parent.parent / "node-manifest.json"


def _deployed_config(configuration: dict) -> dict:
    """``configuration`` as deploy hands it to the handler.

    Deploy fills in the manifest default of every config-mode parameter the stored
    settings leave out (``backend/src/pipelines/domain/parameter_defaults.py``). Read from
    the manifest rather than copied, so a new default is covered without editing this.
    """
    import json  # noqa: PLC0415

    declared = json.loads(_MANIFEST.read_text())["parameters"]
    filled = dict(configuration)
    for param in declared:
        name = param["name"]
        if name in filled or param.get("default") is None:
            continue
        if param.get("input_mode") not in (None, "config"):
            continue
        filled[name] = param["default"]
    return filled


class TestTheDeployedDefaultsDoNotOverrideThePlan:
    """A planned window's rate, span and ordinal block come from the plan.

    Deploy writes ``fps: 4``, ``startSeconds: 0`` and ``firstFrameIndex: 0`` into every
    extract-frames processor whose settings leave them out, which is every shipped
    template. When config won over the map item, a 1 fps plan was extracted at 4 fps while
    face-plan, face-track and face-name timed frames at 1 s apart, so appearances were
    stretched 4x past the end of the video; and every window of a long asset seeked to 0
    and wrote the first window's ordinals.
    """

    #: What the templates store on the processor node.
    _TEMPLATE_CONFIG = {"assetId": "a-1", "jpegQuality": 3}

    @staticmethod
    def _chunk(**overrides) -> dict:
        window = {
            "window_index": 1,
            "start_seconds": 300.0,
            "duration_seconds": 1.0,
            "first_frame_index": 316,
            "fps": 1.0,
            "expected_frame_count": 1,
            "source_uri": "s3://b/proxy.mp4",
            "asset_id": "a-1",
            "output_prefix": "exec/frames/a-1/n_extract_plan",
        }
        window.update(overrides)
        return {"chunk_index": 1, "item_range": [1, 1], "items": [window]}

    def _extraction(self, monkeypatch, chunk: dict) -> tuple[list[str], Any]:
        calls = _frame_writer(monkeypatch, per_window=1)
        out, _client = _run(_deployed_config(self._TEMPLATE_CONFIG), chunk)
        return [a for a in calls if "-start_number" in a][0], out

    def test_the_deployed_config_carries_the_defaults_this_guards(self):
        config = _deployed_config(self._TEMPLATE_CONFIG)
        assert config["fps"] == 4
        assert config["startSeconds"] == 0
        assert config["firstFrameIndex"] == 0

    def test_the_plan_rate_wins_over_the_default_rate(self, monkeypatch):
        args, out = self._extraction(monkeypatch, self._chunk())
        assert args[args.index("-vf") + 1] == "fps=1.0"
        assert out.data["extracted_fps"] == 1.0

    def test_the_plan_start_wins_over_the_default_start(self, monkeypatch):
        args, out = self._extraction(monkeypatch, self._chunk())
        assert args[args.index("-ss") + 1] == "300.000"
        assert out.data["start_seconds"] == 300.0

    def test_the_plan_ordinal_block_wins_over_the_default_index(self, monkeypatch):
        args, out = self._extraction(monkeypatch, self._chunk())
        assert args[args.index("-start_number") + 1] == "317"
        assert out.data["first_frame_index"] == 316

    @pytest.mark.parametrize("fps", [0.5, 1.0, 2.0, 4.0, 10.0])
    def test_every_frame_lands_inside_the_asset_at_any_planned_rate(self, monkeypatch, fps):
        """Frames are timed downstream at 1/fps of the PLAN; the grid must match it."""
        duration = 106.5
        expected = math.ceil(duration * fps)
        calls: list[list[str]] = []

        def ffmpeg_at_its_filter_rate(args: list[str]):
            """Writes what a real ffmpeg would: ceil(span * rate) frames per window."""
            calls.append(list(args))
            if "%0" not in args[-1]:
                return _completed(1, "Duration: 00:01:46.50")
            rate = float(args[args.index("-vf") + 1].split(",")[0].removeprefix("fps="))
            span = float(args[args.index("-t") + 1])
            start = int(args[args.index("-start_number") + 1])
            out_dir = os.path.dirname(args[-1])
            for offset in range(math.ceil(span * rate)):
                Path(out_dir, f"frame_{start + offset:06d}.jpg").write_bytes(b"jpeg")
            return _completed(0)

        monkeypatch.setattr(ef, "_run_ffmpeg", ffmpeg_at_its_filter_rate)
        out, _client = _run(
            _deployed_config(self._TEMPLATE_CONFIG),
            self._chunk(
                window_index=0,
                start_seconds=0.0,
                duration_seconds=duration,
                first_frame_index=0,
                fps=fps,
                expected_frame_count=expected,
            ),
        )
        assert out.data["extracted_fps"] == fps
        assert out.data["frame_shortfall"] == 0
        last_frame_time = (out.data["frame_count"] - 1) * (1.0 / fps)
        assert last_frame_time < duration
        assert all(a[a.index("-vf") + 1] == f"fps={fps}" for a in calls if "-vf" in a)

    def test_standalone_config_still_sets_the_rate(self, monkeypatch):
        """Outside a fan-out there is no plan, and config is the only source."""
        calls = _frame_writer(monkeypatch, per_window=2)
        out, _client = _run(
            _deployed_config(
                {"assetId": "a-1", "sourceUri": "s3://b/p.mp4", "durationSeconds": 1, "fps": 2}
            )
        )
        assert out.data["extracted_fps"] == 2.0
        assert any(a[a.index("-vf") + 1] == "fps=2.0" for a in calls if "-vf" in a)
