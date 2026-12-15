"""SeedVR2 video and image super-resolution for the ``seedvr-async`` profile.

SageMaker's container contract: ``GET /ping`` and ``POST /invocations`` on port 8080, run behind
an asynchronous endpoint. The request is ``video.upscale-request.v1``; the upscaled MP4 or PNG
and ``result.json`` go to the request's ``output.resultPrefix`` in S3, and the response is a small
acknowledgement that SageMaker writes to its own output location.

WHAT IT DOES

One clip or one image per request, upscaled by ByteDance's SeedVR2 (the 3B or the 7B, whichever
the staged bundle holds; one diffusion step, see ``seedvr_pipeline.py``). A video is decoded with
PyAV, upscaled batch by batch and encoded as H.264 MP4 at the input's frame rate. The input's
audio streams are carried into the output (``hasAudio`` in the result says whether there are
any): copied packet by packet when the codec fits an MP4 (AAC, MP3, Opus, AC-3, E-AC-3),
otherwise transcoded to AAC. Audio keeps its place against the video and is cut at the output's
end. An image comes back as PNG. The target is a short-side resolution (``options.resolution``)
or a factor (``options.scale``).

WHAT THIS CONTAINER TRUSTS

Only the staged bundle, and only after checking it:

* At start the bundle is verified against ``MEDIALAKE_BUNDLE_DIGEST``; the model directory must
  hold exactly one DiT checkpoint (3B, 7B or 7B sharp) and the VAE, and no Python or pickle file.
* The model code is the vendored, hash-listed copy in ``seedvr2/`` (``UPSTREAM.json``). Nothing
  is downloaded: the Hub is offline for the whole process, no repository code runs, and no
  pickle is loaded (the text embeddings are tensors inside the DiT ``.safetensors``).
* The request is validated against hard limits (frames, pixels, bytes) before the GPU is used.

The device is CUDA and is checked at start.
"""

from __future__ import annotations

import fractions
import hashlib
import heapq
import io
import json
import logging
import os
import pathlib
import tempfile
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# Set before anything can import huggingface_hub, diffusers or tqdm.
for _name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE"):
    os.environ[_name] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ["TQDM_DISABLE"] = "1"
os.environ.setdefault("HF_HOME", "/tmp/hf-home")

import boto3  # noqa: E402
import numpy as np  # noqa: E402
import seedvr_config  # noqa: E402
from PIL import Image  # noqa: E402

PORT = 8080
IMAGE_ID = "seedvr-serving"
IMAGE_VERSION = "1.0.0"
REQUEST_SCHEMA = "video.upscale-request.v1"
RESULT_SCHEMA = "video.upscale-result.v1"
ACK_SCHEMA = "video.model-ack.v1"
MODEL_DIR = pathlib.Path(os.environ.get("SM_MODEL_DIR", "/opt/ml/model"))
DEVICE = os.environ.get("SEEDVR_DEVICE", "cuda")

#: The 3B bundle's files (the repository's own paths). A bundle must be exactly the two files of
#: one variant in ``seedvr_config.VARIANTS``; anything else is refused.
BUNDLE_FILES = seedvr_config.VARIANTS["3b"].files
#: Audio codecs an MP4 can carry; their packets are copied. Any other audio is transcoded to AAC.
MP4_AUDIO_CODECS = frozenset({"aac", "mp3", "opus", "ac3", "eac3"})
#: Sample rates the AAC encoder accepts; other rates are resampled to 48 kHz before encoding.
AAC_RATES = frozenset({8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 64000, 88200, 96000})
#: The platform's bundle manifest, staged beside the weights and verified before this check.
BUNDLE_MANIFEST = "_bundle.json"
#: Files that could carry code or a pickle; none may be staged.
REFUSED_SUFFIXES = (".py", ".pt", ".pth", ".bin", ".ckpt", ".pkl", ".pickle")
#: The newest PyTorch the vendored code is checked on: from 2.9 a cuDNN Conv3d memory bug needs a
#: workaround the replaced ``compatibility`` module does not carry.
MAX_TORCH = (2, 8)

