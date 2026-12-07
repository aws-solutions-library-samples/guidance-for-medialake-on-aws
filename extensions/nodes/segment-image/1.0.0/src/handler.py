"""Segment Image node handler (1.0.0) — Segment Anything through the Models Service.

Segments an image, or frames sampled from a video, with a self-hosted Segment Anything model
(``POST /v1/models/segment``) and outputs what it found, ready for Update Asset Metadata.

WHAT IT SEGMENTS
----------------

* **Frames**: an upstream ``extract-frames`` carries ``frames_prefix``. The grid is listed, up
  to ``maxFrames`` frames are sampled evenly across it, and each is presigned for the Models
  Service to read (the frames sit in this execution's prefix, which only this role can read).
* **The asset's image** otherwise: ``ctx.assets.resolve_subject`` over the viewing proxy, a
  thumbnail and the original, in that order, so an image asset gives its proxy and a video its
  thumbnail.

PROMPTS
-------

The model decides what it takes, and the Models Service refuses anything else before a job is
created. SAM 2 takes positive ``boxes`` or nothing (every object). SAM 3 takes ``concepts``: each
comma-separated phrase is its own request, so the result can say which ones were found.

WAITING
-------

Every request is submitted first, then all are polled together. A scale-to-zero endpoint
starting from zero answers the first request after several minutes and the rest in about a
second each, so the step waits up to ``_MAX_WAIT_SECONDS`` (inside a 900 s timeout).
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
except ImportError:  # pragma: no cover - only hits when running outside Lambda
    import sys
    from pathlib import Path

    _LAYER_ROOT = (
        Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    )
    sys.path.insert(0, str(_LAYER_ROOT))
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

_VARIABLE_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")
_FRAME_NAME = re.compile(r"frame_(\d{4,})\.jpg$")

#: Ordered preference for the asset's own image: a displayable copy, a video's thumbnail, the
#: ingested original.
_IMAGE_ACCEPTS = ("proxy/viewing", "still/thumbnail", "source/original")
MAX_FRAMES = 16
MAX_CONCEPTS = 8
MAX_INSTANCES = 100
_PRESIGN_EXPIRES_IN = 1800
_POLL_INTERVAL_SECONDS = 5.0
#: Below the 900 s timeout, with room for the middleware's guard and the output.
_MAX_WAIT_SECONDS = 820.0

_s3_client: Any = None


def _get_s3_client() -> Any:
    global _s3_client
    if _s3_client is None:
        import boto3
        from botocore.config import Config

        _s3_client = boto3.client("s3", config=Config(signature_version="s3v4"))
    return _s3_client


def _split_s3(uri: str) -> tuple[str, str]:
    if not isinstance(uri, str) or not uri.startswith("s3://"):
        raise ValueError(f"segment-image: not an s3:// URI: {uri!r}")
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not bucket:
        raise ValueError(f"segment-image: not an s3:// URI: {uri!r}")
    return bucket, key


def _presign(uri: str) -> str:
    bucket, key = _split_s3(uri)
    if not key:
        raise ValueError(f"segment-image: {uri} names no object")
    return _get_s3_client().generate_presigned_url(
        ClientMethod="get_object",
        Params={"Bucket": bucket, "Key": key},
        ExpiresIn=_PRESIGN_EXPIRES_IN,
    )


def _resolve_path(data: dict[str, Any], path: str) -> Any:
    cur: Any = data
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _interpolate(value: str, data: dict[str, Any]) -> str:
    def _replace(match: re.Match[str]) -> str:
        found = _resolve_path(data, match.group(1))
        return "" if found is None else str(found)

    return _VARIABLE_PATTERN.sub(_replace, value)


def _bounded_int(raw: Any, name: str, default: int, low: int, high: int) -> int:
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"segment-image: '{name}' must be a whole number") from exc
    if not low <= value <= high:
        raise ValueError(f"segment-image: '{name}' must be between {low} and {high}")
    return value


def parse_concepts(raw: Any) -> list[str]:
    """``"person, microphone"`` → ``["person", "microphone"]``; at most ``MAX_CONCEPTS``."""
    if raw is None:
        return []
    items = raw if isinstance(raw, list) else str(raw).split(",")
    out: list[str] = []
    for item in items:
        concept = str(item).strip()
        if concept and concept not in out:
            out.append(concept)
    if len(out) > MAX_CONCEPTS:
        raise ValueError(f"segment-image: at most {MAX_CONCEPTS} concepts")
    return out


def parse_boxes(raw: Any) -> list[dict[str, Any]]:
    if raw in (None, "", []):
        return []
    boxes = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(boxes, list) or not all(isinstance(b, dict) for b in boxes):
        raise ValueError("segment-image: 'boxes' must be a list of {x, y, width, height}")
    return boxes


def sample_evenly(items: list[Any], count: int) -> list[Any]:
    """``count`` items spread across ``items`` (all of them when there are fewer)."""
    if len(items) <= count:
        return list(items)
    if count == 1:
        return [items[len(items) // 2]]
    step = (len(items) - 1) / (count - 1)
    return [items[round(i * step)] for i in range(count)]


def _list_frames(frames_prefix: str) -> list[tuple[int, str]]:
    """``[(ordinal, s3_uri)]`` of every frame under the prefix, in ordinal order."""
    bucket, prefix = _split_s3(frames_prefix)
    s3 = _get_s3_client()
    out: list[tuple[int, str]] = []
    token = None
    while True:
        kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
        if token:
            kwargs["ContinuationToken"] = token
        page = s3.list_objects_v2(**kwargs)
        for obj in page.get("Contents", []):
            match = _FRAME_NAME.search(obj["Key"])
            if match:
                out.append((int(match.group(1)), f"s3://{bucket}/{obj['Key']}"))
        if not page.get("IsTruncated"):
            break
        token = page.get("NextContinuationToken")
    return sorted(out)


def frame_time(ordinal: int, data: dict[str, Any]) -> float | None:
    """A frame's time in the video, from the grid ``extract-frames`` reports."""
    fps = data.get("extracted_fps")
    if not isinstance(fps, (int, float)) or fps <= 0:
        return None
    first = int(data.get("first_frame_index") or 0)
    start = float(data.get("start_seconds") or 0.0)
    return round(start + (ordinal - first - 1) / float(fps), 3)


