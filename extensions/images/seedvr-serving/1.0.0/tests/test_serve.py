"""Tests for the seedvr-serving server, without a GPU.

What these exist to catch:

* a staged model with code, pickle files or the wrong file set starting the server;
* a malformed request, or one over the frame, pixel or byte limits, reaching S3 or the GPU;
* the ``result.json`` shape the worker's contract adapter reads (sizes, SHA-256, duration,
  ``computeSeconds``) and the frame count and size the server insists on getting back.

Video decoding and encoding need PyAV and are skipped where it is not installed. Not covered,
and only observable on a GPU endpoint (the live check): the model's output quality and speed
(``test_pipeline.py`` runs the real code path on tiny random weights where PyTorch exists).
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import pathlib
import sys
import threading
from typing import Any

import numpy as np
import pytest
from PIL import Image

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

HERE = pathlib.Path(__file__).resolve().parent
SRC_DIR = HERE.parent / "src"
sys.path.insert(0, str(SRC_DIR))


def _load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


mod = _load("seedvr_serve", SRC_DIR / "serve.py")

OUT = "s3://io-bucket/results/tenant-a/job-1/"
SRC = "s3://io-bucket/async-input/tenant-a/job-1/source"


class FakeS3:
    def __init__(self, source: bytes):
        self.source = source
        self.put: dict[str, tuple[bytes, str]] = {}

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        return {"ContentLength": len(self.source)}

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        return {"Body": io.BytesIO(self.source)}

    def put_object(self, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:  # noqa: N803
        self.put[f"s3://{Bucket}/{Key}"] = (Body, ContentType)


class FakePipeline:
    """Returns a flat grey clip at the size the request asks for, in chunks of two frames."""

    def __init__(self, wrong_size: bool = False, drop: int = 0) -> None:
        self.calls: list[dict[str, Any]] = []
        self.wrong_size = wrong_size
        self.drop = drop

    def upscale(self, frames, *, resolution, max_resolution, seed, batch_frames, overlap, color_fix, progress):
        self.calls.append(
            {"resolution": resolution, "max_resolution": max_resolution, "seed": seed,
             "batch_frames": batch_frames, "overlap": overlap, "color_fix": color_fix}
        )
        t, h, w = frames.shape[:3]
        ratio = resolution / min(h, w)
        oh, ow = (round(h * ratio) // 2) * 2, (round(w * ratio) // 2) * 2
        if max_resolution and max(oh, ow) > max_resolution:
            shrink = max_resolution / max(oh, ow)
            oh, ow = (round(oh * shrink) // 2) * 2, (round(ow * shrink) // 2) * 2
        if self.wrong_size:
            oh += 2
        left = t - self.drop
        while left > 0:
            n = min(2, left)
            yield np.full((n, oh, ow, 3), 128, dtype=np.uint8)
            left -= n


class FakeEngine:
    def __init__(self, pipeline: FakePipeline | None = None) -> None:
        self.pipeline = pipeline or FakePipeline()
        self.variant = mod.seedvr_config.VARIANTS["3b"]
        self.lock = threading.Lock()


def _png(w: int = 64, h: int = 48) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _request(task: str = "image-upscale", **update: Any) -> bytes:
    uri = "videoUri" if task == "video-upscale" else "imageUri"
    body: dict[str, Any] = {
        "schema": mod.REQUEST_SCHEMA,
        "jobId": "job-1",
        "input": {"task": task, uri: SRC},
        "options": {"scale": 2},
        "output": {"resultPrefix": OUT},
    }
    for k, v in update.items():
        body[k] = {**body[k], **v} if k == "input" else v
    return json.dumps(body).encode()


@pytest.fixture()
def s3(monkeypatch) -> FakeS3:
    fake = FakeS3(_png())
    monkeypatch.setattr(mod, "s3", fake)
    return fake


# --- Model checks -----------------------------------------------------------


def _bundle(tmp_path: pathlib.Path, files=mod.BUNDLE_FILES) -> pathlib.Path:
    for name in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    return tmp_path


def test_the_exact_bundle_is_accepted(tmp_path) -> None:
    assert mod.check_model_dir(_bundle(tmp_path)).name == "3b"


@pytest.mark.parametrize("name", ["3b", "7b", "7b-sharp"])
def test_each_variants_bundle_is_accepted_and_named(tmp_path, name) -> None:
    variant = mod.seedvr_config.VARIANTS[name]
    assert mod.check_model_dir(_bundle(tmp_path, variant.files)) is variant
    assert variant.model == f"seedvr2-{name}"


def test_the_staged_bundle_manifest_is_allowed(tmp_path) -> None:
    """The platform stages _bundle.json next to the weights; it seized every live start."""
    bundle = _bundle(tmp_path)
    (bundle / "_bundle.json").write_text("{}")
    mod.check_model_dir(bundle)


@pytest.mark.parametrize("extra", ["serve.py", "pos_emb.pt", "weights.pth", "x/y.bin", "m.pkl"])
def test_code_and_pickle_files_refuse_the_model(tmp_path, extra) -> None:
    bundle = _bundle(tmp_path)
    (bundle / extra).parent.mkdir(parents=True, exist_ok=True)
    (bundle / extra).write_bytes(b"x")
    with pytest.raises(mod.ModelRefused):
        mod.check_model_dir(bundle)


def test_a_missing_or_extra_checkpoint_refuses_the_model(tmp_path) -> None:
    with pytest.raises(mod.ModelRefused):
        mod.check_model_dir(_bundle(tmp_path / "a", {"vae/ema_vae_fp16.safetensors"}))
    with pytest.raises(mod.ModelRefused):
        mod.check_model_dir(
            _bundle(tmp_path / "b", mod.BUNDLE_FILES | {"diffusion_models/seedvr2_7b_fp16.safetensors"})
        )
    with pytest.raises(mod.ModelRefused):  # two DiTs and no VAE is no variant either
        mod.check_model_dir(
            _bundle(
                tmp_path / "c",
                {"diffusion_models/seedvr2_7b_fp16.safetensors", "diffusion_models/seedvr2_3b_fp16.safetensors"},
            )
        )


def test_a_newer_pytorch_than_the_code_is_checked_on_refuses_to_start() -> None:
    mod.check_torch("2.6.0+cu124")
    mod.check_torch("2.8.1")
    with pytest.raises(mod.ModelRefused):
        mod.check_torch("2.9.0+cu128")


# --- Request validation -----------------------------------------------------


def test_a_valid_image_request_parses() -> None:
    req = mod.parse_request(_request(options={"scale": 2, "seed": 7, "colorFix": "adain"}))
    assert req["task"] == "image-upscale" and req["scale"] == 2.0 and req["seed"] == 7
    assert req["color_fix"] == "adain" and req["resolution"] is None
    assert (req["out_bucket"], req["out_prefix"]) == ("io-bucket", "results/tenant-a/job-1")


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        json.dumps({"schema": "x"}).encode(),
        _request(options={"scale": 2, "resolution": 1080}),
        _request(options={}),
        _request(options={"scale": 0.5}),
        _request(options={"scale": 4.5}),
        _request(options={"scale": True}),
        _request(options={"resolution": 63}),
        _request(options={"resolution": 4000}),
        _request(options={"resolution": 1080.5}),
        _request(options={"scale": 2, "colorFix": "magic"}),
        _request(options={"scale": 2, "steps": 50}),
        _request(options={"scale": 2, "seed": -1}),
        _request(options={"scale": 2, "seed": 2**32}),
        _request(input={"task": "text-to-video"}),
        _request(input={"videoUri": SRC}),
        _request(task="video-upscale", input={"imageUri": SRC}),
        _request(output={"resultPrefix": "https://x/y"}),
        _request(jobId=""),
    ],
)
def test_a_bad_request_is_refused_before_any_work(body) -> None:
    with pytest.raises(mod.ContractError):
        mod.parse_request(body)


def test_the_target_is_a_resolution_or_a_factor() -> None:
    by_scale = mod.parse_request(_request(options={"scale": 2}))
    assert mod.plan_target(by_scale, 540, 960, 10) == (1080, 1080, 1920)
    by_res = mod.parse_request(_request(options={"resolution": 1080}))
    assert mod.plan_target(by_res, 540, 960, 10) == (1080, 1080, 1920)
    assert mod.plan_target(by_res, 960, 540, 10) == (1080, 1920, 1080)


def test_the_long_side_cap_and_even_rounding() -> None:
    capped = mod.parse_request(_request(options={"resolution": 1080, "maxResolution": 1600}))
    _, h, w = mod.plan_target(capped, 540, 960, 1)
    assert max(h, w) <= 1600 and h % 2 == 0 and w % 2 == 0
    odd = mod.parse_request(_request(options={"resolution": 512}))
    _, h, w = mod.plan_target(odd, 333, 501, 1)
    assert h % 2 == 0 and w % 2 == 0


def test_the_limits_refuse_what_would_not_finish() -> None:
    req = mod.parse_request(_request(options={"resolution": 1080}))
    with pytest.raises(mod.ContractError, match="below the input"):
        mod.plan_target(mod.parse_request(_request(options={"resolution": 512})), 720, 1280, 1)
    with pytest.raises(mod.ContractError, match="more than 4x"):
        mod.plan_target(mod.parse_request(_request(options={"resolution": 1000})), 200, 300, 1)
    with pytest.raises(mod.ContractError, match="in total"):
        mod.plan_target(req, 540, 960, 241)
    ok = mod.parse_request(_request(options={"resolution": 2160}))
    with pytest.raises(mod.ContractError):
        mod.plan_target(ok, 1080, 3840, 1)  # an 7680 x 2160 frame
    assert mod.plan_target(ok, 1080, 1920, 1)[1:] == (2160, 3840)  # a single 4K image fits


def test_the_output_pixel_budget_is_about_240_frames_at_1080p() -> None:
    assert mod.MAX_OUTPUT_PIXEL_FRAMES == 240 * 1080 * 1920


# --- Invocation -------------------------------------------------------------


def test_an_image_is_upscaled_and_stored_as_png(s3) -> None:
    engine = FakeEngine()
    ack = mod.handle_invocation(_request(options={"scale": 2}), engine)
    assert ack["schema"] == mod.ACK_SCHEMA and ack["resultUri"] == f"{OUT}result.json"
    data, content_type = s3.put[f"{OUT}output.png"]
    assert content_type == "image/png"
    image = Image.open(io.BytesIO(data))
    assert image.size == (128, 96)
    result = json.loads(s3.put[f"{OUT}result.json"][0])
    assert result["schema"] == mod.RESULT_SCHEMA and result["task"] == "image-upscale"
    out = result["output"]
    assert out["uri"] == f"{OUT}output.png" and out["contentType"] == "image/png"
    assert (out["width"], out["height"], out["frames"]) == (128, 96, 1)
    assert out["sizeBytes"] == len(data) and out["sha256"] == hashlib.sha256(data).hexdigest()
    assert result["input"]["width"] == 64 and result["input"]["frames"] == 1
    assert result["computeSeconds"] >= 0 and "hardware" in result
    assert result["provenance"]["image"] == "seedvr-serving@1.0.0"
    assert engine.pipeline.calls == [
        {"resolution": 96, "max_resolution": 0, "seed": 42, "batch_frames": 1, "overlap": 0,
         "color_fix": "wavelet"}
    ]


def test_a_wrong_sized_result_from_the_model_is_an_error(s3) -> None:
    with pytest.raises(RuntimeError, match="returned"):
        mod.handle_invocation(_request(), FakeEngine(FakePipeline(wrong_size=True)))


def test_an_unreadable_or_oversized_input_is_a_contract_error(s3, monkeypatch) -> None:
    s3.source = b"not an image"
    with pytest.raises(mod.ContractError, match="readable image"):
        mod.handle_invocation(_request(), FakeEngine())
    monkeypatch.setattr(mod, "MAX_INPUT_IMAGE_BYTES", 10)
    s3.source = _png()
    with pytest.raises(mod.ContractError, match="larger than"):
        mod.handle_invocation(_request(), FakeEngine())


def test_an_image_over_the_pixel_limit_is_refused(s3, monkeypatch) -> None:
    monkeypatch.setattr(mod, "MAX_INPUT_IMAGE_PIXELS", 10)
    monkeypatch.setattr(mod.Image, "MAX_IMAGE_PIXELS", None)
    with pytest.raises(mod.ContractError, match="pixels"):
        mod.handle_invocation(_request(), FakeEngine())


def _mp4(frames: int = 7, w: int = 64, h: int = 48, fps: int = 10) -> bytes:
    import tempfile

    path = os.path.join(tempfile.mkdtemp(), "in.mp4")
    writer = mod.Mp4Writer(path, w, h, __import__("fractions").Fraction(fps))
    writer.write(np.random.default_rng(0).integers(0, 255, (frames, h, w, 3), dtype=np.uint8))
    writer.close()
    return pathlib.Path(path).read_bytes()


def test_a_video_is_decoded_upscaled_and_encoded_as_mp4(s3) -> None:
    av = pytest.importorskip("av")
    s3.source = _mp4(7, 64, 48, 10)
    engine = FakeEngine()
    mod.handle_invocation(_request("video-upscale", options={"scale": 2}), engine)
    data, content_type = s3.put[f"{OUT}output.mp4"]
    assert content_type == "video/mp4"
    with av.open(io.BytesIO(data)) as container:
        stream = container.streams.video[0]
        assert (stream.width, stream.height) == (128, 96)
        assert float(stream.average_rate) == 10.0
        assert sum(1 for _ in container.decode(stream)) == 7
    result = json.loads(s3.put[f"{OUT}result.json"][0])
    out = result["output"]
    assert out["contentType"] == "video/mp4" and out["frames"] == 7 and out["fps"] == 10.0
    assert out["durationSeconds"] == 0.7 and out["hasAudio"] is False
    assert result["input"]["frames"] == 7 and result["batches"] == 2
    assert engine.pipeline.calls[0]["batch_frames"] == 5 and engine.pipeline.calls[0]["overlap"] == 2
    with pytest.raises(RuntimeError, match="returned 6 frames for 7"):
        mod.handle_invocation(_request("video-upscale"), FakeEngine(FakePipeline(drop=1)))


def test_a_video_over_the_frame_limit_is_refused(s3, monkeypatch) -> None:
    pytest.importorskip("av")
    s3.source = _mp4(7)
    monkeypatch.setattr(mod, "MAX_FRAMES", 5)
    with pytest.raises(mod.ContractError, match="more than 5 frames"):
        mod.handle_invocation(_request("video-upscale"), FakeEngine())


def test_a_video_over_the_input_pixel_limit_is_refused_before_decoding(s3, monkeypatch) -> None:
    pytest.importorskip("av")
    s3.source = _mp4(3)
    monkeypatch.setattr(mod, "MAX_INPUT_VIDEO_PIXELS", 100)
    with pytest.raises(mod.ContractError, match="input pixels"):
        mod.handle_invocation(_request("video-upscale"), FakeEngine())


def test_garbage_is_not_a_video(s3) -> None:
    pytest.importorskip("av")
    s3.source = b"definitely not a video"
    with pytest.raises(mod.ContractError, match="readable video"):
        mod.handle_invocation(_request("video-upscale"), FakeEngine())


# --- Audio ------------------------------------------------------------------


def _clip_with_audio(
    audio_codec: str | None,
    container_format: str = "mp4",
    frames: int = 10,
    fps: int = 10,
    audio_seconds: float = 1.0,
    rate: int = 48000,
) -> bytes:
    """A small H.264 clip, with a 440 Hz sine in ``audio_codec`` when one is given."""
    import fractions

    av = pytest.importorskip("av")
    if audio_codec is not None and audio_codec not in av.codecs_available:
        pytest.skip(f"this PyAV has no {audio_codec} encoder")
    buf = io.BytesIO()
    with av.open(buf, mode="w", format=container_format) as out:
        video = out.add_stream("libx264", rate=fps)
        video.width, video.height, video.pix_fmt = 64, 48, "yuv420p"
        audio = out.add_stream(audio_codec, rate=rate, layout="mono") if audio_codec else None
        for i in range(frames):
            image = av.VideoFrame.from_ndarray(np.full((48, 64, 3), (i * 20) % 255, np.uint8), format="rgb24")
            for packet in video.encode(image):
                out.mux(packet)
        for packet in video.encode():
            out.mux(packet)
        if audio is not None:
            samples = np.sin(2 * np.pi * 440 * np.arange(int(rate * audio_seconds)) / rate)
            pcm = (samples * 12000).astype(np.int16).reshape(1, -1)
            resampler = av.AudioResampler(
                format=audio.format.name, layout="mono", rate=rate, frame_size=audio.frame_size or 1024
            )
            pos = 0
            while pos < pcm.shape[1]:
                chunk = av.AudioFrame.from_ndarray(pcm[:, pos : pos + 1024], format="s16", layout="mono")
                chunk.sample_rate = rate
                chunk.pts = pos
                chunk.time_base = fractions.Fraction(1, rate)
                for frame in resampler.resample(chunk):
                    for packet in audio.encode(frame):
                        out.mux(packet)
                pos += 1024
            for frame in resampler.resample(None):
                for packet in audio.encode(frame):
                    out.mux(packet)
            for packet in audio.encode():
                out.mux(packet)
    return buf.getvalue()


def _upscale(s3: FakeS3, source: bytes) -> tuple[bytes, dict[str, Any]]:
    s3.source = source
    mod.handle_invocation(_request("video-upscale", options={"scale": 2}), FakeEngine())
    result = json.loads(s3.put[f"{OUT}result.json"][0])
    return s3.put[f"{OUT}output.mp4"][0], result["output"]


def _audio_info(data: bytes) -> tuple[list[str], float, float]:
    """``(audio codec names, audio seconds, video seconds)`` of an MP4."""
    import av

    with av.open(io.BytesIO(data)) as container:
        codecs = [s.codec_context.codec.canonical_name for s in container.streams.audio]
        audio = sum(float(p.duration * p.time_base) for p in container.demux(*container.streams.audio) if p.duration)
    with av.open(io.BytesIO(data)) as container:
        video = container.streams.video[0]
        seconds = sum(1 for _ in container.decode(video)) / float(video.average_rate)
    return codecs, audio, seconds


@pytest.mark.parametrize(
    ("codec", "container_format", "expected"),
    [
        ("aac", "mp4", "aac"),  # copied
        ("libmp3lame", "mp4", "mp3"),  # copied
        ("libopus", "mp4", "opus"),  # copied
        ("pcm_s16le", "matroska", "aac"),  # not an MP4 codec: transcoded
    ],
)
def test_the_inputs_audio_is_carried_into_the_output(s3, codec, container_format, expected) -> None:
    data, out = _upscale(s3, _clip_with_audio(codec, container_format))
    codecs, audio_seconds, video_seconds = _audio_info(data)
    assert codecs == [expected]
    assert out["hasAudio"] is True and out["durationSeconds"] == 1.0
    assert video_seconds == pytest.approx(1.0)
    assert audio_seconds == pytest.approx(video_seconds, abs=0.1)


def test_audio_longer_than_the_video_is_cut_at_the_videos_end(s3) -> None:
    data, out = _upscale(s3, _clip_with_audio("aac", frames=10, fps=10, audio_seconds=3.0))
    _, audio_seconds, video_seconds = _audio_info(data)
    assert out["hasAudio"] is True
    assert audio_seconds == pytest.approx(video_seconds, abs=0.1)


def test_a_transcoded_track_is_cut_at_the_videos_end_too(s3) -> None:
    data, _ = _upscale(s3, _clip_with_audio("pcm_s16le", "matroska", audio_seconds=3.0))
    _, audio_seconds, video_seconds = _audio_info(data)
    assert audio_seconds == pytest.approx(video_seconds, abs=0.1)


def test_a_clip_without_audio_stays_without_audio(s3) -> None:
    data, out = _upscale(s3, _clip_with_audio(None))
    codecs, _, _ = _audio_info(data)
    assert codecs == [] and out["hasAudio"] is False


def test_the_result_names_the_model_variant(s3) -> None:
    s3.source = _png()
    engine = FakeEngine()
    engine.variant = mod.seedvr_config.VARIANTS["7b"]
    mod.handle_invocation(_request(), engine)
    assert json.loads(s3.put[f"{OUT}result.json"][0])["model"] == "seedvr2-7b"
