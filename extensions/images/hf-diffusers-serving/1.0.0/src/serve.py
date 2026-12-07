"""Hugging Face diffusers serving container for the ``diffusers-async`` profile.

SageMaker's container contract: ``GET /ping`` and ``POST /invocations`` on port 8080, run
behind an asynchronous endpoint. The request is ``image.diffusers-request.v1``, the images
and ``result.json`` go to the request's ``output.resultPrefix`` in S3, and the response is
a small acknowledgement that SageMaker writes to its own output location.

WHAT THIS CONTAINER TRUSTS

Only the staged bundle, and only after checking it. The weights are an imported Hub
repository, so nothing in them may choose code:

* At start the bundle is verified against ``MEDIALAKE_BUNDLE_DIGEST`` and the model
  directory must hold no Python files.
* ``model_index.json`` must name an allowlisted pipeline class, and every component must be
  an allowlisted ``(library, class)`` pair. The lists equal the vetting profile's
  (``scripts/model_runtime/hub_vetting.DIFFUSERS_ASYNC``); a test pins the two.
* The pipeline class is looked up on the ``diffusers`` module by that allowlisted name, never
  through ``DiffusionPipeline`` auto-loading or ``custom_pipeline``, and it loads with
  ``local_files_only=True`` and ``use_safetensors=True``. The Hub is offline for the whole
  process, so nothing can be fetched, and ``trust_remote_code`` is never passed.

The device is CUDA and is checked at start: a diffusion model on CPU would take hours per
image and still report success.
"""

from __future__ import annotations

import hashlib
import inspect
import io
import json
import logging
import os
import pathlib
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# Set before diffusers, transformers or huggingface_hub can be imported.
for _name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE"):
    os.environ[_name] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ.setdefault("HF_HOME", "/tmp/hf-home")

import boto3  # noqa: E402
from PIL import Image  # noqa: E402

PORT = 8080
IMAGE_ID = "hf-diffusers-serving"
IMAGE_VERSION = "1.0.0"
REQUEST_SCHEMA = "image.diffusers-request.v1"
RESULT_SCHEMA = "image.diffusers-result.v1"
ACK_SCHEMA = "image.model-ack.v1"
MODEL_DIR = pathlib.Path(os.environ.get("SM_MODEL_DIR", "/opt/ml/model"))
DEVICE = os.environ.get("DIFFUSERS_DEVICE", "cuda")
DTYPE = os.environ.get("DIFFUSERS_DTYPE", "bfloat16")

#: Equal to hub_vetting.DIFFUSERS_ASYNC.diffusers_pipelines (pinned by a test).
ALLOWED_PIPELINES = frozenset(
    {
        "FluxPipeline",
        "FluxImg2ImgPipeline",
        "StableDiffusion3Pipeline",
        "StableDiffusionXLPipeline",
    }
)
#: Equal to hub_vetting.DIFFUSERS_ASYNC.diffusers_components (pinned by a test).
ALLOWED_COMPONENTS = frozenset(
    {
        ("diffusers", "FlowMatchEulerDiscreteScheduler"),
        ("diffusers", "EulerDiscreteScheduler"),
        ("diffusers", "FluxTransformer2DModel"),
        ("diffusers", "SD3Transformer2DModel"),
        ("diffusers", "UNet2DConditionModel"),
        ("diffusers", "AutoencoderKL"),
        ("transformers", "CLIPTextModel"),
        ("transformers", "CLIPTextModelWithProjection"),
        ("transformers", "T5EncoderModel"),
        ("transformers", "CLIPTokenizer"),
        ("transformers", "T5TokenizerFast"),
    }
)
#: Boolean pipeline settings ``model_index.json`` may carry beside its components. Equal to
#: hub_vetting.DIFFUSERS_PIPELINE_SETTINGS (pinned by a test).
PIPELINE_SETTINGS = frozenset({"force_zeros_for_empty_prompt", "requires_aesthetics_score"})
#: The image-to-image class built from a text-to-image pipeline's components. Chosen by
#: this code, never by the repository. ``None``: the pipeline has no text-to-image mode.
IMG2IMG = {
    "FluxPipeline": "FluxImg2ImgPipeline",
    "FluxImg2ImgPipeline": "FluxImg2ImgPipeline",
    "StableDiffusion3Pipeline": "StableDiffusion3Img2ImgPipeline",
    "StableDiffusionXLPipeline": "StableDiffusionXLImg2ImgPipeline",
}
TEXT_TO_IMAGE = frozenset({"FluxPipeline", "StableDiffusion3Pipeline", "StableDiffusionXLPipeline"})