def _targets(ctx: NodeContext, config: dict[str, Any], data: dict[str, Any]) -> list[dict]:
    """What to segment: sampled frames, or the asset's own image."""
    frames_prefix = data.get("frames_prefix")
    if isinstance(frames_prefix, str) and frames_prefix.startswith("s3://"):
        count = _bounded_int(config.get("maxFrames"), "maxFrames", 4, 1, MAX_FRAMES)
        frames = _list_frames(frames_prefix)
        if not frames:
            raise ValueError(f"segment-image: no frames under {frames_prefix}")
        return [
            {
                "frame": ordinal,
                "timeSeconds": frame_time(ordinal, data),
                "imageUri": uri,
                "image": {"kind": "url", "url": _presign(uri)},
            }
            for ordinal, uri in sample_evenly(frames, count)
        ]
    asset_id = _interpolate(str(config.get("assetId") or ""), data).strip()
    if not asset_id:
        detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
        for candidate in (
            detail.get("asset_id"),
            detail.get("assetId"),
            data.get("asset_id"),
            data.get("assetId"),
        ):
            if isinstance(candidate, str) and candidate.strip():
                asset_id = candidate.strip()
                break
    if not asset_id:
        raise ValueError("segment-image: no frames upstream and no asset to segment")
    subject = ctx.assets.resolve_subject(asset_id, accepts=_IMAGE_ACCEPTS)
    component = subject.primary()
    subject.url(component.component_id)  # signs the components
    component = subject.component(component.component_id)
    uri = getattr(component, "uri", None)
    url = _presign(uri) if isinstance(uri, str) and uri.startswith("s3://") else None
    url = url or subject.url(component.component_id)
    if not url:
        raise ValueError(f"segment-image: asset {asset_id} has no fetchable image")
    return [
        {
            "frame": None,
            "timeSeconds": None,
            "imageUri": uri,
            "purpose": getattr(subject, "purpose", None),
            "image": {"kind": "url", "url": url},
        }
    ]