#: Limits shared with the worker's contract adapter (``seedvr-async.ts``; a test pins them).
TASKS = ("video-upscale", "image-upscale")
MIN_RESOLUTION = 64
MAX_RESOLUTION = 2160
MAX_LONG_SIDE = 3840
MIN_SCALE = 1.0
MAX_SCALE = 4.0
MAX_FRAMES = 240
MAX_FPS = 60
MAX_INPUT_VIDEO_PIXELS = 1920 * 1080
MAX_INPUT_IMAGE_PIXELS = 4096 * 4096
MAX_OUTPUT_FRAME_PIXELS = 3840 * 2160
#: Output pixels summed over all frames: bounds a job's GPU time (about 240 frames at 1080p).
MAX_OUTPUT_PIXEL_FRAMES = 240 * 1920 * 1080
MAX_INPUT_VIDEO_BYTES = 200 * 1024 * 1024
MAX_INPUT_IMAGE_BYTES = 30 * 1024 * 1024
MAX_OUTPUT_BYTES = 200 * 1024 * 1024
COLOR_FIXES = ("wavelet", "adain", "none")
BATCH_FRAMES = 5
OVERLAP_FRAMES = 2
DEFAULT_SEED = 42
Image.MAX_IMAGE_PIXELS = MAX_INPUT_IMAGE_PIXELS

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(IMAGE_ID)
s3 = boto3.client("s3")


class ContractError(ValueError):
    """The request is wrong; answered 422 and never retried."""


class ModelRefused(RuntimeError):
    """The staged model is outside what this image serves; the container refuses to start."""


# --- Model checks -----------------------------------------------------------


def check_model_dir(model_dir: pathlib.Path) -> seedvr_config.Variant:
    """The bundle holds exactly one variant's two checkpoints, and nothing that could run.

    Returns the variant the DiT checkpoint belongs to.
    """
    # The platform stages its bundle manifest beside the weights (model_bundle verifies it first).
    files = {
        p.relative_to(model_dir).as_posix() for p in model_dir.rglob("*") if p.is_file()
    } - {BUNDLE_MANIFEST}
    refused = sorted(f for f in files if f.lower().endswith(REFUSED_SUFFIXES))
    if refused:
        raise ModelRefused(f"the model directory holds code or pickle files: {refused[:5]}")
    variant = seedvr_config.variant_for_files(files)
    if variant is None:
        expected = sorted(v.name + ": " + ", ".join(sorted(v.files)) for v in seedvr_config.VARIANTS.values())
        raise ModelRefused(f"the model directory holds {sorted(files)}, expected one of {expected}")
    return variant


def check_torch(version: str) -> None:
    parts = version.split("+")[0].split(".")
    if tuple(int(p) for p in parts[:2]) > MAX_TORCH:
        raise ModelRefused(f"PyTorch {version} is newer than the {MAX_TORCH} this code is checked on")


# --- Request ----------------------------------------------------------------


def _parse_s3_uri(uri: Any) -> tuple[str, str]:
    if not isinstance(uri, str) or not uri.startswith("s3://") or "/" not in uri[5:]:
        raise ContractError(f"not a usable s3:// URI: {uri!r}")
    bucket, key = uri[5:].split("/", 1)
    if not bucket or not key:
        raise ContractError(f"not a usable s3:// URI: {uri!r}")
    return bucket, key


def _int(options: dict, name: str, low: int, high: int) -> int | None:
    value = options.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ContractError(f"options.{name} must be an integer in [{low}, {high}]")
    return value


