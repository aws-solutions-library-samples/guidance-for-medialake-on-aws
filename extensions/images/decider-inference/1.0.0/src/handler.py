"""Strands Decider inference Lambda — the ``decide`` capability.

Invoked directly by the Models Service's ``internal-lambda`` transport (no HTTP envelope).
A caller error and a model error are distinguished by ``errorType`` (``DeciderRequestError``
vs anything else) because they need opposite retry behaviour.

Expected event (matches ``InternalDecideRequest`` in ``backend/src/models/infra/internal-lambda.ts``)::

    {"state": <string | object>,
     "images": ["s3://bucket/key.jpg", ...],          # optional, <= 4, read under THIS role
     "questions": {"<name>": {"type": "choice", "instructions": "...", "criteria": {...}}, ...},
     "tenantId": "default",                            # caller tenant; every image key must
     "allowedPrefixes": ["s3://bucket/tenant/..."],    #   start with one of these
     "modelVersion": "1.0.0"}

Returns::

    {"modelId": "strands-decider-2b-v21-onnx-q8", "modelVersion": "1.0.0",
     "runtime": {"decider": "<hf repo>", "revision": "<sha>", "onnxruntime": "1.26.0"},
     "answers": {"<name>": {"type": "choice", "choice": "...", "probabilities": {...}, "confidence": 0.93}},
     "usage": {"prefixTokens": n, "questionTokens": q, "images": k, "imageTokens": t},
     "latencyMs": 1234, "stageMs": {"prepare": .., "prefix": .., "questions": ..}}

The bundle (~3.8 GB) is fetched to /tmp and verified on the first invocation of an
execution environment; the ONNX sessions are built once and cached.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

import assets
import decider_runtime as rt

logger = logging.getLogger("decider-inference")
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())

DEFAULT_MODEL_ID = "strands-decider-2b-v21-onnx-q8"
_ENGINE: rt.DeciderEngine | None = None
_ENGINE_LOCK = threading.Lock()


def _threads() -> int:
    """The base image's sizing rule (memory // 1792); 10,240 MB -> 5."""
    try:
        import ort_init  # noqa: PLC0415 — provided by the base image only

        return int(
            ort_init.intra_op_threads(
                int(os.environ.get("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "10240"))
            )
        )
    except Exception:  # pragma: no cover — local runs without the base image
        return max(1, (os.cpu_count() or 2) // 2)


def get_engine(*, s3_client: Any = None, model_dir: str | None = None) -> rt.DeciderEngine:
    global _ENGINE
    if _ENGINE is not None:
        return _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is not None:
            return _ENGINE
        started = time.perf_counter()
        root = model_dir or assets.ensure_bundle(assets.bundle_from_env(), s3_client=s3_client)
        fetched = time.perf_counter()
        engine = rt.DeciderEngine(root, threads=_threads())
        logger.info(
            "decider engine ready: bundle %.1fs, sessions %.1fs, threads %d",
            fetched - started,
            time.perf_counter() - fetched,
            _threads(),
        )
        _ENGINE = engine
        return engine


def _validate_references(refs: Any, allowed_prefixes: list[str]) -> list[tuple[str, str]]:
    if refs is None:
        return []
    if not isinstance(refs, list) or any(not isinstance(r, str) for r in refs):
        raise rt.DeciderRequestError("images must be a list of s3:// URIs")
    if len(refs) > rt.MAX_IMAGES:
        raise rt.DeciderRequestError(f"{len(refs)} images; at most {rt.MAX_IMAGES} are accepted")
    out: list[tuple[str, str]] = []
    for i, ref in enumerate(refs):
        if not ref.startswith("s3://"):
            raise rt.DeciderRequestError(f"images[{i}] must be an s3:// URI")
        if allowed_prefixes and not any(ref.startswith(p) for p in allowed_prefixes):
            # The tenant boundary: the route passes the caller's permitted prefixes and
            # this function refuses anything outside them, so a reference to another
            # tenant's frames never reaches S3 under this role.
            raise rt.DeciderRequestError(f"images[{i}] is outside the caller's permitted prefixes")
        bucket, _, key = ref[5:].partition("/")
        if not bucket or not key:
            raise rt.DeciderRequestError(f"images[{i}] must name a bucket and a key")
        out.append((bucket, key))
    return out


def _fetch_images(locations: list[tuple[str, str]], *, s3_client: Any = None) -> list[bytes]:
    if not locations:
        return []
    if s3_client is None:
        import boto3  # noqa: PLC0415

        s3_client = boto3.client("s3")
    return [s3_client.get_object(Bucket=b, Key=k)["Body"].read() for b, k in locations]


def handler(
    event: dict[str, Any],
    context: Any = None,
    *,
    s3_client: Any = None,
    model_dir: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    if not isinstance(event, dict):
        raise rt.DeciderRequestError("event must be a JSON object")
    questions = event.get("questions")
    if not isinstance(questions, dict) or not questions:
        raise rt.DeciderRequestError("questions must be a non-empty object")
    allowed = event.get("allowedPrefixes") or []
    if not isinstance(allowed, list):
        raise rt.DeciderRequestError("allowedPrefixes must be a list")
    locations = _validate_references(event.get("images"), [str(p) for p in allowed])

    engine = get_engine(s3_client=s3_client, model_dir=model_dir)
    raw_images = _fetch_images(locations, s3_client=s3_client)
    images = [rt.decode_image_bytes(b) for b in raw_images]

    answers, usage = engine.evaluate(event.get("state"), questions, images)
    import onnxruntime  # noqa: PLC0415

    return {
        "modelId": os.environ.get("AUDIO_MODEL_ID") or DEFAULT_MODEL_ID,
        "modelVersion": os.environ.get("AUDIO_MODEL_VERSION") or "1.0.0",
        "runtime": {
            "decider": engine.cfg.model,
            "revision": engine.cfg.revision,
            "onnxruntime": onnxruntime.__version__,
        },
        "answers": {name: ans.to_dict() for name, ans in answers.items()},
        "usage": {
            "prefixTokens": usage.prefix_tokens,
            "questionTokens": usage.question_tokens,
            "images": usage.images,
            "imageTokens": usage.image_tokens,
        },
        "latencyMs": round((time.perf_counter() - started) * 1000),
        "stageMs": {k.removesuffix("_ms"): v for k, v in usage.stage_ms.items()},
    }
