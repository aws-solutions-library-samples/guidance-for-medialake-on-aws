"""MOSS-Transcribe-Diarize serving container — self-hosted speech models, phase 1.

Same container interface as demucs-serving (``/ping`` + ``/invocations`` on 8080) and the
same ``audio.model-request.v1`` contract, so the transport, the async job lifecycle and the
transcription node do not change. What this one does is transcribe-and-diarize one window of
audio in a single autoregressive pass and write a ``speech-transcript.v1`` document.

What lives here vs. in moss_core
--------------------------------
This module owns the two things a CPU test cannot cover: loading the model/processor once
from the mount and running inference. Everything that is arithmetic or string handling —
the token budget, the window→asset timeline offset, lifting acoustic events out of text, and
assembling the document — is in ``moss_core`` and is unit-tested without torch. The split is
deliberate: the parts that are expensive to get wrong are the ones a cheap test can pin.

Offline and verified
---------------------
Weights and the three remote-code files are staged to ``SM_MODEL_DIR`` by
publish_audio_models.py; ``HF_HUB_OFFLINE`` / ``TRANSFORMERS_OFFLINE`` are set so nothing is
ever fetched. Before the listener opens, the SHA-256 of the three remote-code ``.py`` files
and ``config.json`` is checked against the reviewed pins and the container fails closed on a
mismatch — remote code that does not match what was reviewed must never execute.

One region per call
--------------------
``input.regions`` addresses a window. Exactly zero or one region is accepted: zero means the
whole file, one means that span. More than one is refused rather than concatenated —
stitching disjoint audio into one timeline would fabricate cues. The window's asset-time
start is added back to every timestamp by moss_core, so the document is in asset time.

Logs carry ids, durations and counts only — never transcript text, prompts or URLs.

"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import pathlib
import resource
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import boto3
import moss_core

# soundfile is imported lazily inside the functions that use it: the module must import in
# CPU test and lint environments where only the model-free path is exercised, and libsndfile
# is present only in the built image.

PORT = 8080

#: Where SageMaker mounts the staged model bundle (publish_audio_models.py's output).
MODEL_DIR = pathlib.Path(os.environ.get("SM_MODEL_DIR", "/opt/ml/model"))
#: bf16 + sdpa, matching the spec and the model card's reference recipe.
PRECISION = "bf16"
ATTN_IMPL = "sdpa"
#: Set from the image manifest at build time; recorded in provenance.
IMAGE_VERSION = os.environ.get("IMAGE_VERSION", "moss-transcribe-diarize-serving/1.0.0")


#: The digest of the image this process runs in, if the deployment injects it. NOT the
#: base DLC's digest (that is BASE_IMAGE_DIGEST, a build input): an image cannot know its
#: own digest, so provenance reports null rather than the base image under the wrong name.
def container_digest_from_env(environ: Any = os.environ) -> str:
    """The ``sha256:...`` digest of the image this process runs in, or ``""``.

    Read from ``SERVING_IMAGE_URI`` — the digest-pinned ``<repo>@sha256:...`` reference
    SageMakerModel passes, resolved at deploy time from the same SSM parameter the endpoint
    is started from — so it always names the running image and follows a rebuild with no
    code change. An explicit ``CONTAINER_DIGEST`` wins. NOT the base DLC's digest
    (``BASE_IMAGE_DIGEST``, a build input). Anything unparseable yields ``""`` and provenance
    reports null rather than a wrong value.
    """
    explicit = str(environ.get("CONTAINER_DIGEST", "")).strip()
    if explicit:
        return explicit
    uri = str(environ.get("SERVING_IMAGE_URI", "")).strip()
    _, sep, digest = uri.partition("@")
    if sep and digest.startswith("sha256:") and len(digest) == len("sha256:") + 64:
        return digest
    return ""


CONTAINER_DIGEST = container_digest_from_env()

#: The remote-code files and config whose bytes are reviewed as source before deploy
#: Verified against these pins at startup; a mismatch fails the container.
#: Mirrors AUDIO_MODELS["moss-transcribe-diarize-0-9b"] — kept here so the container can
#: refuse to run unreviewed code even if the mount is wrong.
REMOTE_CODE_DIGESTS: dict[str, str] = {
    "configuration_moss_transcribe_diarize.py": (
        "b4d12b0f4609af69b61c2fe3aa5fbaf476af22278369e4540745bc47d1d37892"
    ),
    "modeling_moss_transcribe_diarize.py": (
        "a01da90fe1f7cb88942b8c56f443e7b4ecd307ed4b4c356ac08d7503dd7422c1"
    ),
    "processing_moss_transcribe_diarize.py": (
        "6f228d22d9379e2f6a6830b18ce7336b22da8267547e96e65545d871d7f48766"
    ),
    "config.json": "2b2b7a6e61334152bdd7ecf8a4da3073b4940a097e193d1d2b22093e77535234",
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("moss-transcribe-diarize-serving")
s3 = boto3.client("s3")

#: Populated once by _load_model(); the HTTP handler reads them.
_MODEL: Any = None
_PROCESSOR: Any = None

#: One generation at a time on the single GPU. SageMakerModel configures every async
#: endpoint with max_concurrent_invocations_per_instance=2 and the server is threaded, so two
#: windows can arrive together; two concurrent long-form generations on one 24 GB A10G would
#: compete for KV-cache memory (OOM risk) and the per-request peak-memory stats would be
#: reset and read across each other. Serialising keeps both the GPU and the metrics honest;
#: the second request's S3 download and decode still overlap with the first's generation.
_INFERENCE_LOCK = threading.Lock()


class ContractError(ValueError):
    """The request does not satisfy audio.model-request.v1."""


class ModelError(RuntimeError):
    """The model load or inference failed. Distinct from a contract fault so the
    transport's error taxonomy can tell a caller mistake from a model failure."""