def parse_request(body: bytes) -> dict[str, Any]:
    """Validate the shape before S3 or the GPU is touched (sizes are checked on the media)."""
    try:
        req = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContractError(f"the request is not JSON: {exc}") from exc
    if not isinstance(req, dict) or req.get("schema") != REQUEST_SCHEMA:
        raise ContractError(f"schema must be {REQUEST_SCHEMA}")
    job_id = req.get("jobId")
    if not isinstance(job_id, str) or not job_id:
        raise ContractError("jobId is required")
    inp = req.get("input")
    if not isinstance(inp, dict):
        raise ContractError("input is required")
    task = inp.get("task")
    if task not in TASKS:
        raise ContractError(f"input.task must be one of {list(TASKS)}")
    uri_field = "videoUri" if task == "video-upscale" else "imageUri"
    other = "imageUri" if task == "video-upscale" else "videoUri"
    if other in inp:
        raise ContractError(f"input.{other} does not belong to {task}")
    source = inp.get(uri_field)
    _parse_s3_uri(source)
    options = req.get("options") or {}
    if not isinstance(options, dict):
        raise ContractError("options must be an object")
    unknown = sorted(set(options) - {"resolution", "scale", "maxResolution", "seed", "colorFix"})
    if unknown:
        raise ContractError(f"unknown options: {unknown}")
    resolution = _int(options, "resolution", MIN_RESOLUTION, MAX_RESOLUTION)
    scale = options.get("scale")
    if scale is not None and (
        isinstance(scale, bool)
        or not isinstance(scale, (int, float))
        or not MIN_SCALE <= scale <= MAX_SCALE
    ):
        raise ContractError(f"options.scale must be a number in [{MIN_SCALE}, {MAX_SCALE}]")
    if (resolution is None) == (scale is None):
        raise ContractError("give exactly one of options.resolution and options.scale")
    color_fix = options.get("colorFix", "wavelet")
    if color_fix not in COLOR_FIXES:
        raise ContractError(f"options.colorFix must be one of {list(COLOR_FIXES)}")
    output = req.get("output")
    prefix = output.get("resultPrefix") if isinstance(output, dict) else None
    bucket, key_prefix = _parse_s3_uri(prefix if isinstance(prefix, str) else "")
    return {
        "job_id": job_id,
        "task": task,
        "source": source,
        "resolution": resolution,
        "scale": float(scale) if scale is not None else None,
        "max_resolution": _int(options, "maxResolution", MIN_RESOLUTION, MAX_LONG_SIDE) or 0,
        "seed": _int(options, "seed", 0, 2**32 - 1) if "seed" in options else DEFAULT_SEED,
        "color_fix": color_fix,
        "out_bucket": bucket,
        "out_prefix": key_prefix.rstrip("/"),
    }