#: Weights fit the GPU when weights plus max(20 %, 6 GB) of headroom do (the vetting rule).
HEADROOM_RATIO = 0.20
HEADROOM_MIN_BYTES = 6 * 10**9
#: Offloaded weights live in host memory; the load reads them once and pins a copy. Measured on
#: FLUX.1-schnell (34 GB of weights): 61 GB peak host memory, so 1.9 times the weights.
OFFLOAD_HOST_RATIO = 1.9


def plan_memory(weight_bytes: int, gpu_bytes: int, host_bytes: int) -> str:
    """``gpu`` when the weights fit the GPU, ``offload`` when they fit host memory instead.

    Offload streams the transformer's blocks from host memory to the GPU one at a time (diffusers
    group offload on a CUDA stream), so a model larger than the GPU still serves, more slowly.
    Neither fits: ``ModelTooLarge``, before any weight is read.
    """
    headroom = max(int(weight_bytes * HEADROOM_RATIO), HEADROOM_MIN_BYTES)
    if weight_bytes + headroom <= gpu_bytes:
        return "gpu"
    if weight_bytes * OFFLOAD_HOST_RATIO <= host_bytes:
        return "offload"
    raise ModelTooLarge(
        f"{weight_bytes / 1e9:.1f} GB of weights fit neither the GPU ({gpu_bytes / 1e9:.1f} GB) "
        f"nor host memory ({host_bytes / 1e9:.1f} GB) with headroom"
    )


class ModelTooLarge(RuntimeError):
    """The model cannot be served on this instance."""


def weight_bytes_of(model_dir: pathlib.Path) -> int:
    return sum(f.stat().st_size for f in model_dir.rglob("*.safetensors"))


def host_memory_bytes() -> int:
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


class _Defaults:
    def __init__(self, steps: int, guidance: float, size: int, max_sequence_length: int | None):
        self.steps = steps
        self.guidance = guidance
        self.size = size
        self.max_sequence_length = max_sequence_length


#: Per pipeline family. FLUX.1-schnell is timestep-distilled: 4 steps, no guidance, and its
#: T5 prompt length is capped at 256 tokens.
DEFAULTS = {
    "FluxPipeline": _Defaults(4, 0.0, 1024, 256),
    "FluxImg2ImgPipeline": _Defaults(4, 0.0, 1024, 256),
    "StableDiffusion3Pipeline": _Defaults(28, 7.0, 1024, None),
    "StableDiffusionXLPipeline": _Defaults(30, 5.0, 1024, None),
}

MAX_PROMPT_CHARS = 4000
MIN_SIDE, MAX_SIDE, SIDE_STEP = 256, 2048, 16
MAX_STEPS = 100
MAX_IMAGES = 4
MAX_INPUT_BYTES = 30 * 1024 * 1024
MAX_INPUT_PIXELS = 4096 * 4096
Image.MAX_IMAGE_PIXELS = MAX_INPUT_PIXELS

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(IMAGE_ID)
s3 = boto3.client("s3")


class ContractError(ValueError):
    """The request is wrong; answered 422 and never retried."""


class ModelRefused(RuntimeError):
    """The staged model is outside the allowlist; the container refuses to start."""


# ─── Model checks and loading ──────────────────────────────────────────────