def _wait_all(
    ctx: NodeContext,
    job_ids: list[str],
    *,
    interval_seconds: float = _POLL_INTERVAL_SECONDS,
    max_wait_seconds: float = _MAX_WAIT_SECONDS,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> dict[str, dict[str, Any]]:
    """Poll every job until each is terminal; ``{job_id: envelope}``."""
    deadline = monotonic_fn() + max_wait_seconds
    done: dict[str, dict[str, Any]] = {}
    while True:
        for job_id in job_ids:
            if job_id in done:
                continue
            job = ctx.models.get_job(job_id)
            if job.get("status") in ("succeeded", "failed"):
                done[job_id] = job
        if len(done) == len(job_ids):
            return done
        if monotonic_fn() >= deadline:
            raise TimeoutError(
                f"segment-image: {len(job_ids) - len(done)} of {len(job_ids)} segmentation "
                f"jobs did not finish within {max_wait_seconds:.0f}s"
            )
        sleep_fn(interval_seconds)


def _instances(job: dict[str, Any], concept: str | None) -> list[dict[str, Any]]:
    result = job.get("result") or {}
    out = []
    for inst in result.get("instances") or []:
        mask = inst.get("mask") or {}
        out.append(
            {
                **({"concept": concept} if concept else {}),
                "score": inst.get("score"),
                "box": inst.get("box"),
                "maskUri": mask.get("s3Uri"),
                "area": mask.get("area"),
            }
        )
    return out


def build_segmentation(
    *,
    model_label: str,
    prompt: str,
    targets: list[dict[str, Any]],
    jobs: dict[str, dict[str, Any]],
    plan: list[tuple[int, str | None, str]],
) -> dict[str, Any]:
    """Fold the finished jobs into the ``segmentation.*`` namespace shape."""
    frames: list[dict[str, Any]] = []
    for index, target in enumerate(targets):
        frame: dict[str, Any] = {
            k: target[k] for k in ("frame", "timeSeconds", "imageUri") if target.get(k) is not None
        }
        instances: list[dict[str, Any]] = []
        for t_index, concept, job_id in plan:
            if t_index != index:
                continue
            job = jobs[job_id]
            if job.get("status") != "succeeded":
                err = ((job.get("result") or {}).get("error") or {}).get("message") or "failed"
                frame.setdefault("errors", []).append(
                    {**({"concept": concept} if concept else {}), "message": err[:300]}
                )
                continue
            result = job.get("result") or {}
            frame.setdefault("width", result.get("width"))
            frame.setdefault("height", result.get("height"))
            instances.extend(_instances(job, concept))
        frame["instanceCount"] = len(instances)
        frame["instances"] = instances
        frames.append(frame)
    found = sorted({i["concept"] for f in frames for i in f["instances"] if i.get("concept")})
    return {
        "segmentationModel": model_label,
        "segmentationPrompt": prompt,
        "segmentationInstanceCount": sum(f["instanceCount"] for f in frames),
        "segmentationFrameCount": len(frames),
        "segmentationConcepts": found,
        "segmentationFrames": frames,
        "analyzedAt": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def _model_label(model_ref: Any) -> str:
    if isinstance(model_ref, dict):
        return str(
            model_ref.get("providerModelId") or model_ref.get("aliasId") or json.dumps(model_ref)
        )
    return str(model_ref)


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Segment sampled frames or the asset's image and output the ``segmentation`` block."""
    config = dict(ctx.config)
    data = inputs.data or {}
    model_ref = config.get("model")
    if not model_ref:
        raise ValueError("segment-image: 'model' config field is required")
    concepts = parse_concepts(_interpolate(str(config.get("concepts") or ""), data))
    boxes = parse_boxes(config.get("boxes"))
    max_instances = _bounded_int(config.get("maxInstances"), "maxInstances", 20, 1, MAX_INSTANCES)
    options: dict[str, Any] = {"maxInstances": max_instances}
    if config.get("threshold") not in (None, ""):
        threshold = float(config["threshold"])
        if not 0.0 <= threshold <= 1.0:
            raise ValueError("segment-image: 'threshold' must be between 0 and 1")
        options["threshold"] = threshold

    targets = _targets(ctx, config, data)
    plan: list[tuple[int, str | None, str]] = []
    for index, target in enumerate(targets):
        for concept in concepts or [None]:
            submission = ctx.models.segment(
                model_ref,
                target["image"],
                **({"text": concept} if concept else {}),
                **({"boxes": boxes} if boxes else {}),
                options=options,
            )
            job_id = str(submission.get("jobId") or "")
            if not job_id:
                raise RuntimeError(f"segment-image: no job id in {submission}")
            plan.append((index, concept, job_id))
    ctx.logger.info(
        "segment-image: jobs submitted",
        extra={"frames": len(targets), "concepts": len(concepts), "jobs": len(plan)},
    )
    jobs = _wait_all(ctx, [job_id for _, _, job_id in plan])
    failed = [j for j in jobs.values() if j.get("status") != "succeeded"]
    if len(failed) == len(jobs):
        err = ((failed[0].get("result") or {}).get("error") or {}).get("message")
        raise RuntimeError(f"segment-image: every segmentation job failed: {err}")

    prompt = ", ".join(concepts) if concepts else ("boxes" if boxes else "everything")
    segmentation = build_segmentation(
        model_label=_model_label(model_ref),
        prompt=prompt,
        targets=targets,
        jobs=jobs,
        plan=plan,
    )
    ctx.logger.info(
        "segment-image: done",
        extra={
            "instances": segmentation["segmentationInstanceCount"],
            "frames": segmentation["segmentationFrameCount"],
            "failed_jobs": len(failed),
        },
    )
    return NodeOutput(data={"segmentation": segmentation})