_CHUNK = 1024 * 1024


def _sha256_of(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    if not uri.startswith("s3://") or "/" not in uri[5:]:
        raise ContractError("input.audioUri must be a usable s3:// URI")
    bucket, _, key = uri[5:].partition("/")
    return bucket, key


def verify_remote_code(model_dir: pathlib.Path = MODEL_DIR) -> None:
    """Fail closed unless the remote code and config match the reviewed pins.

    ``trust_remote_code=True`` executes ``modeling_``/``processing_``/``configuration_`` from
    the mount; running an unverified version of any of them is exactly the risk review exists
    to remove. Checked before the model is loaded, so unreviewed code never imports.
    """
    for filename, expected in REMOTE_CODE_DIGESTS.items():
        path = model_dir / filename
        if not path.is_file():
            raise ModelError(
                f"remote-code file {filename} is missing from the model mount — the bundle "
                "was not produced by publish_audio_models.py, so its code cannot be verified"
            )
        actual = _sha256_of(path)
        if actual != expected:
            raise ModelError(
                f"{filename} does not match its reviewed digest; refusing to execute "
                "unreviewed remote code"
            )
        logger.info("remote-code %s verified (sha256 %s)", filename, actual[:12])


def prepare_modules_cache(environ: Any = os.environ) -> pathlib.Path:
    """Give transformers a fresh, private directory for ``trust_remote_code`` modules.

    ``trust_remote_code`` copies the model's ``*_moss_transcribe_diarize.py`` into
    ``HF_MODULES_CACHE`` (default ``$HF_HOME/modules``) and imports them from there.
    ``HF_HOME`` is the read-only model mount on purpose (downloads must fail), so the
    default crashes the container with ``Read-only file system: /opt/ml/model/modules``
    — observed on the first GPU start. A new empty 0700 directory per process means the
    only code that can land there is what transformers copies from the verified mount,
    and :func:`verify_cached_modules` checks that copy again before anything runs.
    Must run before ``transformers`` is imported: the path is read at import time.
    """
    cache = pathlib.Path(tempfile.mkdtemp(prefix="hf-modules-"))
    cache.chmod(0o700)
    environ["HF_MODULES_CACHE"] = str(cache)
    return cache


def verify_cached_modules(cache: pathlib.Path) -> None:
    """Fail closed unless every copied remote-code module matches its reviewed digest."""
    copied = [p for p in cache.rglob("*.py") if p.name in REMOTE_CODE_DIGESTS]
    if not copied:
        raise ModelError(f"no remote-code modules were materialised under {cache}")
    for path in copied:
        if _sha256_of(path) != REMOTE_CODE_DIGESTS[path.name]:
            raise ModelError(
                f"cached module {path.name} does not match its reviewed digest; refusing to run"
            )
    logger.info("remote-code module cache verified (%d file(s))", len(copied))


def _load_model() -> None:
    """Load model + processor once from the mount, offline, in bf16 with sdpa."""
    global _MODEL, _PROCESSOR
    verify_remote_code()
    modules_cache = prepare_modules_cache()

    import torch
    from moss_transcribe_diarize.inference_utils import resolve_device
    from transformers import AutoModelForCausalLM, AutoProcessor

    device = resolve_device("auto")
    if device.type != "cuda":
        # A GPU endpoint that silently loaded on CPU would report success and then take
        # tens of minutes per window. Name the condition loudly.
        raise ModelError("CUDA is not available; MOSS requires a GPU endpoint")

    logger.info(
        "loading model from mount (device %s, precision %s, attn %s)",
        device.type,
        PRECISION,
        ATTN_IMPL,
    )
    model = (
        AutoModelForCausalLM.from_pretrained(
            str(MODEL_DIR),
            trust_remote_code=True,
            local_files_only=True,
            dtype="auto",
            attn_implementation=ATTN_IMPL,
        )
        .to(dtype=torch.bfloat16)
        .to(device)
        .eval()
    )
    processor = AutoProcessor.from_pretrained(
        str(MODEL_DIR), trust_remote_code=True, local_files_only=True
    )
    # The modules transformers copied and imported are re-checked: the mount was verified,
    # this is the code that actually ran.
    verify_cached_modules(modules_cache)
    _MODEL = model
    _PROCESSOR = processor
    logger.info("model ready")


def _artifact_sha256_map() -> dict[str, str]:
    """The reviewed remote-code + config digests, for the document's provenance."""
    return dict(moss_core_digests())


def moss_core_digests() -> dict[str, str]:
    return REMOTE_CODE_DIGESTS


def _effective_config(seconds: float, budget: int, language: str | None, profile: str) -> dict:
    """The config whose hash goes in provenance — everything that shapes the output."""
    return {
        "precision": PRECISION,
        "attn_implementation": ATTN_IMPL,
        "do_sample": False,
        "max_new_tokens": budget,
        "audio_seconds": round(seconds, 3),
        "language": language,
        "profile": profile,
        "model_revision": moss_core.MODEL_REVISION,
        "code_revision": moss_core.CODE_REVISION,
    }


def _read_region(local_wav: pathlib.Path, regions: list[dict]) -> tuple[Any, float, float, float]:
    """Decode the window: require 16 kHz mono, crop the single region, return the samples.

    Returns ``(samples, region_start_s, region_end_s, duration_s)`` where the bounds are in
    asset-time seconds. ``samples`` is a 1-D float array for the region only.
    """
    import soundfile as sf

    # Header first, then only the region's frames. The derivative is the WHOLE asset (a
    # 6-hour asset is ~1.4 GB as float32), and every window would otherwise decode all of
    # it — twice over with two concurrent invocations — to keep one window.
    info = sf.info(str(local_wav))
    sample_rate = int(info.samplerate)
    if sample_rate != moss_core.REQUIRED_SAMPLE_RATE:
        raise ContractError(
            f"audio must be {moss_core.REQUIRED_SAMPLE_RATE} Hz, got {sample_rate} Hz"
        )
    if int(info.channels) != 1:
        raise ContractError("audio must be single-channel (mono)")

    total_frames = int(info.frames)
    total_seconds = total_frames / float(sample_rate)

    if len(regions) > 1:
        raise ContractError(
            "exactly one region is supported per call; concatenating disjoint regions "
            "would fabricate a timeline"
        )
    if not regions:
        data, _ = sf.read(str(local_wav), dtype="float32", always_2d=False)
        return data, 0.0, total_seconds, total_seconds
    region = regions[0]
    start_ms = int(region.get("startMs") or 0)
    end_ms = int(region.get("endMs") or 0)
    region_start = start_ms / 1000.0
    region_end = (end_ms / 1000.0) if end_ms else total_seconds
    if region_end < region_start:
        raise ContractError("region endMs precedes startMs")
    start_idx = min(total_frames, max(0, int(region_start * sample_rate)))
    end_idx = min(total_frames, int(region_end * sample_rate)) if end_ms else total_frames
    cropped, _ = sf.read(
        str(local_wav),
        start=start_idx,
        stop=max(start_idx, end_idx),
        dtype="float32",
        always_2d=False,
    )
    region_end = min(region_end, total_seconds)
    return cropped, region_start, region_end, total_seconds


def run_inference(samples: Any, seconds: float, budget: int, language: str | None) -> dict:  # noqa: ARG001
    """Run the model on one region's samples; return raw text + timings + peak memory.

    ``seconds`` and ``language`` are part of the injectable ``_infer`` contract
    (``handle_invocation`` passes them so a stub can see them) but are not needed here: the
    token budget is already resolved and MOSS takes the language as part of the prompt the
    default build provides, not as a generate argument. They are kept in the signature so the
    production and stubbed implementations are interchangeable.

    Timers bracket a ``cuda.synchronize`` so wall clock reflects the device, not the launch
    queue. Peak GPU memory is read from torch's allocator; peak host RSS from ``resource``
    (process lifetime peak, not per request).
    """
    if _MODEL is None or _PROCESSOR is None:
        raise ModelError("model is not loaded")

    with _INFERENCE_LOCK:
        return _run_locked(samples, budget)


def _run_locked(samples: Any, budget: int) -> dict:
    """The GPU section of :func:`run_inference`; the caller holds ``_INFERENCE_LOCK``."""
    import time

    import numpy as np
    import soundfile as sf
    import torch
    from moss_transcribe_diarize.inference_utils import (
        build_transcription_messages,
        generate_transcription,
    )

    device = next(_MODEL.parameters()).device
    torch.cuda.reset_peak_memory_stats(device)

    # The upstream helpers take an audio PATH; write the cropped region to a temp wav so the
    # processor's own loader reads exactly the samples we cropped (16 kHz mono, in-region).
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=True) as handle:
        sf.write(handle.name, np.asarray(samples, dtype="float32"), moss_core.REQUIRED_SAMPLE_RATE)
        messages = build_transcription_messages(handle.name)

        torch.cuda.synchronize(device)
        t0 = time.monotonic()
        result = generate_transcription(
            _MODEL,
            _PROCESSOR,
            messages,
            max_new_tokens=budget,
            do_sample=False,
            device=device,
            dtype=torch.bfloat16,
        )
        torch.cuda.synchronize(device)
        inference_seconds = time.monotonic() - t0

    peak_gpu = int(torch.cuda.max_memory_allocated(device))
    peak_host = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024
    try:
        gpu_name = torch.cuda.get_device_name(device)
    except Exception:
        gpu_name = None
    return {
        "text": result["text"],
        "generated_tokens": int(result["generated_tokens"]),
        "inference_seconds": inference_seconds,
        "peak_gpu_memory_bytes": peak_gpu,
        "peak_host_memory_bytes": peak_host,
        "gpu": gpu_name,
        # The model is loaded once at container start, so every served invocation is warm.
        "warm": True,
    }