def check_model_dir(model_dir: pathlib.Path) -> tuple[str, dict[str, tuple[str, str]]]:
    """``(pipeline class, components)`` from ``model_index.json``, or refuse.

    Every non-underscore entry is a component ``[library, class]``. ``[null, null]`` is an
    absent optional component and is skipped.
    """
    code = sorted(str(p.relative_to(model_dir)) for p in model_dir.rglob("*.py"))
    if code:
        raise ModelRefused(f"the model directory holds Python files: {code[:5]}")
    index_path = model_dir / "model_index.json"
    try:
        index = json.loads(index_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ModelRefused(f"model_index.json is missing or not JSON: {exc}") from exc
    if not isinstance(index, dict):
        raise ModelRefused("model_index.json is not an object")
    pipeline = index.get("_class_name")
    if pipeline not in ALLOWED_PIPELINES:
        raise ModelRefused(f"pipeline class {pipeline!r} is not allowlisted")
    components: dict[str, tuple[str, str]] = {}
    for name, value in index.items():
        if name.startswith("_"):
            continue
        if name in PIPELINE_SETTINGS:
            if not isinstance(value, bool):
                raise ModelRefused(f"pipeline setting {name!r} is not a boolean")
            continue
        if not (isinstance(value, list) and len(value) == 2):
            raise ModelRefused(f"component {name!r} is not a [library, class] pair")
        library, cls = value
        if library is None and cls is None:
            continue
        if (library, cls) not in ALLOWED_COMPONENTS:
            raise ModelRefused(f"component {name!r} = {library}.{cls} is not allowlisted")
        components[name] = (library, cls)
    return str(pipeline), components


class Engine:
    """The loaded pipeline, its image-to-image twin, and a lock (one GPU, one job)."""

    def __init__(
        self,
        pipeline_class: str,
        text_pipe: Any,
        img2img_pipe: Any,
        torch_mod: Any,
        memory_mode: str = "gpu",
    ):
        self.pipeline_class = pipeline_class
        self.memory_mode = memory_mode
        self.text_pipe = text_pipe
        self.img2img_pipe = img2img_pipe
        self.torch = torch_mod
        self.lock = threading.Lock()

    @classmethod
    def load(cls, model_dir: pathlib.Path) -> Engine:
        pipeline_class, _ = check_model_dir(model_dir)
        import diffusers  # noqa: PLC0415 - heavy, and only after the checks
        import torch  # noqa: PLC0415

        if DEVICE == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA is not available; refusing to serve a diffusion model on CPU")
        dtype = {"bfloat16": torch.bfloat16, "float16": torch.float16}.get(DTYPE)
        if dtype is None:
            raise RuntimeError(f"DIFFUSERS_DTYPE must be bfloat16 or float16, not {DTYPE!r}")
        gpu = torch.cuda.get_device_properties(0).total_memory if DEVICE == "cuda" else 0
        mode = plan_memory(weight_bytes_of(model_dir), gpu, host_memory_bytes())
        loader = getattr(diffusers, pipeline_class)
        pipe = loader.from_pretrained(
            str(model_dir), torch_dtype=dtype, local_files_only=True, use_safetensors=True
        )
        if mode == "gpu":
            pipe = pipe.to(DEVICE)
        else:
            pipe.enable_group_offload(
                onload_device=torch.device(DEVICE),
                offload_device=torch.device("cpu"),
                offload_type="block_level",
                num_blocks_per_group=1,
                use_stream=True,
            )
        logger.info("loaded %s, memory %s", pipeline_class, mode)
        twin = getattr(diffusers, IMG2IMG[pipeline_class])
        img2img = pipe if twin is loader else twin.from_pipe(pipe)
        text = pipe if pipeline_class in TEXT_TO_IMAGE else None
        return cls(pipeline_class, text, img2img, torch, mode)


# ─── Request handling ──────────────────────────────────────────────────────


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    if not isinstance(uri, str) or not uri.startswith("s3://") or "/" not in uri[5:]:
        raise ContractError(f"not a usable s3:// URI: {uri!r}")
    bucket, key = uri[5:].split("/", 1)
    if not bucket or not key:
        raise ContractError(f"not a usable s3:// URI: {uri!r}")
    return bucket, key


def _int(options: dict, name: str, default: int, low: int, high: int) -> int:
    value = options.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ContractError(f"options.{name} must be an integer in [{low}, {high}]")
    return value


def _float(options: dict, name: str, default: float, low: float, high: float) -> float:
    value = options.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
        raise ContractError(f"options.{name} must be a number in [{low}, {high}]")
    return float(value)


def _side(options: dict, name: str, default: int) -> int:
    value = _int(options, name, default, MIN_SIDE, MAX_SIDE)
    if value % SIDE_STEP:
        raise ContractError(f"options.{name} must be a multiple of {SIDE_STEP}")
    return value


def parse_request(body: bytes, engine: Engine) -> dict[str, Any]:
    """Validate the whole request before any S3 call or GPU work."""
    try:
        request = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ContractError(f"request body is not JSON: {exc}") from exc
    if not isinstance(request, dict) or request.get("schema") != REQUEST_SCHEMA:
        raise ContractError(f"request.schema must be {REQUEST_SCHEMA!r}")
    inp = request.get("input")
    options = request.get("options") or {}
    output = request.get("output")
    if not isinstance(inp, dict) or not isinstance(options, dict) or not isinstance(output, dict):
        raise ContractError("request.input, request.options and request.output must be objects")
    prompt = inp.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        raise ContractError(f"input.prompt must be 1 to {MAX_PROMPT_CHARS} characters")
    negative = inp.get("negativePrompt")
    if negative is not None and (not isinstance(negative, str) or len(negative) > MAX_PROMPT_CHARS):
        raise ContractError(f"input.negativePrompt must be at most {MAX_PROMPT_CHARS} characters")
    image_uri = inp.get("imageUri")
    if image_uri is not None:
        _parse_s3_uri(image_uri)
    elif engine.text_pipe is None:
        raise ContractError(f"{engine.pipeline_class} needs input.imageUri (image-to-image only)")
    d = DEFAULTS[engine.pipeline_class]
    seed = options.get("seed")
    if seed is not None and (
        isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**32
    ):
        raise ContractError("options.seed must be an integer in [0, 2^32)")
    prefix = output.get("resultPrefix")
    bucket, key_prefix = _parse_s3_uri(prefix if isinstance(prefix, str) else "")
    return {
        "job_id": str(request.get("jobId") or ""),
        "prompt": prompt,
        "negative": negative,
        "image_uri": image_uri,
        "strength": _float(inp, "strength", 0.6, 0.05, 1.0),
        "width": _side(options, "width", d.size),
        "height": _side(options, "height", d.size),
        "steps": _int(options, "steps", d.steps, 1, MAX_STEPS),
        "guidance": _float(options, "guidanceScale", d.guidance, 0.0, 30.0),
        "count": _int(options, "numImages", 1, 1, MAX_IMAGES),
        "seed": seed if seed is not None else int.from_bytes(os.urandom(4), "big"),
        "out_bucket": bucket,
        "out_prefix": key_prefix.rstrip("/"),
    }


def _load_input_image(uri: str, width: int, height: int) -> Image.Image:
    bucket, key = _parse_s3_uri(uri)
    head = s3.head_object(Bucket=bucket, Key=key)
    if int(head.get("ContentLength") or 0) > MAX_INPUT_BYTES:
        raise ContractError(f"input image exceeds {MAX_INPUT_BYTES} bytes")
    raw = s3.get_object(Bucket=bucket, Key=key)["Body"].read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise ContractError(f"input image exceeds {MAX_INPUT_BYTES} bytes")
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ContractError(f"input image is not a readable image: {exc}") from exc
    return image.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)


