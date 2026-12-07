"""Generated media as typed ``media.generated`` parts.

The runtime reads a generation tool's result, which it already holds, so the
browser never has to parse tool arguments or results for media. A part
names the job and one stored output; it carries no URL, because a presigned URL
expires and the browser reads a fresh one from ``GET models/jobs/{jobId}``.
"""

from __future__ import annotations

import json
from typing import Any

#: The gateway tools whose result is a model job (the name after ``___``).
GENERATION_TOOLS = frozenset({"generate_image", "generate_video", "generate_audio"})
JOB_READ_TOOL = "get_model_job"
JOB_STATUSES = frozenset({"queued", "processing", "succeeded", "failed"})
MAX_SOURCES = 8
MAX_OUTPUTS = 8
_MAX_DEPTH = 6


def tool_kind(gateway_tool_name: str) -> str | None:
    """``generate``, ``read`` or None, from a gateway tool name like ``api___generate_image``."""
    short = gateway_tool_name.rsplit("___", 1)[-1]
    if short in GENERATION_TOOLS:
        return "generate"
    if short == JOB_READ_TOOL:
        return "read"
    return None


def source_asset_ids(arguments: Any) -> list[str]:
    """The call's declared sources: ``input.sourceAssetIds``, then ``input.image.assetId``."""
    found: list[str] = []
    generation_input = arguments.get("input") if isinstance(arguments, dict) else None
    if not isinstance(generation_input, dict):
        return found
    declared = generation_input.get("sourceAssetIds")
    image = generation_input.get("image")
    candidates = list(declared) if isinstance(declared, list) else []
    if isinstance(image, dict):
        candidates.append(image.get("assetId"))
    for value in candidates:
        if isinstance(value, str) and value and value not in found and len(found) < MAX_SOURCES:
            found.append(value)
    return found


def _decoded(value: Any) -> Any:
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in ("{", "["):
            try:
                return json.loads(text)
            except ValueError:
                return None
        return None
    return value


def jobs_in(content: Any) -> list[dict[str, Any]]:
    """The job records in a tool result, unwrapping the API envelope and MCP text content."""
    jobs: list[dict[str, Any]] = []
    seen: set[str] = set()

    def walk(node: Any, depth: int) -> None:
        node = _decoded(node)
        if depth > _MAX_DEPTH or node is None:
            return
        if isinstance(node, list):
            for item in node:
                walk(item, depth + 1)
            return
        if not isinstance(node, dict):
            return
        job_id, status = node.get("jobId"), node.get("status")
        if isinstance(job_id, str) and job_id and status in JOB_STATUSES:
            if job_id not in seen:
                seen.add(job_id)
                jobs.append(node)
            return
        for value in node.values():
            walk(value, depth + 1)

    walk(content, 0)
    return jobs


def payloads_for(
    job: dict[str, Any], *, tool_call_id: str, sources: list[str]
) -> list[dict[str, Any]]:
    """One payload per stored output, or one without ``storageKey`` when there is none yet."""
    base = {
        "jobId": job["jobId"],
        "jobStatus": job["status"],
        "toolCallId": tool_call_id,
        "sourceAssetIds": list(sources),
    }
    outputs = job.get("mediaOutputs")
    payloads: list[dict[str, Any]] = []
    for output in outputs if isinstance(outputs, list) else []:
        key = output.get("s3Key") if isinstance(output, dict) else None
        if not isinstance(key, str) or not key or len(payloads) >= MAX_OUTPUTS:
            continue
        payload = {**base, "storageKey": key}
        if isinstance(output.get("contentType"), str):
            payload["contentType"] = output["contentType"]
        size = output.get("sizeBytes")
        if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
            payload["sizeBytes"] = size
        payloads.append(payload)
    return payloads or [base]