def plan_target(req: dict[str, Any], height: int, width: int, frames: int) -> tuple[int, int, int]:
    """``(resolution, out_height, out_width)`` for a clip, or a ``ContractError``.

    The same arithmetic as :meth:`seedvr_pipeline.Engine.target_size` (kept here so the checks
    run without PyTorch): the short side is scaled to ``resolution``, the long side capped at
    ``maxResolution``, both rounded down to even numbers.
    """
    short = min(height, width)
    resolution = req["resolution"] or round(short * req["scale"])
    if not MIN_RESOLUTION <= resolution <= MAX_RESOLUTION:
        raise ContractError(
            f"the target short side {resolution} is outside [{MIN_RESOLUTION}, {MAX_RESOLUTION}]"
        )
    if resolution < short:
        raise ContractError(
            f"this upscales: the target short side {resolution} is below the input's {short}"
        )
    if resolution > short * MAX_SCALE:
        raise ContractError(
            f"the target short side {resolution} is more than {MAX_SCALE:g}x the input's {short}"
        )
    ratio = resolution / short
    out_h, out_w = round(height * ratio), round(width * ratio)
    if req["max_resolution"] and max(out_h, out_w) > req["max_resolution"]:
        shrink = req["max_resolution"] / max(out_h, out_w)
        out_h, out_w = round(out_h * shrink), round(out_w * shrink)
    out_h, out_w = (out_h // 2) * 2, (out_w // 2) * 2
    if max(out_h, out_w) > MAX_LONG_SIDE:
        raise ContractError(f"the output {out_w}x{out_h} has a side above {MAX_LONG_SIDE}")
    if out_h * out_w > MAX_OUTPUT_FRAME_PIXELS:
        raise ContractError(f"the output {out_w}x{out_h} exceeds {MAX_OUTPUT_FRAME_PIXELS} pixels")
    if out_h * out_w * frames > MAX_OUTPUT_PIXEL_FRAMES:
        raise ContractError(
            f"{frames} frames of {out_w}x{out_h} exceed {MAX_OUTPUT_PIXEL_FRAMES} output pixels "
            "in total; shorten the clip or lower the target"
        )
    return resolution, out_h, out_w


# --- Media ------------------------------------------------------------------


def _read_object(uri: str, limit: int, what: str) -> bytes:
    bucket, key = _parse_s3_uri(uri)
    head = s3.head_object(Bucket=bucket, Key=key)
    if int(head.get("ContentLength", 0)) > limit:
        raise ContractError(f"the input {what} is larger than {limit} bytes")
    raw = s3.get_object(Bucket=bucket, Key=key)["Body"].read(limit + 1)
    if len(raw) > limit:
        raise ContractError(f"the input {what} is larger than {limit} bytes")
    return raw


def load_image(raw: bytes) -> np.ndarray:
    """``[1, H, W, 3]`` uint8 from image bytes."""
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ContractError(f"the input is not a readable image: {exc}") from exc
    rgb = np.asarray(image.convert("RGB"))
    if rgb.shape[0] * rgb.shape[1] > MAX_INPUT_IMAGE_PIXELS:
        raise ContractError(f"the input image exceeds {MAX_INPUT_IMAGE_PIXELS} pixels")
    return rgb[None]


def load_video(raw: bytes) -> tuple[np.ndarray, fractions.Fraction]:
    """``([T, H, W, 3] uint8, frame rate)`` from MP4 (or any FFmpeg-readable) bytes."""
    import av  # noqa: PLC0415 - PyAV bundles FFmpeg

    try:
        container = av.open(io.BytesIO(raw))
    except av.error.FFmpegError as exc:
        raise ContractError(f"the input is not a readable video: {exc}") from exc
    with container:
        if not container.streams.video:
            raise ContractError("the input has no video stream")
        stream = container.streams.video[0]
        rate = fractions.Fraction(stream.average_rate or stream.guessed_rate or 0)
        if not 0 < rate <= MAX_FPS:
            raise ContractError(f"the frame rate {float(rate)} is outside (0, {MAX_FPS}]")
        if stream.width * stream.height > MAX_INPUT_VIDEO_PIXELS:
            raise ContractError(
                f"{stream.width}x{stream.height} exceeds {MAX_INPUT_VIDEO_PIXELS} input pixels"
            )
        frames: list[np.ndarray] = []
        try:
            for frame in container.decode(stream):
                if len(frames) >= MAX_FRAMES:
                    raise ContractError(f"the input has more than {MAX_FRAMES} frames")
                frames.append(frame.to_ndarray(format="rgb24"))
        except av.error.FFmpegError as exc:
            raise ContractError(f"the input video could not be decoded: {exc}") from exc
    if not frames:
        raise ContractError("the input video has no frames")
    return np.stack(frames), rate


def png_bytes(frame: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(frame).save(buf, format="PNG", optimize=True)
    return buf.getvalue()


class Mp4Writer:
    """H.264 (yuv420p, CRF 18) MP4 written chunk by chunk to a temporary file."""

    def __init__(self, path: str, width: int, height: int, rate: fractions.Fraction) -> None:
        import av  # noqa: PLC0415

        self.container = av.open(path, mode="w", options={"movflags": "+faststart"})
        self.stream = self.container.add_stream("libx264", rate=rate)
        self.stream.width, self.stream.height = width, height
        self.stream.pix_fmt = "yuv420p"
        self.stream.options = {"crf": "18", "preset": "medium"}
        self.frames = 0
        self._av = av

    def write(self, chunk: np.ndarray) -> None:
        for frame in chunk:
            video = self._av.VideoFrame.from_ndarray(frame, format="rgb24")
            for packet in self.stream.encode(video):
                self.container.mux(packet)
            self.frames += 1

    def close(self) -> None:
        for packet in self.stream.encode():
            self.container.mux(packet)
        self.container.close()


# --- Audio ------------------------------------------------------------------


class _CopyTrack:
    """An input audio stream whose packets are copied into the MP4 as they are."""

    def __init__(self, out_stream: Any) -> None:
        self.out = out_stream

    def packets(self, packet: Any, offset: float, duration: float) -> Iterator[tuple[float, Any]]:
        if packet.dts is None:  # the demuxer's flush marker
            return
        base = packet.time_base
        start = float((packet.pts if packet.pts is not None else packet.dts) * base) - offset
        length = float((packet.duration or 0) * base)
        if start >= duration or start + length <= 0:
            return
        delta = round(offset / base)
        packet.dts -= delta
        if packet.pts is not None:
            packet.pts -= delta
        packet.stream = self.out
        yield float(packet.dts * base), packet

    def finish(self) -> Iterator[tuple[float, Any]]:
        return iter(())


class _AacTrack:
    """An input audio stream decoded, resampled and encoded as AAC into the MP4."""

    def __init__(self, out: Any, source: Any) -> None:
        import av  # noqa: PLC0415

        ctx = source.codec_context
        self.rate = ctx.sample_rate if ctx.sample_rate in AAC_RATES else 48000
        # the input may carry no named layout ("1 channels"); pick one by channel count
        layout = {1: "mono", 2: "stereo", 6: "5.1", 8: "7.1"}.get(ctx.layout.nb_channels, "stereo")
        self.out = out.add_stream("aac", rate=self.rate, layout=layout)
        self.resampler = av.AudioResampler(format="fltp", layout=layout, rate=self.rate)
        self.samples = 0
        self.started = False

    def _encode(self, frames: list[Any]) -> Iterator[tuple[float, Any]]:
        for frame in frames:
            frame.pts = self.samples
            frame.time_base = fractions.Fraction(1, self.rate)
            self.samples += frame.samples
            for packet in self.out.encode(frame):
                yield float(packet.dts * packet.time_base), packet

    def packets(self, packet: Any, offset: float, duration: float) -> Iterator[tuple[float, Any]]:
        for frame in packet.decode():
            base = frame.time_base or packet.time_base
            start = float(frame.pts * base) - offset if frame.pts is not None else 0.0
            length = frame.samples / frame.sample_rate
            if start >= duration or start + length <= 0:
                continue
            if not self.started:
                # shortcut: audio that starts before the video is cut at zero rather than
                # trimmed to the sample; one that starts late keeps its delay.
                self.samples = max(0, round(start * self.rate))
                self.started = True
            yield from self._encode(self.resampler.resample(frame))

    def finish(self) -> Iterator[tuple[float, Any]]:
        yield from self._encode(self.resampler.resample(None))
        for packet in self.out.encode(None):
            yield float(packet.dts * packet.time_base), packet


def _seconds(value: int | None, base: Any) -> float:
    return float(value * base) if value is not None and base is not None else 0.0


def _audio_items(src: Any, tracks: dict[int, Any], offset: float, duration: float) -> Iterator[tuple[float, Any]]:
    for packet in src.demux(*list(src.streams.audio)):
        yield from tracks[packet.stream.index].packets(packet, offset, duration)
    for track in tracks.values():
        yield from track.finish()


def _write_with_audio(
    video_path: str, source: bytes, out_path: str, duration: float, transcode_all: bool
) -> int:
    import av  # noqa: PLC0415

    with (
        av.open(io.BytesIO(source)) as src,
        av.open(video_path) as video,
        av.open(out_path, mode="w", options={"movflags": "+faststart"}) as out,
    ):
        in_video = src.streams.video[0]
        # Audio stays where it was against the video: shift both by the input's video start.
        offset = _seconds(in_video.start_time, in_video.time_base)
        v_stream = video.streams.video[0]
        out_video = out.add_stream_from_template(v_stream)
        tracks: dict[int, Any] = {}
        for stream in src.streams.audio:
            if not transcode_all and stream.codec_context.codec.canonical_name in MP4_AUDIO_CODECS:
                tracks[stream.index] = _CopyTrack(out.add_stream_from_template(stream))
            else:
                tracks[stream.index] = _AacTrack(out, stream)

        def video_items() -> Iterator[tuple[float, Any]]:
            for packet in video.demux(v_stream):
                if packet.dts is None:
                    continue
                packet.stream = out_video
                yield float(packet.dts * packet.time_base), packet

        for _, packet in heapq.merge(
            video_items(), _audio_items(src, tracks, offset, duration), key=lambda item: item[0]
        ):
            out.mux(packet)
        return len(tracks)


def add_audio(video_path: str, source: bytes, out_path: str, duration: float) -> int:
    """Write ``out_path``: the encoded video plus the input's audio. Returns the audio streams.

    Zero when the input has none (``out_path`` is then not written and ``video_path`` is the
    output) or when none could be carried. Audio is copied when its codec fits an MP4 and
    transcoded to AAC otherwise; if a copy is refused by the muxer, every stream is transcoded.
    Packets starting at or after ``duration`` (the output video's length) are dropped, so a
    clip the model shortened does not keep a long audio tail.
    """
    import av  # noqa: PLC0415

    with av.open(io.BytesIO(source)) as src:
        if not src.streams.audio:
            return 0
    for transcode_all in (False, True):
        try:
            return _write_with_audio(video_path, source, out_path, duration, transcode_all)
        except (av.error.FFmpegError, ValueError) as exc:
            logger.warning("audio mux failed (transcode all: %s): %s", transcode_all, exc)
    logger.error("the input's audio could not be carried over; the output has none")
    return 0


# --- Engine -----------------------------------------------------------------


class Engine:
    """The loaded pipeline and a lock (one GPU, one job)."""

    def __init__(self, pipeline: Any, torch_mod: Any, variant: seedvr_config.Variant) -> None:
        self.pipeline = pipeline
        self.variant = variant
        self.torch = torch_mod
        self.lock = threading.Lock()

    @classmethod
    def load(cls, model_dir: pathlib.Path) -> Engine:
        variant = check_model_dir(model_dir)
        import torch  # noqa: PLC0415 - heavy, and only after the checks

        check_torch(torch.__version__)
        if DEVICE == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA is not available; refusing to serve SeedVR2 on CPU")
        import seedvr_pipeline  # noqa: PLC0415

        pipeline = seedvr_pipeline.Engine.load(str(model_dir), device=DEVICE, variant=variant)
        logger.info("loaded %s on %s", variant.model, DEVICE)
        return cls(pipeline, torch, variant)


def host_memory_bytes() -> int:
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def hardware_report() -> dict[str, Any]:
    """The machine this container runs on (the worker prices the job at that instance)."""
    name: str | None = None
    count = 0
    per_gpu = 0
    try:
        import torch  # noqa: PLC0415

        if DEVICE == "cuda" and torch.cuda.is_available():
            count = torch.cuda.device_count()
            props = torch.cuda.get_device_properties(0)
            name, per_gpu = props.name, int(props.total_memory)
    except Exception:  # noqa: BLE001 - a report that cannot be had must not fail the job
        pass
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            host = next(
                int(line.split()[1]) * 1024 for line in handle if line.startswith("MemTotal:")
            )
    except (OSError, StopIteration, ValueError):
        host = host_memory_bytes()
    return {"gpuName": name, "gpuCount": count, "gpuMemoryBytes": per_gpu, "hostMemoryBytes": host}


# --- Request handling -------------------------------------------------------


def handle_invocation(body: bytes, engine: Engine) -> dict[str, Any]:
    req = parse_request(body)
    video = req["task"] == "video-upscale"
    raw = _read_object(
        req["source"],
        MAX_INPUT_VIDEO_BYTES if video else MAX_INPUT_IMAGE_BYTES,
        "video" if video else "image",
    )
    if video:
        frames, rate = load_video(raw)
    else:
        frames, rate = load_image(raw), fractions.Fraction(0)
    total, height, width = frames.shape[0], frames.shape[1], frames.shape[2]
    resolution, out_h, out_w = plan_target(req, height, width, total)
    batches = seedvr_config.estimated_batches(total, BATCH_FRAMES, OVERLAP_FRAMES)
    logger.info(
        "job %s: %s %dx%d x %d frames -> %dx%d (%d batches)",
        req["job_id"], req["task"], width, height, total, out_w, out_h, batches,
    )
    out_dir = tempfile.mkdtemp(prefix="seedvr-")
    out_path = os.path.join(out_dir, "video.mp4")
    written = 0
    still = None
    writer = Mp4Writer(out_path, out_w, out_h, rate) if video else None
    with engine.lock:
        started = time.monotonic()
        try:
            for chunk in engine.pipeline.upscale(
                frames,
                resolution=resolution,
                max_resolution=req["max_resolution"],
                seed=req["seed"],
                batch_frames=BATCH_FRAMES if video else 1,
                overlap=OVERLAP_FRAMES if video else 0,
                color_fix=req["color_fix"],
                progress=lambda done, of: logger.info("batch %d/%d", done, of),
            ):
                if chunk.shape[1:3] != (out_h, out_w):
                    raise RuntimeError(
                        f"the model returned {chunk.shape[2]}x{chunk.shape[1]}, not {out_w}x{out_h}"
                    )
                written += chunk.shape[0]
                if writer is not None:
                    writer.write(chunk)
                else:
                    still = chunk[0]
        finally:
            if writer is not None:
                writer.close()
        compute_seconds = round(time.monotonic() - started, 3)
    if written != total:
        raise RuntimeError(f"the model returned {written} frames for {total}")
    audio_streams = 0
    seconds = 0
    if video:
        # The output is as long as the frames the model returned, at the input's frame rate.
        seconds = round(total / float(rate), 3)
        final_path = os.path.join(out_dir, "out.mp4")
        audio_streams = add_audio(out_path, raw, final_path, written / float(rate))
        data = pathlib.Path(final_path if audio_streams else out_path).read_bytes()
        name, content_type = "output.mp4", "video/mp4"
    else:
        data = png_bytes(still)
        name, content_type = "output.png", "image/png"
    if len(data) > MAX_OUTPUT_BYTES:
        raise ContractError(f"the output is {len(data)} bytes, above {MAX_OUTPUT_BYTES}")
    key = f"{req['out_prefix']}/{name}"
    s3.put_object(Bucket=req["out_bucket"], Key=key, Body=data, ContentType=content_type)
    result = {
        "schema": RESULT_SCHEMA,
        "task": req["task"],
        "family": "seedvr2",
        "model": engine.variant.model,
        "input": {
            "width": width, "height": height, "frames": total,
            "fps": float(rate) if video else 0, "durationSeconds": seconds,
        },
        "output": {
            "uri": f"s3://{req['out_bucket']}/{key}",
            "contentType": content_type,
            "width": out_w, "height": out_h, "frames": written,
            "fps": float(rate) if video else 0, "durationSeconds": seconds,
            "hasAudio": audio_streams > 0,
            "sizeBytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        },
        "resolution": resolution,
        "seed": req["seed"],
        "colorFix": req["color_fix"],
        "batches": batches,
        "computeSeconds": compute_seconds,
        "hardware": hardware_report(),
        "provenance": {
            "image": f"{IMAGE_ID}@{IMAGE_VERSION}",
            "bundleDigest": os.environ.get("MEDIALAKE_BUNDLE_DIGEST", ""),
        },
    }
    result_key = f"{req['out_prefix']}/result.json"
    s3.put_object(
        Bucket=req["out_bucket"],
        Key=result_key,
        Body=json.dumps(result).encode("utf-8"),
        ContentType="application/json",
    )
    return {
        "schema": ACK_SCHEMA,
        "resultUri": f"s3://{req['out_bucket']}/{result_key}",
        "summary": {"frames": written, "computeSeconds": compute_seconds},
    }


# --- HTTP -------------------------------------------------------------------


def make_handler(engine: Engine) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
            logger.info(fmt, *args)

        def _respond(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/ping":
                self._respond(200, {"status": "ok", "family": "seedvr2"})
            else:
                self._respond(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/invocations":
                self._respond(404, {"error": "not found"})
                return
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                self._respond(200, handle_invocation(body, engine))
            except ContractError as exc:
                logger.warning("contract error: %s", exc)
                self._respond(422, {"error": str(exc), "code": "CONTRACT_ERROR"})
            except Exception as exc:  # noqa: BLE001 - must not kill the server
                logger.exception("upscaling failed")
                self._respond(500, {"error": str(exc), "code": "UPSCALE_FAILED"})

    return _Handler


def main() -> None:
    # Verified before anything loads, so a wrong bundle fails the endpoint at deploy time
    # instead of failing every job.
    import model_bundle  # noqa: PLC0415 - copied beside this file by the Dockerfile

    verified = model_bundle.verify_from_env(MODEL_DIR)
    logger.info("bundle verified: %d files", len(verified))
    engine = Engine.load(MODEL_DIR)
    logger.info("ready; listening on :%d", PORT)
    ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(engine)).serve_forever()  # noqa: S104


if __name__ == "__main__":
    main()
