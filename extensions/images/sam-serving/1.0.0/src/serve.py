"""Meta Segment Anything (SAM 2 and SAM 3) image segmentation for the ``sam-async`` profile.

SageMaker's container contract: ``GET /ping`` and ``POST /invocations`` on port 8080, run
behind an asynchronous endpoint. The request is ``image.segment-request.v1``; the masks and
``result.json`` go to the request's ``output.resultPrefix`` in S3, and the response is a small
acknowledgement that SageMaker writes to its own output location.

WHAT IT DOES

One image per request. The staged checkpoint's ``model_type`` picks the family:

* **SAM 2** (``sam2``, ``sam2_video``) segments the objects a prompt points at. Each positive
  box is one object; a set of points (positive and negative) is one object, or refines a
  single box. With no prompt at all it segments everything in the image (automatic mask
  generation). It takes no text.
* **SAM 3** (``sam3``, ``sam3_video``) segments every instance of a concept: a short text
  phrase, positive and negative boxes, or both. It takes no points.

Each instance comes back with its score, its box in source-image pixels and a binary PNG mask at
the source size.

WHAT THIS CONTAINER TRUSTS

Only the staged bundle, and only after checking it:

* At start the bundle is verified against ``MEDIALAKE_BUNDLE_DIGEST``, and the model
  directory must hold no Python or pickle files.
* ``config.json`` must name an allowlisted ``model_type`` and architecture, and no
  ``auto_map``. The architecture list equals the vetting profile's
  (``scripts/model_runtime/hub_vetting.SAM_ASYNC``); a test pins the two.
* The model is transformers' own ``Sam2Model`` or ``Sam3Model`` with ``local_files_only=True``
  and ``use_safetensors=True``; the Hub is offline for the whole process and
  ``trust_remote_code`` is never passed. Meta's ``sam2`` and ``sam3`` packages are not
  installed.

The device is CUDA and is checked at start.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import pathlib
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# Set before transformers or huggingface_hub can be imported.
for _name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE"):
    os.environ[_name] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ.setdefault("HF_HOME", "/tmp/hf-home")

import boto3  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

PORT = 8080
IMAGE_ID = "sam-serving"
IMAGE_VERSION = "1.0.0"
REQUEST_SCHEMA = "image.segment-request.v1"
RESULT_SCHEMA = "image.segment-result.v1"
ACK_SCHEMA = "image.model-ack.v1"
MODEL_DIR = pathlib.Path(os.environ.get("SM_MODEL_DIR", "/opt/ml/model"))
DEVICE = os.environ.get("SAM_DEVICE", "cuda")
DTYPE = os.environ.get("SAM_DTYPE", "float32")

#: Equal to hub_vetting.SAM_ASYNC.architectures (pinned by a test).
ALLOWED_ARCHITECTURES = frozenset({"Sam2Model", "Sam2VideoModel", "Sam3Model", "Sam3VideoModel"})
#: ``model_type`` -> family. The published checkpoints are the video configs; the image model
#: of the same family loads their weights (the tracker weights are ignored).
FAMILIES = {"sam2": "sam2", "sam2_video": "sam2", "sam3": "sam3", "sam3_video": "sam3"}
#: The prompt kinds each family takes (``auto`` is no prompt: segment everything).
FAMILY_PROMPTS = {"sam2": ("box", "point", "auto"), "sam3": ("text", "box")}
#: Files that could carry code or a pickle; none may be staged.
REFUSED_SUFFIXES = (".py", ".pt", ".pth", ".bin", ".ckpt", ".pkl", ".pickle")

#: Limits shared with the worker's contract adapter (``sam-async.ts``; a test pins them).
MAX_PROMPT_CHARS = 200
MAX_BOXES = 16
MAX_POINTS = 32
MAX_INSTANCES = 100
DEFAULT_MAX_INSTANCES = 50
DEFAULT_THRESHOLD = 0.5
#: Automatic mask generation keeps masks whose predicted IoU reaches this (SAM's own default).
DEFAULT_AUTO_THRESHOLD = 0.88
DEFAULT_MASK_THRESHOLD = 0.5
AUTO_POINTS_PER_BATCH = 64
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


def check_model_dir(model_dir: pathlib.Path) -> tuple[str, str]:
    """``(family, architecture)`` from ``config.json``, or refuse."""
    refused = sorted(
        str(p.relative_to(model_dir))
        for p in model_dir.rglob("*")
        if p.is_file() and p.name.lower().endswith(REFUSED_SUFFIXES)
    )
    if refused:
        raise ModelRefused(f"the model directory holds code or pickle files: {refused[:5]}")
    try:
        config = json.loads((model_dir / "config.json").read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ModelRefused(f"config.json is missing or not JSON: {exc}") from exc
    if not isinstance(config, dict):
        raise ModelRefused("config.json is not an object")
    family = FAMILIES.get(config.get("model_type"))
    if family is None:
        raise ModelRefused(
            f"model_type {config.get('model_type')!r} is not one of {sorted(FAMILIES)}"
        )
    if "auto_map" in config:
        raise ModelRefused("config.json names remote code (auto_map)")
    archs = config.get("architectures")
    if not (
        isinstance(archs, list)
        and len(archs) == 1
        and archs[0] in ALLOWED_ARCHITECTURES
        and archs[0].lower().startswith(family)
    ):
        raise ModelRefused(f"architectures {archs!r} is not an allowlisted {family} class")
    if not (model_dir / "model.safetensors").is_file():
        raise ModelRefused("model.safetensors is missing")
    return family, str(archs[0])


def box_of(mask: np.ndarray) -> list[float]:
    """The tight ``[x1, y1, x2, y2]`` box of a mask; zeros for an empty one."""
    ys, xs = np.nonzero(mask)
    if xs.size == 0:
        return [0.0, 0.0, 0.0, 0.0]
    return [float(xs.min()), float(ys.min()), float(xs.max() + 1), float(ys.max() + 1)]


class Engine:
    """The loaded model and processor, and a lock (one GPU, one job)."""

    def __init__(
        self, family: str, model: Any, processor: Any, torch_mod: Any, architecture: str
    ) -> None:
        self.family = family
        self.model = model
        self.processor = processor
        self.torch = torch_mod
        self.architecture = architecture
        self.lock = threading.Lock()
        self._generator: Any = None

    @classmethod
    def load(cls, model_dir: pathlib.Path) -> Engine:
        family, architecture = check_model_dir(model_dir)
        import torch  # noqa: PLC0415 - heavy, and only after the checks
        import transformers  # noqa: PLC0415

        if DEVICE == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA is not available; refusing to serve SAM on CPU")
        dtype = {"float32": torch.float32, "bfloat16": torch.bfloat16}.get(DTYPE)
        if dtype is None:
            raise RuntimeError(f"SAM_DTYPE must be float32 or bfloat16, not {DTYPE!r}")
        model_cls = transformers.Sam2Model if family == "sam2" else transformers.Sam3Model
        processor_cls = (
            transformers.Sam2Processor if family == "sam2" else transformers.Sam3Processor
        )
        model = model_cls.from_pretrained(
            str(model_dir), torch_dtype=dtype, local_files_only=True, use_safetensors=True
        )
        model = model.to(DEVICE).eval()
        processor = processor_cls.from_pretrained(str(model_dir), local_files_only=True)
        logger.info("loaded %s (%s) on %s, %s", family, architecture, DEVICE, DTYPE)
        return cls(family, model, processor, torch, architecture)

    def segment(self, image: Image.Image, req: dict[str, Any]) -> dict[str, Any]:
        """``{scores, masks, boxes?}``: Python floats and one boolean array per instance."""
        if self.family == "sam3":
            return self._concepts(image, req)
        if not req["boxes"] and not req["points"]:
            return self._everything(image, req)
        return self._objects(image, req)

    def _concepts(self, image: Image.Image, req: dict[str, Any]) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"images": image, "return_tensors": "pt"}
        if req["text"]:
            kwargs["text"] = req["text"]
        if req["boxes"]:
            kwargs["input_boxes"] = [req["boxes"]]
            kwargs["input_boxes_labels"] = [req["box_labels"]]
        inputs = self.processor(**kwargs).to(DEVICE)
        with self.torch.no_grad():
            outputs = self.model(**inputs)
        result = self.processor.post_process_instance_segmentation(
            outputs,
            threshold=req["threshold"],
            mask_threshold=req["mask_threshold"],
            target_sizes=inputs.get("original_sizes").tolist(),
        )[0]
        return {
            "scores": [float(s) for s in result["scores"].float().cpu().tolist()],
            "boxes": [[float(v) for v in b] for b in result["boxes"].float().cpu().tolist()],
            "masks": [m.bool().cpu().numpy() for m in result["masks"]],
        }

    def _objects(self, image: Image.Image, req: dict[str, Any]) -> dict[str, Any]:
        """SAM 2: one mask per object, the best of its three by predicted IoU."""
        kwargs: dict[str, Any] = {"images": image, "return_tensors": "pt"}
        if req["boxes"]:
            kwargs["input_boxes"] = [req["boxes"]]
        if req["points"]:
            kwargs["input_points"] = [[req["points"]]]
            kwargs["input_labels"] = [[req["point_labels"]]]
        inputs = self.processor(**kwargs).to(DEVICE)
        with self.torch.no_grad():
            outputs = self.model(**inputs, multimask_output=True)
        masks = self.processor.post_process_masks(
            outputs.pred_masks.cpu(), inputs["original_sizes"]
        )[0]  # [objects, 3, H, W]
        iou = outputs.iou_scores[0].float().cpu()  # [objects, 3]
        scores, chosen = [], []
        for obj in range(masks.shape[0]):
            best = int(iou[obj].argmax())
            scores.append(float(iou[obj][best]))
            chosen.append(masks[obj][best].bool().numpy())
        return {"scores": scores, "masks": chosen}

    def _everything(self, image: Image.Image, req: dict[str, Any]) -> dict[str, Any]:
        """SAM 2 automatic mask generation: a grid of point prompts over the image."""
        if self._generator is None:
            from transformers import pipeline  # noqa: PLC0415

            self._generator = pipeline(
                "mask-generation",
                model=self.model,
                image_processor=self.processor.image_processor,
                device=self.model.device,
            )
        out = self._generator(
            image,
            points_per_batch=AUTO_POINTS_PER_BATCH,
            pred_iou_thresh=req["threshold"],
            mask_threshold=0.0,
        )
        masks = [np.asarray(m, dtype=bool) for m in out["masks"]]
        raw = out["scores"]
        scores = [float(s) for s in (raw.tolist() if hasattr(raw, "tolist") else raw)]
        return {"scores": scores, "masks": masks}


# ─── Request handling ──────────────────────────────────────────────────────


def _parse_s3_uri(uri: Any) -> tuple[str, str]:
    if not isinstance(uri, str) or not uri.startswith("s3://") or "/" not in uri[5:]:
        raise ContractError(f"not a usable s3:// URI: {uri!r}")
    bucket, key = uri[5:].split("/", 1)
    if not bucket or not key:
        raise ContractError(f"not a usable s3:// URI: {uri!r}")
    return bucket, key


def _number(options: dict, name: str, default: float, low: float, high: float) -> float:
    value = options.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ContractError(f"options.{name} must be a number in [{low}, {high}]")
    return float(value)


def _coord(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ContractError(f"{where} must be a non-negative number")
    return float(value)


def _label(raw: dict, where: str) -> int:
    label = raw.get("label", "positive")
    if label not in ("positive", "negative"):
        raise ContractError(f"{where}.label must be positive or negative")
    return 1 if label == "positive" else 0


def _boxes(raw: Any) -> tuple[list[list[float]], list[int]]:
    if raw is None:
        return [], []
    if not isinstance(raw, list) or len(raw) > MAX_BOXES:
        raise ContractError(f"input.boxes must be a list of at most {MAX_BOXES} boxes")
    boxes: list[list[float]] = []
    labels: list[int] = []
    for i, box in enumerate(raw):
        at = f"input.boxes[{i}]"
        if not isinstance(box, dict):
            raise ContractError(f"{at} must be an object")
        x, y, w, h = (_coord(box.get(n), f"{at}.{n}") for n in ("x", "y", "width", "height"))
        if w <= 0 or h <= 0:
            raise ContractError(f"{at} must have a positive width and height")
        boxes.append([x, y, x + w, y + h])
        labels.append(_label(box, at))
    return boxes, labels


def _points(raw: Any) -> tuple[list[list[float]], list[int]]:
    if raw is None:
        return [], []
    if not isinstance(raw, list) or len(raw) > MAX_POINTS:
        raise ContractError(f"input.points must be a list of at most {MAX_POINTS} points")
    points: list[list[float]] = []
    labels: list[int] = []
    for i, point in enumerate(raw):
        at = f"input.points[{i}]"
        if not isinstance(point, dict):
            raise ContractError(f"{at} must be an object")
        points.append([_coord(point.get("x"), f"{at}.x"), _coord(point.get("y"), f"{at}.y")])
        labels.append(_label(point, at))
    return points, labels


def parse_request(body: bytes) -> dict[str, Any]:
    """Validate the shape before S3 or the GPU is touched (``check_prompt`` adds the family)."""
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
    image_uri = inp.get("imageUri")
    _parse_s3_uri(image_uri)
    text = inp.get("text")
    if text is not None:
        if not isinstance(text, str) or not text.strip():
            raise ContractError("input.text must be a non-empty string")
        text = text.strip()
        if len(text) > MAX_PROMPT_CHARS:
            raise ContractError(f"input.text must be at most {MAX_PROMPT_CHARS} characters")
    boxes, box_labels = _boxes(inp.get("boxes"))
    points, point_labels = _points(inp.get("points"))
    options = req.get("options") or {}
    if not isinstance(options, dict):
        raise ContractError("options must be an object")
    unknown = sorted(set(options) - {"threshold", "maskThreshold", "maxInstances"})
    if unknown:
        raise ContractError(f"unknown options: {unknown}")
    max_instances = options.get("maxInstances", DEFAULT_MAX_INSTANCES)
    if (
        isinstance(max_instances, bool)
        or not isinstance(max_instances, int)
        or not 1 <= max_instances <= MAX_INSTANCES
    ):
        raise ContractError(f"options.maxInstances must be an integer in [1, {MAX_INSTANCES}]")
    output = req.get("output")
    prefix = output.get("resultPrefix") if isinstance(output, dict) else None
    bucket, key_prefix = _parse_s3_uri(prefix if isinstance(prefix, str) else "")
    return {
        "job_id": job_id,
        "image_uri": image_uri,
        "text": text,
        "boxes": boxes,
        "box_labels": box_labels,
        "points": points,
        "point_labels": point_labels,
        "threshold": options.get("threshold"),
        "mask_threshold": _number(options, "maskThreshold", DEFAULT_MASK_THRESHOLD, 0.0, 1.0),
        "max_instances": max_instances,
        "out_bucket": bucket,
        "out_prefix": key_prefix.rstrip("/"),
    }


def check_prompt(req: dict[str, Any], family: str) -> str:
    """Refuse a prompt the family cannot take; the mode the request runs in."""
    if family == "sam3":
        if req["points"]:
            raise ContractError("SAM 3 takes no points: give text, boxes, or both")
        if not req["text"] and 1 not in req["box_labels"]:
            raise ContractError("give input.text, a positive box, or both")
        mode, default = "concept", DEFAULT_THRESHOLD
    else:
        if req["text"]:
            raise ContractError("SAM 2 takes no text: give boxes, points, or no prompt")
        if 0 in req["box_labels"]:
            raise ContractError("SAM 2 takes positive boxes only: each box is one object")
        if req["points"] and len(req["boxes"]) > 1:
            raise ContractError("points refine at most one box")
        if req["points"] and 1 not in req["point_labels"]:
            raise ContractError("give at least one positive point")
        mode = "objects" if (req["boxes"] or req["points"]) else "auto"
        default = DEFAULT_AUTO_THRESHOLD if mode == "auto" else DEFAULT_THRESHOLD
    req["threshold"] = _number(
        {"threshold": req["threshold"]} if req["threshold"] is not None else {},
        "threshold",
        default,
        0.0,
        1.0,
    )
    return mode


def load_input_image(uri: str) -> Image.Image:
    bucket, key = _parse_s3_uri(uri)
    head = s3.head_object(Bucket=bucket, Key=key)
    if int(head.get("ContentLength", 0)) > MAX_INPUT_BYTES:
        raise ContractError(f"the input image is larger than {MAX_INPUT_BYTES} bytes")
    raw = s3.get_object(Bucket=bucket, Key=key)["Body"].read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise ContractError(f"the input image is larger than {MAX_INPUT_BYTES} bytes")
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ContractError(f"the input is not a readable image: {exc}") from exc
    return image.convert("RGB")


def _clip_box(box: list[float], width: int, height: int) -> dict[str, float]:
    x1 = min(max(box[0], 0.0), float(width))
    y1 = min(max(box[1], 0.0), float(height))
    x2 = min(max(box[2], 0.0), float(width))
    y2 = min(max(box[3], 0.0), float(height))
    return {
        "x": round(x1, 2),
        "y": round(y1, 2),
        "width": round(max(x2 - x1, 0.0), 2),
        "height": round(max(y2 - y1, 0.0), 2),
    }


def mask_png(mask: Any) -> bytes:
    """A binary mask as a 1-bit PNG (object pixels white)."""
    buf = io.BytesIO()
    Image.fromarray(np.asarray(mask, dtype=bool)).convert("1").save(
        buf, format="PNG", optimize=True
    )
    return buf.getvalue()


def handle_invocation(body: bytes, engine: Engine) -> dict[str, Any]:
    req = parse_request(body)
    mode = check_prompt(req, engine.family)
    image = load_input_image(req["image_uri"])
    width, height = image.size
    for i, box in enumerate(req["boxes"]):
        if box[2] > width + 1 or box[3] > height + 1:
            raise ContractError(f"input.boxes[{i}] lies outside the {width} x {height} image")
    for i, point in enumerate(req["points"]):
        if point[0] > width or point[1] > height:
            raise ContractError(f"input.points[{i}] lies outside the {width} x {height} image")
    logger.info(
        "job %s: %s %s, %d x %d, text=%s, %d box(es), %d point(s)",
        req["job_id"],
        engine.family,
        mode,
        width,
        height,
        bool(req["text"]),
        len(req["boxes"]),
        len(req["points"]),
    )
    with engine.lock:
        started = time.monotonic()
        found = engine.segment(image, req)
        compute_seconds = round(time.monotonic() - started, 3)
    masks = [np.asarray(m, dtype=bool) for m in found["masks"]]
    boxes = found.get("boxes") or [box_of(m) for m in masks]
    order = sorted(range(len(found["scores"])), key=lambda i: -found["scores"][i])
    # Object prompts keep the prompt order: the n-th box is the n-th instance.
    if mode == "objects":
        order = list(range(len(found["scores"])))
    kept = order[: req["max_instances"]]
    instances = []
    for rank, i in enumerate(kept):
        mask = masks[i]
        data = mask_png(mask)
        key = f"{req['out_prefix']}/masks/{rank}.png"
        s3.put_object(Bucket=req["out_bucket"], Key=key, Body=data, ContentType="image/png")
        instances.append(
            {
                "score": round(min(max(found["scores"][i], 0.0), 1.0), 4),
                "box": _clip_box(boxes[i], width, height),
                "mask": {
                    "uri": f"s3://{req['out_bucket']}/{key}",
                    "contentType": "image/png",
                    "width": int(mask.shape[1]),
                    "height": int(mask.shape[0]),
                    "area": int(mask.sum()),
                    "sizeBytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                },
            }
        )
    result = {
        "schema": RESULT_SCHEMA,
        "task": "image-segmentation",
        "family": engine.family,
        "mode": mode,
        "width": width,
        "height": height,
        "prompt": {
            **({"text": req["text"]} if req["text"] else {}),
            "boxes": len(req["boxes"]),
            "points": len(req["points"]),
        },
        "instances": instances,
        "found": len(found["scores"]),
        "threshold": req["threshold"],
        "maskThreshold": req["mask_threshold"],
        "computeSeconds": compute_seconds,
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
        "summary": {"instances": len(instances), "computeSeconds": compute_seconds},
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
                self._respond(200, {"status": "ok", "family": engine.family})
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
                logger.exception("segmentation failed")
                self._respond(500, {"error": str(exc), "code": "SEGMENTATION_FAILED"})

    return _Handler


def main() -> None:
    # verified before anything loads, so a wrong bundle fails the endpoint at
    # deploy time instead of failing every job.
    import model_bundle  # noqa: PLC0415 - copied beside this file by the Dockerfile

    verified = model_bundle.verify_from_env(MODEL_DIR)
    logger.info("bundle verified: %d files", len(verified))
    engine = Engine.load(MODEL_DIR)
    logger.info("%s ready; listening on :%d", engine.family, PORT)
    ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(engine)).serve_forever()  # noqa: S104


if __name__ == "__main__":
    main()
