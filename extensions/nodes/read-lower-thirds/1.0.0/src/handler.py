"""Read on-screen name cards from extracted frames (vision, per frame).

**What problem this solves.** ``extract-lower-third-frames`` grabs one settled still per
speaker turn, cropped to the lower band a broadcaster's name card sits in, and
emits ``frames: [{time, speaker_id, frameUri}]``. Reading those cards needs a
vision model, one frame at a time — and the reading must stay JOINED to the
``speaker_id`` the frame was grabbed for, because that handle is how
``merge-onscreen-names`` writes the name back onto the transcript participant.

**Why this node owns the join, in both modes.** ``analyze-image`` in a Map chunk
writes a per-chunk ``output.json`` shaped ``{analysis, image_uri, …}`` with no
``speaker_id`` and no list, and ``map-items``'s reduce strategies (``concat`` /
``merge`` / ``stats``) only read ``output["results"] / ["items"] / ["data"]`` —
so a Map on its own cannot deliver a reading and the speaker it belongs to
together. Replacing this node with ``map-items`` + ``analyze-image`` would
therefore lose the handle ``merge-onscreen-names`` needs. This node keeps the
frame → reading → ``speaker_id`` join, so its output is exactly
``merge-onscreen-names``'s input.

**New in 1.2.0.** ``reasoningEffort`` (default ``low``) is sent as
``input.reasoning.effort`` on each inline read, as ``analyze-image`` does.

**Two ways to obtain the readings (1.1.0).** The join is what must stay here;
the vision calls do not have to.

*Inline* (default, unchanged from 1.0.0): this node invokes the model once per
frame, in one invocation. Simple, and correct up to roughly 280 frames — at a
measured 3.2 s/frame the 900 s timeout, which is already the AWS Lambda maximum
and cannot be raised, is the wall. That caps on-screen name capture at about 94
speaker changes, which truncates partway through a long broadcast. The failure
that causes is not a missing name but a confidently WRONG one: with no name card
in range, a garbled ASR spelling reaches the partition model unchallenged and is
normalised into a plausible-looking surname that then becomes canonical.

*Aggregating* (``mapManifestUri`` set): a ``map-items`` fan-out has already made
the vision calls in parallel, one chunk per frame, with ``analyze-image`` as its
processor. This node then reads the run's manifest, walks each chunk's
``output.json``, and re-attaches each reading to its frame by matching
``analyze-image``'s ``image_uri`` against the frame's ``frameUri`` — the one
identifier that survives a chunk, and the reason ``analyze-image`` 1.1.0 emits it
("under a Map every chunk answers the same prompt, so without this the outputs
are indistinguishable"). The frames themselves still arrive on this node's normal
input, carrying their ``speaker_id``, so the join is recovered here rather than
attempted inside the Map. Output shape is identical in both modes, which is why
``merge-onscreen-names`` needs no reconfiguration.

Chunks MUST hold exactly one item (``chunking.chunk_size: 1``). ``analyze-image``
reads a single ``imageUri`` per invocation, so a larger chunk would silently read
only its first frame and drop the rest; this node refuses that configuration
rather than under-reporting.

**How each frame is read.** Same mechanism as ``analyze-image`` 1.1.0: the
frame URI is presigned (``s3://``) or passed through (``https://``), fed into
the prompt's image slot, and the compiled prompt is invoked via the **Models
Service** (``ctx.models``) — never a provider SDK. The prompt (the lower-third
extraction prompt) returns strict JSON ``{nameCard, name, role, organization,
branding, headline, verbatimText, unreadable}``, which is attached to the frame
as ``analysis``.

**Failure is per frame, not per lane.** One unreadable frame (a transient model
error, a 404 on an expired presign) must not lose every other frame's reading.
By default a failed frame keeps its ``speaker_id`` and carries an
``analysis`` of ``nameCard: false`` plus an ``error`` string, so the lane
degrades to fewer names rather than none. Set ``failOnError`` to make any frame
failure fail the node.

Read-only: presigns, invokes a model, reads a map manifest, mutates nothing. Not
``map_compatible`` — it is the per-frame driver inline, and the AGGREGATOR when a
Map did the reading.
"""

