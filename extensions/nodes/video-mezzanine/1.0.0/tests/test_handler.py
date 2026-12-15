"""Unit tests for the video-mezzanine node.

ffmpeg is faked (``_load_ffmpeg_exe`` / ``_run_ffmpeg``), so the tests run without
the binary. The S3 fake serves the source over the real loopback range proxy and
records the working copy's upload.
"""

from __future__ import annotations

import io
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

_PROBE_STDERR = (
    "Input #0, matroska,webm, from 'http://127.0.0.1:1/source':\n"
    "  Duration: 00:00:02.00, start: 0.000000, bitrate: 2300 kb/s\n"
    "  Stream #0:0: Video: ffv1, yuv420p, 320x240, 25 fps\n"
    "  Stream #0:1: Audio: pcm_s16le, 48000 Hz, stereo, s16, 1536 kb/s\n"
)
_VIDEO_ONLY_STDERR = (
    "Input #0, avi, from 'http://127.0.0.1:1/source':\n"
    "  Duration: 00:00:02.00, start: 0.000000, bitrate: 2300 kb/s\n"
    "  Stream #0:0: Video: utvideo (ULY0), yuv420p, 321x241, 25 fps\n"
)
_TRANSCODE_STDERR = _PROBE_STDERR + (
    "Output #0, mov, to '/tmp/x/mezzanine.mov':\n"
    "  Stream #0:0: Video: prores (HQ) (apch / 0x68637061), yuv422p10le, 320x240, q=2-31\n"
    "  Stream #0:1: Audio: pcm_s24le (in24 / 0x34326E69), 48000 Hz, stereo, s32\n"
)


class _FakeS3Client:
    def __init__(self) -> None:
        self.body = b"SOURCEBYTES"
        self.uploads: list[dict] = []

    def head_object(self, Bucket, Key):  # noqa: N803
        return {"ContentLength": len(self.body)}

    def get_object(self, Bucket, Key, Range=None):  # noqa: N803
        return {"Body": io.BytesIO(self.body), "ContentLength": len(self.body)}

    def upload_file(self, Filename, Bucket, Key, ExtraArgs=None):  # noqa: N803
        with open(Filename, "rb") as f:
            self.uploads.append(
                {"bucket": Bucket, "key": Key, "body": f.read(), "extra": ExtraArgs or {}}
            )

    # No download_file: the source must never be staged on disk.


class _FakeS3:
    def __init__(self) -> None:
        self.client = _FakeS3Client()

    def node_artifact_uri(self, instance_id: str, name: str) -> str:
        return f"s3://data-bucket/executions/t-1/p-1/e-1/nodes/{instance_id}/artifacts/{name}"


class _Subject:
    def __init__(self, asset_id: str, uri: str) -> None:
        self.asset_id = asset_id
        self._uri = uri

    def primary(self):
        return SimpleNamespace(uri=self._uri)


def _ctx(config: dict | None = None, *, subject_uri: str = "s3://src/clip.mkv") -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="video-mezzanine",
        instance_id="n_mezz",
        version="1.0.0",
        config=config or {},
        s3=_FakeS3(),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )
    ctx.subject = _Subject("asset-1", subject_uri)
    ctx.assets = None
    return ctx


@pytest.fixture
def ffmpeg(monkeypatch):
    """Fake ffmpeg: a probe (ends at ``-i <src>``) prints the banner; a transcode
    writes the output file. ``state['probe']`` picks the probe banner."""
    state: dict = {"probe": _PROBE_STDERR, "calls": [], "returncode": 0}
    monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")

    def _run(args):
        state["calls"].append(args)
        if args[-2] == "-i":
            return subprocess.CompletedProcess(args, 1, "", state["probe"])
        with open(args[-1], "wb") as f:
            f.write(b"PRORESBYTES")
        return subprocess.CompletedProcess(args, state["returncode"], "", _TRANSCODE_STDERR)

    monkeypatch.setattr(h, "_run_ffmpeg", _run)
    return state


def _run_handler(ctx, data=None):
    return h.handler.__wrapped__(ctx, NodeInput(data=data or {}))


class TestTheMezzanine:
    def test_writes_a_tagged_prores_working_copy_to_the_step_folder(self, ffmpeg):
        ctx = _ctx()
        out = _run_handler(ctx)
        [upload] = ctx.s3.client.uploads
        assert upload["bucket"] == "data-bucket"
        assert upload["key"] == "executions/t-1/p-1/e-1/nodes/n_mezz/artifacts/mezzanine.mov"
        assert upload["body"] == b"PRORESBYTES"
        assert upload["extra"] == {
            "ContentType": "video/quicktime",
            "Tagging": "medialake:transient=true",
        }
        mezz = out.data["mezzanine"]
        assert mezz["uri"] == f"s3://data-bucket/{upload['key']}"
        assert out.data["source_uri"] == "s3://src/clip.mkv"
        assert out.data["asset_id"] == "asset-1"

    def test_reports_what_was_encoded(self, ffmpeg):
        tech = _run_handler(_ctx()).data["technical"]
        assert tech["codec"] == "prores_422" and tech["codec_tag"] == "apcn"
        assert (tech["width"], tech["height"]) == (320, 240)
        assert tech["duration_seconds"] == 2.0
        assert tech["file_size_bytes"] == len(b"PRORESBYTES")
        assert tech["audio_codec"] == "pcm_s24le"

    def test_matches_the_declared_schema(self, ffmpeg):
        out = _run_handler(_ctx())
        assert_output_matches_manifest(out.data, _MANIFEST, label="video mezzanine")