def handle_invocation(body: bytes, *, _infer=run_inference, _load=None) -> dict[str, Any]:
    """Transcribe+diarize the requested window and write result.json; return the ack.

    ``_infer`` is injectable so the unit tests can drive the whole request path with a
    stubbed model and no torch. In production it is :func:`run_inference`.
    """
    try:
        request = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ContractError(f"request body is not JSON: {exc}") from exc
    if not isinstance(request, dict):
        raise ContractError("request body must be a JSON object")

    job_id = str(request.get("jobId") or "")
    inp = request.get("input") or {}
    audio_uri = str(inp.get("audioUri") or "")
    if not audio_uri:
        raise ContractError("request.input.audioUri (s3:// URI) is required")
    output = request.get("output") or {}
    result_prefix = str(output.get("resultPrefix") or "")
    if not result_prefix:
        raise ContractError("request.output.resultPrefix (s3:// URI) is required")

    regions = inp.get("regions")
    if regions is not None and not isinstance(regions, list):
        raise ContractError("request.input.regions must be a list when present")
    regions = regions or []

    options = request.get("options") or {}
    language = options.get("language")
    profile = str(options.get("profile") or "reference")
    override = options.get("maxNewTokens")
    if override is not None:
        try:
            override = int(override)
        except (TypeError, ValueError) as exc:
            raise ContractError("options.maxNewTokens must be an integer") from exc

    out_bucket, out_prefix = _parse_s3_uri(result_prefix.rstrip("/"))
    src_bucket, src_key = _parse_s3_uri(audio_uri)

    logger.info("job %s: %d region(s)", job_id, len(regions))

    import time

    load_t0 = time.monotonic()
    if _load is not None:
        _load()
    model_load_seconds = time.monotonic() - load_t0

    with tempfile.TemporaryDirectory() as tmp:
        local_wav = pathlib.Path(tmp) / "window.wav"
        s3.download_file(src_bucket, src_key, str(local_wav))

        samples, region_start, region_end, duration = _read_region(local_wav, regions)
        seconds = region_end - region_start
        budget = moss_core.token_budget(seconds, override=override)
        logger.info(
            "job %s: region %.3f-%.3fs (%.3fs), duration %.3fs, budget %d",
            job_id,
            region_start,
            region_end,
            seconds,
            duration,
            budget,
        )

        infer = _infer(samples, seconds, budget, language)

    raw_text = infer["text"]
    parsed = _parse(raw_text)
    built, speaker_order = moss_core.build_segments(
        parsed, region_start=region_start, region_end=region_end
    )

    warnings: list[dict[str, Any]] = []
    status = "complete"
    incomplete_reason: str | None = None

    unterminated = moss_core.has_unterminated_tail(raw_text)
    if moss_core.budget_exhausted(
        infer["generated_tokens"], budget, unterminated_tail=unterminated
    ):
        status = "incomplete"
        incomplete_reason = "token_budget_exhausted"
        warnings.append(
            {
                "code": "token_budget_exhausted",
                "message": "generation reached the token budget before the transcript ended",
                "window_index": None,
            }
        )
    elif moss_core.stopped_early(
        max((s.end for s in built), default=None), region_start, region_end
    ):
        # Under budget and closed cleanly, yet minutes of the region have no transcript: the
        # model ended generation itself. Not budget exhaustion — a larger budget changes
        # nothing; a shorter window does.
        status = "incomplete"
        incomplete_reason = "early_stop"
        warnings.append(
            {
                "code": "early_stop",
                "message": (
                    "the model ended generation under its token budget with "
                    f"{region_end - max(s.end for s in built):.0f} s of the region untranscribed; "
                    "use a shorter window"
                ),
                "window_index": None,
            }
        )
    elif raw_text.strip() and not parsed:
        # The model produced text but none of it parsed into a segment: an unparsable
        # remainder, not an empty transcript.
        status = "incomplete"
        incomplete_reason = "parse_error"
        warnings.append(
            {
                "code": "parse_error",
                "message": "model output could not be parsed into any segment",
                "window_index": None,
            }
        )

    effective = _effective_config(seconds, budget, language, profile)
    provenance = {
        "model_revision": moss_core.MODEL_REVISION,
        "code_revision": moss_core.CODE_REVISION,
        "artifact_sha256": _artifact_sha256_map(),
        "image_version": IMAGE_VERSION,
        "container_digest": CONTAINER_DIGEST or None,
        "profile": profile,
        "config_hash": moss_core.config_hash(effective),
        "framework_versions": _framework_versions(),
    }
    metrics = {
        "model_load_seconds": round(model_load_seconds, 3) if _load is not None else None,
        "inference_seconds": round(infer["inference_seconds"], 3),
        "audio_seconds": round(seconds, 3),
        "generated_tokens": infer["generated_tokens"],
        "max_new_tokens": budget,
        "peak_gpu_memory_bytes": infer["peak_gpu_memory_bytes"],
        "peak_host_memory_bytes": infer["peak_host_memory_bytes"],
        "gpu": infer.get("gpu"),
        "precision": PRECISION,
        "warm": infer.get("warm"),
    }

    document = moss_core.build_document(
        built=built,
        speaker_order=speaker_order,
        region_start=region_start,
        region_end=region_end,
        duration_seconds=duration,
        language=language,
        status=status,
        incomplete_reason=incomplete_reason,
        warnings=warnings,
        metrics=metrics,
        provenance=provenance,
    )

    result_key = f"{out_prefix}/result.json"
    s3.put_object(
        Bucket=out_bucket,
        Key=result_key,
        Body=json.dumps(document).encode("utf-8"),
        ContentType="application/json",
    )
    result_uri = f"s3://{out_bucket}/{result_key}"
    logger.info(
        "job %s: wrote result (%d segments, %d speakers, status %s)",
        job_id,
        len(document["segments"]),
        len(document["speakers"]),
        status,
    )

    return {
        "status": "COMPLETED",
        "resultUri": result_uri,
        "summary": moss_core.summarise(document),
    }


