"""diarize-segment-submit node handler (1.0.0).

Submits one audio chunk for speaker segmentation and hands a job handle to
`wait-for-async-job`. The result is read by `diarize-segment`, which applies the
voice-activity durations and emits speech and overlap regions.

WHY THIS IS A SUBMIT/COLLECT PAIR AND NOT ONE NODE

The `audio-segment` mode is async-only. Not because the model is slow — 360 seconds of
audio is ~1.7 seconds of inference on the pinned graph — but because a node reaches the
Models Service through API Gateway, whose 29-second integration timeout is a hard
service limit, and a request carries a cold start plus a model download plus inference
over a chunk whose size the pipeline chooses (m2cv6's own `fixed_chunk_size_secs` is
720). Serving it inline would make the legal chunk size a function of a gateway timeout.

So this follows `separate-stems-submit` exactly: submit, emit the handle, let the
`ModelJobCompleted` event resume the execution through the existing async-job router.
No new event plumbing.

**The output shape is not a free choice.** `event_source` and `job_id` go FLAT at the
top of `data`, because that is what `wait-for-async-job` reads. The middleware hands the
upstream's whole `data` dict to the wait handler and does not project a sub-object —
`sourceHandle` on the edge is a graph label, not a projection. Nesting them under a
`job_handle` key makes the wait node read `event_source=None, job_id=None` and fail while
this node's output still looks correct in isolation. That was a real bug in
`separate-stems-submit`, and its comment says so; this does not repeat it.

"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    *([".."] * 5),
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)

__all__ = [
    "MODELS_EVENT_SOURCE",
    "SEGMENT_MODE",
    "handler",
    "resolve_audio_uri",
    "resolve_chunk",
]

log = logging.getLogger(__name__)

#: The event source `wait-for-async-job`'s correlation table maps to `detail.job_id`.
MODELS_EVENT_SOURCE = "media-lake.models"

#: The invoke mode. A constant, not config: this node exists to submit segmentation, and
#: a configurable mode would let it submit something whose result `diarize-segment`
#: cannot read.
SEGMENT_MODE = "audio-segment"

#: The registered model. Also a constant — the frame geometry the downstream node applies
#: (offset 990, step 270) is this model's, so a different model is a re-derivation rather
#: than a setting.
SEGMENT_MODEL_ID = "pyannote-segmentation-3-0-onnx"


def resolve_audio_uri(config: dict[str, Any], data: dict[str, Any]) -> str:
    """The 16 kHz mono WAV to segment, from config or the upstream payload.

    Refuses anything that is not an ``s3://`` URI. The serving image refuses a wrong
    sample rate rather than resampling, so passing the analysis master instead of
    `audio-normalize`'s ASR derivative fails there — this just fails earlier, where the
    message can name the node that should have produced it.
    """
    explicit = str(config.get("audioUri") or "").strip()
    if explicit:
        candidate = explicit
    else:
        cursor: Any = data
        for part in str(config.get("audioPath") or "audio.s3_uri").split("."):
            if not isinstance(cursor, dict) or part not in cursor:
                cursor = None
                break
            cursor = cursor[part]
        candidate = str(cursor or "").strip()

    if not candidate.startswith("s3://"):
        raise NodeContractError(
            "no s3:// audio URI to segment — set audioUri, or point audioPath at "
            "audio-normalize's 16 kHz mono asr_derivative "
            f"(resolved {candidate!r})"
        )
    return candidate


def resolve_chunk(config: dict[str, Any], data: dict[str, Any]) -> tuple[float, float] | None:
    """The ``(startSec, endSec)`` of this invocation's chunk, or None for the whole asset.

    This is m2cv6's ``Map VAD processing``: ``StateFixedChunkingForVAD`` cuts the asset into
    ``fixed_chunk_size_secs`` (720) pieces and one VAD invocation handles each, so no asset
    depends on a single segmentation call finishing. Under `map-items` each iteration's item
    is one window from `plan-time-windows`, which emits exactly ``{index, start, end}``.

    None is returned when there is no chunk to find, and that is the DEFAULT rather than an
    error: the unchunked pipeline is still the supported shape, sends no bounds at all, and
    must keep producing byte-identical regions.

    A window carrying only one bound is refused rather than half-applied. Segmenting from a
    start to the end of the asset when the plan meant a 720-second chunk would put one
    chunk's regions over every later chunk's, and the merge cannot tell that from real
    speech.
    """
    raw: Any = None
    path = str(config.get("chunkPath") or "").strip()
    if path:
        cursor: Any = data
        for part in path.split("."):
            if not isinstance(cursor, dict) or part not in cursor:
                cursor = None
                break
            cursor = cursor[part]
        raw = cursor
    elif isinstance(config.get("chunk"), dict):
        raw = config.get("chunk")
    elif isinstance(data.get("window"), dict):
        raw = data.get("window")

    if not isinstance(raw, dict):
        return None

    start, end = raw.get("start"), raw.get("end")
    if start is None and end is None:
        return None
    if start is None or end is None:
        raise NodeContractError(
            f"chunk {raw!r} carries only one bound. Segmenting from a start to the end of "
            "the asset would overlap every later chunk, and the merge cannot tell that "
            "from real speech."
        )
    try:
        first, last = float(start), float(end)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"chunk {raw!r} has non-numeric bounds: {exc}") from exc
    if last <= first:
        raise NodeContractError(
            f"chunk {first:.3f}-{last:.3f} is empty or inverted; there is nothing to segment."
        )
    return first, last


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}

    audio_uri = resolve_audio_uri(config, data)
    model_input: dict[str, Any] = {"audioUri": audio_uri}

    # Forwarded only when set. An explicit null would override the serving image's
    # m2cv6 defaults (10 s window, 1 s step, batch 32) with nothing, and the window
    # length is a correctness constraint — it bounds how many concurrent speakers one
    # forward pass can express.
    for node_key, wire_key in (
        ("windowSeconds", "windowSeconds"),
        ("stepSeconds", "stepSeconds"),
        ("batchSize", "batchSize"),
    ):
        value = config.get(node_key)
        if value is not None:
            model_input[wire_key] = value

    # Opt-in. The pipeline reads the run-length-encoded counts; the raw logits exist so a
    # native run can be diffed against an m2cv6 one.
    logits_uri = str(config.get("logitsUri") or "").strip()
    if logits_uri:
        model_input["outputUri"] = logits_uri

    chunk = resolve_chunk(config, data)
    if chunk is not None:
        model_input["startSec"], model_input["endSec"] = chunk

    response = ctx.models.invoke(
        {"providerId": "internal", "providerModelId": SEGMENT_MODEL_ID},
        model_input,
        mode=SEGMENT_MODE,
        async_=True,
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
        },
    )

    job_id = response.get("jobId")
    if not job_id:
        raise NodeContractError(
            "the Models Service accepted the segmentation request without returning a "
            f"jobId (response keys: {sorted(response)}). Nothing can wait on it."
        )

    log.info(
        "DIARIZATION_SEGMENTATION_SUBMITTED",
        extra={
            "journal_event": "DIARIZATION_SEGMENTATION_SUBMITTED",
            "job_id": job_id,
            "audio_uri": audio_uri,
            "model": SEGMENT_MODEL_ID,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            # FLAT, at the top of `data` — see the module docstring. This is what
            # `wait-for-async-job` reads.
            "event_source": MODELS_EVENT_SOURCE,
            "job_id": job_id,
            "audio_uri": audio_uri,
            "metadata": {
                "capability": SEGMENT_MODE,
                "model": SEGMENT_MODEL_ID,
                "audio_uri": audio_uri,
            },
        }
    )