class TestTheFfmpegCommand:
    def _transcode(self, ffmpeg, config=None):
        _run_handler(_ctx(config))
        return ffmpeg["calls"][-1]

    def test_prores_422_with_pcm_audio_by_default(self, ffmpeg):
        args = self._transcode(ffmpeg)
        assert args[args.index("-c:v") + 1] == "prores_ks"
        assert args[args.index("-profile:v") + 1] == "2"
        assert args[args.index("-pix_fmt") + 1] == "yuv422p10le"
        assert args[args.index("-vendor") + 1] == "apl0"
        assert args[args.index("-c:a") + 1] == "pcm_s24le"
        assert args[args.index("-map") : args.index("-map") + 2] == ["-map", "0:v:0"]
        assert args[args.index("-fps_mode") + 1] == "passthrough"
        assert args[args.index("-f") + 1] == "mov"

    def test_the_source_is_read_through_the_loopback_proxy(self, ffmpeg):
        args = self._transcode(ffmpeg)
        assert args[args.index("-i") + 1].startswith("http://127.0.0.1:")

    def test_experimental_decoders_are_allowed_for_h266(self, ffmpeg):
        args = self._transcode(ffmpeg)
        assert args[args.index("-strict") + 1] == "experimental"
        assert args.index("-strict") < args.index("-i")

    def test_422_hq_can_be_chosen(self, ffmpeg):
        args = self._transcode(ffmpeg, {"prores_profile": "prores_422_hq"})
        assert args[args.index("-profile:v") + 1] == "3"

    def test_4444_keeps_alpha(self, ffmpeg):
        args = self._transcode(ffmpeg, {"prores_profile": "prores_4444"})
        assert args[args.index("-profile:v") + 1] == "4"
        assert args[args.index("-pix_fmt") + 1] == "yuva444p10le"

    def test_dimensions_are_made_even_and_bounded(self, ffmpeg):
        args = self._transcode(ffmpeg)
        assert args[args.index("-vf") + 1] == "scale=w='trunc(iw/2)*2':h='trunc(ih/2)*2'"
        args = self._transcode(ffmpeg, {"max_width": 1920})
        assert args[args.index("-vf") + 1] == "scale=w='trunc(min(iw,1920)/2)*2':h=-2"

    def test_a_video_only_source_gets_no_audio_map(self, ffmpeg):
        ffmpeg["probe"] = _VIDEO_ONLY_STDERR
        out = _run_handler(_ctx())
        args = ffmpeg["calls"][-1]
        assert "-an" in args and "0:a?" not in args
        assert out.data["technical"]["audio_codec"] is None

    def test_audio_can_be_left_out(self, ffmpeg):
        args = self._transcode(ffmpeg, {"include_audio": False})
        assert "-an" in args


class TestFailures:
    def test_an_unknown_profile_is_refused(self, ffmpeg):
        with pytest.raises(ValueError, match="prores_profile"):
            _run_handler(_ctx({"prores_profile": "dnxhr"}))

    def test_an_ffmpeg_failure_raises_without_uploading(self, ffmpeg):
        ffmpeg["returncode"] = 1
        ctx = _ctx()
        with pytest.raises(RuntimeError, match="ProRes transcode failed"):
            _run_handler(ctx)
        assert ctx.s3.client.uploads == []

    def test_a_configured_source_must_be_s3(self, ffmpeg):
        with pytest.raises(ValueError, match="s3://"):
            _run_handler(_ctx({"source_uri": "https://x/y.mkv"}))

    def test_a_configured_source_wins_over_the_subject(self, ffmpeg):
        out = _run_handler(_ctx({"source_uri": "s3://other/z.avi"}))
        assert out.data["source_uri"] == "s3://other/z.avi"


class TestParsing:
    def test_output_dimensions_come_from_the_output_banner_not_the_input(self):
        assert h.parse_output_video(_TRANSCODE_STDERR) == (320, 240)
        assert h.parse_output_video(_PROBE_STDERR) is None

    def test_signed_urls_are_redacted(self):
        assert (
            h.redact_signed_urls("x https://b/k?X-Amz-Signature=s y")
            == "x https://b/k?<redacted> y"
        )