def _parse(raw_text: str) -> list[moss_core.RawSegment]:
    """Parse MOSS output. Uses the upstream parser in the image; the pure core otherwise.

    In the built image ``moss_transcribe_diarize.parse_transcript`` is the authoritative
    implementation and is used directly. Where it is not importable — CPU test and lint
    environments — the model-free ``moss_core.parse_segments`` reads the same grammar, so the
    request path is exercisable without the MOSS package. Both are lenient (no exception on a
    malformed tail); the caller reports ``parse_error`` when the text is non-empty but yields
    no segments.
    """
    try:
        from moss_transcribe_diarize import parse_transcript
    except Exception:
        return moss_core.parse_segments(raw_text)
    segments = parse_transcript(raw_text)
    return [
        moss_core.RawSegment(start=s.start, end=s.end, speaker=s.speaker, text=s.text)
        for s in segments
    ]


def _framework_versions() -> dict[str, Any]:
    """torch/transformers/cuda/python versions for provenance; best-effort."""
    import platform

    versions: dict[str, Any] = {"python": platform.python_version()}
    try:  # pragma: no cover - exercised only in the built image
        import torch

        versions["torch"] = torch.__version__
        versions["cuda"] = torch.version.cuda
    except Exception:
        versions["torch"] = None
        versions["cuda"] = None
    try:  # pragma: no cover
        import transformers

        versions["transformers"] = transformers.__version__
    except Exception:
        versions["transformers"] = None
    return versions


