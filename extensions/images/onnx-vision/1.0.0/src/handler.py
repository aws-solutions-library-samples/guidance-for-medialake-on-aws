"""onnx-vision: classify an image or detect objects in it.

Invoked directly by the Models Service's ``internal-lambda`` transport from
``POST /models/vision``. Event::

    {"references": ["s3://bucket/tenant/<t>/..."],   # 1 to 8 images
     "allowedPrefixes": ["s3://bucket/tenant/<t>/"],  # the route's tenant boundary
     "topK": 5, "threshold": 0.5}

Answer::

    {"modelId", "task", "count",
     "results": [{"reference", "width", "height",
                  "labels": [{"label", "score"}]}                       # classification
                  "detections": [{"label", "score", "box": {x, y, width, height}}]}]}  # detection

Boxes are in source-image pixels. The bundle is verified once per sandbox: every pinned
file is downloaded, hashed against the manifest and only then loaded. A caller error is
``VisionRequestError`` (the route answers 422); anything else is a model error.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any

import numpy as np
import vision

CONTRACT_ENV = "MEDIALAKE_MODEL_CONTRACT"
MODEL_ID_ENV = "AUDIO_MODEL_ID"
CACHE_DIR = Path("/tmp/onnx-vision")  # noqa: S108 - Lambda's only writable path
MAX_IMAGES = 8
REQUIRED = ("model.onnx", "config.json", "preprocessor_config.json")

_LOCK = threading.Lock()
_STATE: dict[str, Any] = {}

VisionRequestError = vision.VisionRequestError


def _split(uri: str) -> tuple[str, str]:
    if not uri.startswith("s3://") or "/" not in uri[5:]:
        raise VisionRequestError(f"{uri!r} is not an s3://bucket/key reference")
    bucket, key = uri[5:].split("/", 1)
    if not bucket or not key or key.endswith("/"):
        raise VisionRequestError(f"{uri!r} names no object")
    return bucket, key


def contract_from_env(env: dict[str, str] | None = None) -> dict[str, Any]:
    source = os.environ if env is None else env
    try:
        contract = json.loads(source.get(CONTRACT_ENV) or "")
        task = contract["task"]
        names = list(contract["output_names"])
        _ = contract["input_name"], int(contract["num_labels"])
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"{CONTRACT_ENV} is not the package's vision contract: {exc}") from exc
    want = 1 if task == "image-classification" else 2
    if task not in ("image-classification", "object-detection") or len(names) != want:
        raise RuntimeError(f"{CONTRACT_ENV} names task {task!r} with outputs {names}")
    return contract


def _load(s3: Any, context: Any = None) -> dict[str, Any]:
    """Verify and load the bundle once per sandbox: graph, labels, preprocessing."""
    if _STATE:
        return _STATE
    import model_bundle  # noqa: PLC0415 - copied beside this file by the Dockerfile

    with _LOCK:
        if _STATE:
            return _STATE
        contract = contract_from_env()
        try:
            pins = model_bundle.pins_from_env(os.environ, s3_client=s3)
        except model_bundle.BundleVerificationError as exc:
            raise RuntimeError(f"the model bundle cannot be verified: {exc}") from exc
        missing = [f for f in REQUIRED if f not in pins]
        if missing:
            raise RuntimeError(f"the vision bundle lacks {missing}")
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        paths: dict[str, Path] = {}
        for name in REQUIRED:
            bucket, key = _split(pins[name]["s3Uri"])
            target = CACHE_DIR / name
            partial = CACHE_DIR / f"{name}.partial"
            s3.download_file(bucket, key, str(partial))
            digest = hashlib.sha256()
            with open(partial, "rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != pins[name]["sha256"]:
                partial.unlink(missing_ok=True)
                raise RuntimeError(f"{name} does not match its pinned SHA-256")
            partial.rename(target)
            paths[name] = target
        config = json.loads(paths["config.json"].read_text())
        archs = config.get("architectures") or []
        labels = vision.labels_of(config, int(contract["num_labels"]))
        import ort_init  # noqa: PLC0415 - provided by the base image only

        _STATE.update(
            contract=contract,
            labels=labels,
            architecture=archs[0] if archs else "",
            pre=vision.Preprocessor.from_config(
                json.loads(paths["preprocessor_config.json"].read_text())
            ),
            session=ort_init.make_session(str(paths["model.onnx"]), context),
            model_id=os.environ.get(MODEL_ID_ENV, ""),
        )
        return _STATE


def _references(event: dict[str, Any]) -> list[str]:
    refs = event.get("references")
    if not isinstance(refs, list) or not 1 <= len(refs) <= MAX_IMAGES:
        raise VisionRequestError(f"references must list 1 to {MAX_IMAGES} images")
    allowed = [p for p in event.get("allowedPrefixes") or [] if isinstance(p, str) and p]
    if not allowed:
        raise VisionRequestError("allowedPrefixes is required")
    for ref in refs:
        if not isinstance(ref, str) or not any(ref.startswith(p) for p in allowed):
            raise VisionRequestError(f"{ref!r} is outside the caller's allowed prefixes")
        _split(ref)
    return refs


def _option(event: dict[str, Any], name: str, default: float, low: float, high: float) -> float:
    value = event.get(name, default)
    if not isinstance(value, int | float) or isinstance(value, bool) or not low <= value <= high:
        raise VisionRequestError(f"{name} must be a number from {low} to {high}")
    return float(value)


def handler(event: dict[str, Any], context: Any = None, *, s3_client: Any = None) -> dict[str, Any]:
    references = _references(event)
    top_k = int(_option(event, "topK", 5, 1, vision.MAX_TOP_K))
    threshold = _option(event, "threshold", 0.5, 0.0, 1.0)
    if s3_client is None:
        import boto3  # noqa: PLC0415 - absent from the test environment by design

        s3_client = boto3.client("s3")
    state = _load(s3_client, context)
    contract = state["contract"]
    results = []
    for ref in references:
        bucket, key = _split(ref)
        img = vision.decode(s3_client.get_object(Bucket=bucket, Key=key)["Body"].read())
        tensor = vision.to_tensor(img, state["pre"])
        outputs = state["session"].run(contract["output_names"], {contract["input_name"]: tensor})
        entry: dict[str, Any] = {"reference": ref, "width": img.width, "height": img.height}
        if contract["task"] == "image-classification":
            entry["labels"] = vision.classify(np.asarray(outputs[0])[0], state["labels"], top_k)
        else:
            entry["detections"] = vision.detect(
                np.asarray(outputs[0])[0],
                np.asarray(outputs[1])[0],
                state["labels"],
                state["architecture"],
                threshold=threshold,
                width=img.width,
                height=img.height,
            )
        results.append(entry)
    return {
        "modelId": state["model_id"],
        "task": contract["task"],
        "count": len(results),
        "results": results,
    }