from __future__ import annotations

import logging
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


__all__ = ["handler", "read_one_frame", "readings_from_map"]

logger = logging.getLogger(__name__)


#: The prompt variable this node fills itself (its manifest's ``supplied_variables``):
#: the frame, as a fetchable URL.
_IMAGE_VARIABLE = "image"

#: Presign window: the Models Service fetches the image right after compile, so
#: a short life is plenty and a credential should not linger.
_PRESIGN_EXPIRES_IN = 900

#: The card reading is small (a name, a role, an org, a few lines), so a modest
#: cap avoids a truncated-JSON answer without being wasteful. Override per node.
_DEFAULT_MAX_TOKENS = 1024


#: Module-level client cache — reused across warm invocations, monkeypatched in tests.
_s3_client: Any = None



#: The default binding: every version of the prompt's current major.
_DEFAULT_RANGE = "^1"


def _prompt_reference(config: dict[str, Any]) -> dict[str, Any]:
    """The ``promptRef`` the Models service compiles: id plus ONE of range, label, version.

    A reference with none of the three binds the current major (``^1``), never a
    moving ``latest``: a prompt's major is its contract with the node.
    """
    prompt_cfg = config.get("prompt")
    if not isinstance(prompt_cfg, dict) or not prompt_cfg.get("promptId"):
        raise ValueError("read-lower-thirds: 'prompt' must reference a prompt by promptId")
    ref: dict[str, Any] = {"promptId": str(prompt_cfg["promptId"])}
    for key in ("version", "label", "range"):
        value = prompt_cfg.get(key)
        if isinstance(value, str) and value.strip():
            ref[key] = value.strip()
            return ref
    ref["range"] = _DEFAULT_RANGE
    return ref


def _prompt_label(ref: dict[str, Any]) -> str:
    """How the binding is described in logs and attribution (``^1``, ``production``, ``1.2.0``)."""
    return str(ref.get("version") or ref.get("label") or ref.get("range") or "")


def _invoke_metadata(config: dict[str, Any]) -> dict[str, Any]:
    """Request metadata: the safety-checker setting rides with the call."""
    metadata: dict[str, Any] = {}
    if config.get("safetyChecker") is False:
        metadata["safetyChecker"] = False
    return metadata

def _get_s3_client() -> Any:
    """Return a SigV4 S3 client (mirrors analyze-image / presign-url)."""
    global _s3_client
    if _s3_client is None:
        import boto3
        from botocore.config import Config

        _s3_client = boto3.client("s3", config=Config(signature_version="s3v4"))
    return _s3_client


def _presign_s3_uri(uri: Any) -> str | None:
    """Presign an ``s3://bucket/key`` URI, or ``None`` when it is not one.

    A key is mandatory: ``s3://bucket`` alone addresses no object and would
    presign to a URL that 404s at fetch time — cheaper to reject here than to
    diagnose from a model answer about an image it never saw.
    """
    if not isinstance(uri, str) or not uri.startswith("s3://"):
        return None
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not bucket or not key:
        return None
    return _get_s3_client().generate_presigned_url(
        ClientMethod="get_object",
        Params={"Bucket": bucket, "Key": key},
        ExpiresIn=_PRESIGN_EXPIRES_IN,
    )


def _fetchable_url(frame_uri: str) -> str:
    """Turn a frame URI into an anonymously fetchable URL for the model.

    ``s3://`` is presigned (the Models Service fetches server-side with no
    credentials); ``https://`` is passed through on the caller's assertion that
    it is already fetchable. Anything else is rejected rather than guessed at.
    """
    presigned = _presign_s3_uri(frame_uri)
    if presigned:
        return presigned
    if isinstance(frame_uri, str) and frame_uri.startswith("https://"):
        return frame_uri
    raise ValueError(
        "read-lower-thirds: frame uri must be an s3://bucket/key URI or an "
        f"https:// URL, got {frame_uri!r}"
    )