class _Handler(BaseHTTPRequestHandler):
    """SageMaker's container contract: GET /ping, POST /invocations."""

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        logger.info(fmt, *args)

    def _respond(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 — stdlib naming
        if self.path == "/ping":
            self._respond(200, {"status": "ok", "model": moss_core.MODEL_ID})
            return
        self._respond(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 — stdlib naming
        if self.path != "/invocations":
            self._respond(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        try:
            self._respond(200, handle_invocation(body))
        except ContractError as exc:
            # 4xx: the caller's request is wrong — a permanent failure, not a retry.
            logger.warning("contract error: %s", exc)
            self._respond(422, {"error": str(exc), "code": "CONTRACT_ERROR"})
        except Exception as exc:  # noqa: BLE001 — must not kill the server
            # Unrecoverable model failure: HTTP 500 with no transcript text, like demucs.
            logger.exception("inference failed")
            self._respond(500, {"status": "FAILED", "error": str(exc)})


def main() -> None:
    logger.info("%s starting", moss_core.MODEL_ID)
    # Load and verify BEFORE the listener opens, so a missing/corrupted mount or unreviewed
    # remote code fails the container at start and the endpoint never reaches InService.
    # bundleDigest is the only trust anchor. The staged canonical manifest must hash
    # to it and every file must match the manifest, or the container refuses to serve.
    import model_bundle  # noqa: PLC0415 - copied beside this file by the Dockerfile

    verified = model_bundle.verify_from_env(MODEL_DIR)
    logger.info("bundle verified: %d files against bundleDigest", len(verified))
    _load_model()
    logger.info("%s listening on :%d", moss_core.MODEL_ID, PORT)
    ThreadingHTTPServer(("0.0.0.0", PORT), _Handler).serve_forever()  # noqa: S104


if __name__ == "__main__":
    main()