def _pipeline_kwargs(req: dict[str, Any], engine: Engine) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "prompt": req["prompt"],
        "num_inference_steps": req["steps"],
        "guidance_scale": req["guidance"],
        "num_images_per_prompt": req["count"],
        "width": req["width"],
        "height": req["height"],
        "generator": engine.torch.Generator(device=DEVICE).manual_seed(req["seed"]),
    }
    if req["negative"] and not engine.pipeline_class.startswith("Flux"):
        kwargs["negative_prompt"] = req["negative"]
    limit = DEFAULTS[engine.pipeline_class].max_sequence_length
    if limit is not None:
        kwargs["max_sequence_length"] = limit
    return kwargs


def _accepted(pipe: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    """The arguments this pipeline's ``__call__`` takes.

    The families differ: SDXL's image-to-image pipeline has no ``width``/``height`` (the source
    image, already resized, sets the size), and an unknown keyword is a ``TypeError``.
    """
    params = inspect.signature(pipe.__call__ if not inspect.isfunction(pipe) else pipe).parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return kwargs
    return {k: v for k, v in kwargs.items() if k in params}


def handle_invocation(body: bytes, engine: Engine) -> dict[str, Any]:
    req = parse_request(body, engine)
    task = "image-to-image" if req["image_uri"] else "text-to-image"
    kwargs = _pipeline_kwargs(req, engine)
    if req["image_uri"]:
        kwargs["image"] = _load_input_image(req["image_uri"], req["width"], req["height"])
        kwargs["strength"] = req["strength"]
        pipe = engine.img2img_pipe
    else:
        pipe = engine.text_pipe
    logger.info(
        "job %s: %s, %d image(s), %d steps", req["job_id"], task, req["count"], req["steps"]
    )
    with engine.lock:
        started = time.monotonic()
        images = pipe(**_accepted(pipe, kwargs)).images
        compute_seconds = round(time.monotonic() - started, 3)
    if len(images) != req["count"]:
        raise RuntimeError(f"the pipeline returned {len(images)} images, not {req['count']}")
    stored = []
    for index, image in enumerate(images):
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        data = buf.getvalue()
        key = f"{req['out_prefix']}/images/{index}.png"
        s3.put_object(Bucket=req["out_bucket"], Key=key, Body=data, ContentType="image/png")
        stored.append(
            {
                "uri": f"s3://{req['out_bucket']}/{key}",
                "contentType": "image/png",
                "width": image.width,
                "height": image.height,
                "sizeBytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    result = {
        "schema": RESULT_SCHEMA,
        "task": task,
        "pipeline": engine.pipeline_class,
        "images": stored,
        "seed": req["seed"],
        "steps": req["steps"],
        "guidanceScale": req["guidance"],
        "computeSeconds": compute_seconds,
        "provenance": {
            "image": f"{IMAGE_ID}@{IMAGE_VERSION}",
            "bundleDigest": os.environ.get("MEDIALAKE_BUNDLE_DIGEST", ""),
        },
    }
    if req["image_uri"]:
        result["strength"] = req["strength"]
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
        "summary": {"images": len(stored), "computeSeconds": compute_seconds},
    }


# ─── HTTP ──────────────────────────────────────────────────────────────────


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
                self._respond(200, {"status": "ok", "pipeline": engine.pipeline_class})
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
                logger.exception("generation failed")
                self._respond(500, {"error": str(exc), "code": "GENERATION_FAILED"})

    return _Handler


def main() -> None:
    # verified before anything loads, so a wrong bundle fails the endpoint at
    # deploy time instead of failing every job.
    import model_bundle  # noqa: PLC0415 - copied beside this file by the Dockerfile

    verified = model_bundle.verify_from_env(MODEL_DIR)
    logger.info("bundle verified: %d files", len(verified))
    engine = Engine.load(MODEL_DIR)
    logger.info(
        "%s loaded on %s (%s); listening on :%d", engine.pipeline_class, DEVICE, DTYPE, PORT
    )
    ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(engine)).serve_forever()  # noqa: S104


if __name__ == "__main__":
    main()