def _parse_json_object(text: str) -> dict[str, Any] | None:
    """Best-effort parse of a JSON object from a model response.

    Vision/chat models often wrap JSON in a ```json … ``` fence or add prose.
    Returns the parsed dict, or ``None`` when no JSON object can be recovered.
    """
    import json as _json

    if not text or not isinstance(text, str):
        return None
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = candidate.split("```", 2)
        candidate = candidate[1] if len(candidate) > 1 else ""
        if candidate.startswith("json"):
            candidate = candidate[len("json") :]
        candidate = candidate.strip()
    try:
        parsed = _json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, TypeError):
        pass
    start = candidate.find("{")
    end = candidate.rfind("}")
    if 0 <= start < end:
        try:
            parsed = _json.loads(candidate[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except (ValueError, TypeError):
            return None
    return None


def _walk(data: Any, path: str | None) -> Any:
    """Dot-path walk through dicts and lists; None on any missing segment."""
    if not path:
        return data
    node = data
    for part in path.split("."):
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, (list, tuple)) and part.isdigit():
            idx = int(part)
            node = node[idx] if idx < len(node) else None
        else:
            return None
        if node is None:
            return None
    return node


def _analysis_text(result: dict[str, Any]) -> str:
    output = result.get("output") or {}
    messages = output.get("messages") or []
    if not messages:
        return ""
    content = messages[0].get("content")
    return content if isinstance(content, str) else str(content)


#: The shape merge-onscreen-names reads when a frame carried no legible card.
_EMPTY_CARD = {
    "nameCard": False,
    "name": None,
    "role": None,
    "organization": None,
    "branding": None,
    "headline": None,
    "verbatimText": [],
    "unreadable": False,
}


def readings_from_map(ctx: NodeContext, manifest_uri: str, log: Any) -> dict[str, Any]:
    """Collect ``{image_uri: analysis}`` from a ``map-items`` run's chunk outputs.

    ``map-items`` deliberately keeps per-item results OUT of its own output — the
    manifest is the only route to them (see ``appearance-identify``, which does the
    same walk). Each chunk's ``output.json`` is a node output envelope,
    ``{data: {...}, source_instance_id, ...}``, and the ``data`` is
    ``analyze-image``'s, whose ``image_uri`` is the frame URI it was asked to read.

    A chunk with no readable output is skipped rather than fatal: its frames then
    degrade to an empty card, exactly as a failed inline read does. Losing one
    chunk's readings must not lose every other chunk's.

    Raises:
        ValueError: If the manifest carries no ``chunks`` list, or if any chunk
            holds more than one item — ``analyze-image`` reads a single
            ``imageUri``, so a bigger chunk means frames were silently dropped and
            the resulting name coverage would be under-reported, not merely
            incomplete.
    """
    manifest = ctx.s3.get_json(manifest_uri)
    chunks = manifest.get("chunks") if isinstance(manifest, dict) else None
    if not isinstance(chunks, list):
        raise ValueError(
            "read-lower-thirds: map manifest at "
            f"{manifest_uri} carries no 'chunks' list; a map-items manifest always does"
        )

    oversized = [
        int(c.get("index") or 0)
        for c in chunks
        if isinstance(c, dict) and int(c.get("item_count") or 0) > 1
    ]
    if oversized:
        raise ValueError(
            "read-lower-thirds: map chunks must hold exactly one frame each "
            f"(chunking.chunk_size: 1), but chunks {oversized[:5]} hold more. "
            "analyze-image reads a single imageUri per invocation, so the extra "
            "frames were never read and their names would be missing silently."
        )

    readings: dict[str, Any] = {}
    skipped = 0
    for chunk in sorted(
        (c for c in chunks if isinstance(c, dict)),
        key=lambda c: int(c.get("index") or 0),
    ):
        output_uri = str(chunk.get("output_uri") or "")
        if not output_uri:
            skipped += 1
            continue
        try:
            document = ctx.s3.get_json(output_uri)
        except Exception as exc:  # noqa: BLE001 — a lost chunk must not lose the rest
            log.warning(
                "read-lower-thirds: map chunk output unreadable",
                extra={
                    "output_uri": output_uri,
                    "chunk_index": chunk.get("index"),
                    "error": str(exc),
                    "correlation_id": ctx.correlation_id,
                },
            )
            skipped += 1
            continue
        payload = document.get("data") if isinstance(document, dict) else None
        if not isinstance(payload, dict):
            skipped += 1
            continue
        image_uri = payload.get("image_uri")
        analysis = payload.get("analysis")
        if isinstance(image_uri, str) and image_uri and isinstance(analysis, dict):
            readings[image_uri] = analysis
        else:
            skipped += 1

    log.info(
        "READ_LOWER_THIRDS_MAP_COLLECTED",
        extra={
            "journal_event": "READ_LOWER_THIRDS_MAP_COLLECTED",
            "manifest_uri": manifest_uri,
            "chunks": len(chunks),
            "readings": len(readings),
            "chunks_skipped": skipped,
            "correlation_id": ctx.correlation_id,
        },
    )
    return readings


#: The efforts the Models Service accepts as ``input.reasoning.effort``.
_REASONING_EFFORTS = ("low", "medium", "high")


def _resolve_reasoning_effort(config: dict[str, Any]) -> str | None:
    """The configured reasoning effort (1.2.0), or ``None`` to send no setting.

    Absent means ``low``, the manifest default; ``none`` or ``""`` sends no
    reasoning setting, the request 1.1.0 sent.
    """
    raw = config.get("reasoningEffort", "low")
    if raw is None:
        raw = "low"
    if raw == "" or raw == "none":
        return None
    if raw not in _REASONING_EFFORTS:
        raise ValueError(
            "read-lower-thirds: reasoningEffort must be one of none, low, medium or high, "
            f"got {raw!r}"
        )
    return str(raw)


def read_one_frame(
    ctx: NodeContext,
    frame_uri: str,
    *,
    model_ref: Any,
    prompt_id: str,
    prompt_ref: dict[str, Any],
    binding: str,
    safety_metadata: dict[str, Any],
    max_tokens: int | None,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    """Read one frame's on-screen text via the vision model; return its analysis.

    The image travels as the ``image`` media variable (never ``input.messages`` — a
    compiled prompt owns the whole message structure), exactly as ``analyze-image`` does.
    """
    image_url = _fetchable_url(frame_uri)
    invoke_input: dict[str, Any] = {}
    if max_tokens is not None:
        invoke_input["maxTokens"] = max_tokens
    if reasoning_effort is not None:
        invoke_input["reasoning"] = {"effort": reasoning_effort}

    result = ctx.models.invoke(
        model=model_ref,
        input=invoke_input,
        mode="chat",
        prompt={
            "type": "prompt_service",
            "promptRef": prompt_ref,
            "variables": {_IMAGE_VARIABLE: image_url},
        },
        metadata=safety_metadata,
    )
    ctx.record_model_invocation_from_result(result, prompt_id=prompt_id, prompt_alias=binding)
    text = _analysis_text(result)
    parsed = _parse_json_object(text)
    return parsed if isinstance(parsed, dict) else {**_EMPTY_CARD, "text": text}


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Read each extracted frame's name card, keeping the speaker join intact."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    model_ref = config.get("model")
    if not model_ref:
        raise ValueError("read-lower-thirds: 'model' config field is required")

    prompt_ref = _prompt_reference(config)
    prompt_id = prompt_ref["promptId"]
    binding = _prompt_label(prompt_ref)

    frames_path = config.get("framesPath") or "frames"
    frame_uri_field = str(config.get("frameUriField") or "frameUri")
    max_tokens = _resolve_max_tokens(config)
    reasoning_effort = _resolve_reasoning_effort(config)
    fail_on_error = bool(config.get("failOnError", False))

    #: When set, a map-items fan-out already made the vision calls; this node only
    #: re-attaches each reading to its frame. Empty/absent keeps the inline path.
    map_manifest_uri = str(config.get("mapManifestUri") or "").strip()

    raw_frames = _walk(data, frames_path or None)
    frames = [f for f in raw_frames if isinstance(f, dict)] if isinstance(raw_frames, list) else []

    # Aggregating mode: collect the Map's readings once, keyed by the frame URI
    # analyze-image echoed back as image_uri. Done before the loop so one manifest
    # read serves every frame.
    map_readings = readings_from_map(ctx, map_manifest_uri, log) if map_manifest_uri else None

    read = errors = named = 0
    out_frames: list[dict[str, Any]] = []
    for frame in frames:
        frame_uri = frame.get(frame_uri_field)
        enriched = dict(frame)
        if not isinstance(frame_uri, str) or not frame_uri.strip():
            # A frame with no URI cannot be read; keep it (speaker join intact)
            # with an empty card so downstream aggregation simply ignores it.
            enriched["analysis"] = dict(_EMPTY_CARD)
            enriched["read_error"] = "missing frame uri"
            errors += 1
            out_frames.append(enriched)
            continue
        if map_readings is not None:
            analysis = map_readings.get(frame_uri)
            if isinstance(analysis, dict):
                enriched["analysis"] = analysis
                read += 1
                if analysis.get("nameCard") and analysis.get("name"):
                    named += 1
            else:
                # The Map produced no reading for this frame — a failed or lost
                # chunk. Degrade exactly as an inline read failure does.
                if fail_on_error:
                    raise ValueError(
                        "read-lower-thirds: no reading in the map output for frame "
                        f"{frame_uri!r}; the chunk that should have read it failed"
                    )
                enriched["analysis"] = dict(_EMPTY_CARD)
                enriched["read_error"] = "no reading in map output"
                errors += 1
            out_frames.append(enriched)
            continue
        try:
            analysis = read_one_frame(
                ctx,
                frame_uri,
                model_ref=model_ref,
                prompt_id=prompt_id,
                prompt_ref=prompt_ref,
                binding=binding,
                safety_metadata=_invoke_metadata(config),
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
            )
            enriched["analysis"] = analysis
            read += 1
            if analysis.get("nameCard") and analysis.get("name"):
                named += 1
        except Exception as exc:  # noqa: BLE001 — one frame must not lose the rest
            if fail_on_error:
                raise
            log.warning(
                "read-lower-thirds: frame read failed",
                extra={
                    "frame_uri": frame_uri,
                    "speaker_id": frame.get("speaker_id"),
                    "error": str(exc),
                    "correlation_id": ctx.correlation_id,
                },
            )
            enriched["analysis"] = dict(_EMPTY_CARD)
            enriched["read_error"] = str(exc)
            errors += 1
        out_frames.append(enriched)

    log.info(
        "READ_LOWER_THIRDS_COMPLETED",
        extra={
            "journal_event": "READ_LOWER_THIRDS_COMPLETED",
            "frames_seen": len(frames),
            "frames_read": read,
            "frames_failed": errors,
            "cards_named": named,
            "mode": "aggregating" if map_manifest_uri else "inline",
            "correlation_id": ctx.correlation_id,
        },
    )

    out = dict(data)
    out["frames"] = out_frames
    out["frame_count"] = len(out_frames)
    out["named_count"] = named
    return NodeOutput(data=out)


def _resolve_max_tokens(config: dict[str, Any]) -> int | None:
    """Resolve max output tokens: configured value, else the default; 0 = provider."""
    raw = config.get("maxTokens")
    if raw is None or raw == "":
        return _DEFAULT_MAX_TOKENS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_MAX_TOKENS
    if value <= 0:
        return None
    return value
