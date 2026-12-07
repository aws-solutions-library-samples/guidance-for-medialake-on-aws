"""Collect every window's finished transcription after the durable per-window fan-out.

``map-items`` (processor: ``transcribe-window-submit``) → this → ``transcribe-speech``.

The collect half of what ``transcribe-window@1.0.0`` did in one Lambda. By the time this
runs, every Map iteration has been RESUMED by its job's completion event, so there is
nothing to wait for: each chunk output carries the ``job_id`` the submit node wrote, and the
Models Service already holds the result. This node walks the map manifest, fetches each job
once, and concatenates the windows' cues into one series in asset time — shaped exactly like
a Models job's own ``result.output`` block, because that is what ``transcribe-speech``
consumes on its inline path. Clamping, merge threshold, text join, quality block and
transcript summary therefore stay the SAME code for a windowed asset as for a short one.

Why fetch here rather than read the callback: the completion router's ``SendTaskSuccess``
payload is a POINTER (``payload_uri``, ``status``), deliberately, because a result can exceed
EventBridge's detail limit. The job record is the source of truth for the cues, and
``ctx.models.get_job`` is how every other collector (``align-words``, ``split-sentences``)
reads a finished job — so this one does too.

No offset arithmetic anywhere: every window decoded the same unchanged audio with explicit
regions, so the cues come back in asset time already. See ``decode.concat_segments``.

"""

from __future__ import annotations

import contextlib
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

from decode import DecodeError, concat_segments, terminal_status  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)

__all__ = ["handler", "collect_windows", "resolve_manifest_uri"]

logger = logging.getLogger(__name__)

JOURNAL_COLLECTED = "WINDOW_TRANSCRIBE_COLLECTED"
JOURNAL_WINDOW_MISSING = "WINDOW_TRANSCRIBE_WINDOW_MISSING"
JOURNAL_EMPTY = "WINDOW_TRANSCRIBE_EMPTY"


def resolve_manifest_uri(data: dict[str, Any]) -> str | None:
    """The map manifest to walk, or ``None`` for a Map that had no items.

    ``map-items`` reports a zero-item run as ``empty: true`` with no chunks; that is the
    planner finding no speech, and it is answered with an empty transcript rather than a
    refusal — the same answer ``transcribe-speech`` gives its own empty manifest.
    """
    if data.get("empty") is True:
        return None
    manifest_uri = str(data.get("manifest_uri") or "").strip()
    if not manifest_uri:
        raise NodeContractError(
            "no 'manifest_uri' to collect from. This node reads map-items' output (reduce "
            f"strategy 'manifest'); keys present: {sorted(data)}. Wire it downstream of the "
            "Map whose processor is transcribe-window-submit."
        )
    if not manifest_uri.startswith("s3://"):
        raise NodeContractError(f"manifest_uri must be an s3:// URI, got {manifest_uri!r}")
    return manifest_uri


def _decoded_output(job: dict[str, Any]) -> dict[str, Any]:
    """The ASR's own output block from a succeeded job record (envelope-tolerant)."""
    record = job if isinstance(job, dict) else {}
    inner = record.get("data")
    if isinstance(inner, dict) and "result" in inner:
        record = inner
    result = record.get("result") if isinstance(record.get("result"), dict) else {}
    output = result.get("output") if isinstance(result.get("output"), dict) else {}
    return output


def _failure_text(job: dict[str, Any]) -> str:
    record = job if isinstance(job, dict) else {}
    inner = record.get("data")
    if isinstance(inner, dict):
        record = {**record, **inner}
    result = record.get("result")
    if isinstance(result, dict):
        error = result.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error.get("code") or "")
        if error:
            return str(error)
    for key in ("error", "errorMessage", "error_message", "failureReason", "reason"):
        if record.get(key):
            return str(record[key])
    return ""


def collect_windows(
    ctx: NodeContext,
    manifest_uri: str,
    *,
    fail_on_missing: bool,
    log: Any,
) -> tuple[list[dict[str, Any]], int]:
    """Read every chunk's handle off the manifest and fetch its finished job.

    Returns ``(windows, failed)`` where each window is
    ``{index, start, end, content_seconds, region_count, job_id, segments, language,
    language_confidence}`` and ``failed`` counts the chunks dropped under
    ``fail_on_missing=False``.
    """
    manifest = ctx.s3.get_json(manifest_uri)
    chunks = manifest.get("chunks") if isinstance(manifest, dict) else None
    if not isinstance(chunks, list) or not chunks:
        raise NodeContractError(
            f"map manifest {manifest_uri} lists no chunks. The windowed fan-out produced "
            "nothing, which is a broken wire rather than an asset with no speech — a "
            "genuinely silent asset yields no planned windows and map-items reports "
            "`empty: true` instead."
        )
    if ctx.models is None:
        raise RuntimeError(
            "ctx.models is not configured; cannot reach the Models Service "
            "(MODELS_SERVICE_URL missing?)."
        )

    windows: list[dict[str, Any]] = []
    failed = 0
    for chunk in sorted(chunks, key=lambda entry: int(entry.get("index") or 0)):
        chunk_index = int(chunk.get("index") or 0)
        output_uri = str(chunk.get("output_uri") or "")
        if not output_uri:
            raise NodeContractError(
                f"map manifest {manifest_uri} chunk {chunk_index} names no output document; "
                "that window's transcript would be silently dropped."
            )
        try:
            document = ctx.s3.get_json(output_uri)
        except Exception as exc:
            if fail_on_missing:
                raise NodeContractError(
                    f"chunk {chunk_index} output {output_uri} is unreadable ({exc}). The "
                    "iteration failed before its submit wrote a handle, so there is no job "
                    "to collect for that window."
                ) from exc
            failed += 1
            log.warning(
                JOURNAL_WINDOW_MISSING,
                extra={
                    "journal_event": JOURNAL_WINDOW_MISSING,
                    "chunk_index": chunk_index,
                    "detail": f"unreadable output document: {exc}",
                    "correlation_id": ctx.correlation_id,
                },
            )
            continue
        payload = document.get("data") if isinstance(document, dict) else None
        if not isinstance(payload, dict):
            raise NodeContractError(
                f"map chunk output {output_uri} carries no 'data' envelope; a node output "
                "document always has one, so this is not a handle that can be collected."
            )
        job_id = str(payload.get("job_id") or payload.get("jobId") or "").strip()
        if not job_id:
            raise NodeContractError(
                f"map chunk output {output_uri} carries no 'job_id' (data keys: "
                f"{sorted(payload)}). The Map's processor must be transcribe-window-submit, "
                "which writes one; a different processor cannot produce a transcript here."
            )

        job = ctx.models.get_job(job_id)
        try:
            status, succeeded = terminal_status(job)
        except DecodeError as exc:
            raise NodeContractError(f"window {payload.get('index')} job {job_id}: {exc}") from exc
        if succeeded is not True:
            detail = _failure_text(job)
            message = (
                f"window {payload.get('index')} job {job_id} is {status!r}, not succeeded"
                + (f": {detail}" if detail else "")
                + ". The iteration was resumed by this job's completion event, so a "
                "non-terminal status here means the callback resumed the wrong iteration "
                "or the job record is stale."
            )
            if fail_on_missing or succeeded is None:
                raise NodeContractError(message)
            failed += 1
            log.warning(
                JOURNAL_WINDOW_MISSING,
                extra={
                    "journal_event": JOURNAL_WINDOW_MISSING,
                    "chunk_index": chunk_index,
                    "job_id": job_id,
                    "detail": message,
                    "correlation_id": ctx.correlation_id,
                },
            )
            continue

        output = _decoded_output(job)
        segments = output.get("segments")
        segments = segments if isinstance(segments, list) else []
        confidence = output.get("languageConfidence")
        if confidence is None:
            confidence = output.get("language_confidence")
        parsed_confidence: float | None = None
        if confidence is not None:
            with contextlib.suppress(TypeError, ValueError):
                parsed_confidence = float(confidence)
        windows.append(
            {
                "index": int(payload.get("index") or 0),
                "start": payload.get("start"),
                "end": payload.get("end"),
                "content_seconds": float(payload.get("content_seconds") or 0.0),
                "region_count": int(payload.get("region_count") or 0),
                "job_id": job_id,
                "model": payload.get("model"),
                "segments": segments,
                "language": output.get("language") or payload.get("requested_language"),
                "language_confidence": parsed_confidence,
                "quality": output.get("quality")
                if isinstance(output.get("quality"), dict)
                else None,
            }
        )
        log.info(
            JOURNAL_COLLECTED,
            extra={
                "journal_event": JOURNAL_COLLECTED,
                "job_id": job_id,
                "window_index": payload.get("index"),
                "segment_count": len(segments),
                "correlation_id": ctx.correlation_id,
            },
        )
    return windows, failed


#: Quality counts a window reports, summed across windows.
_QUALITY_COUNTS = ("wordTimingsEstimatedSegments", "wordProbabilitiesUnavailableSegments")
#: Quality means, weighted by each window's speech seconds.
_QUALITY_MEANS = ("score", "avgLogprob", "noSpeechProb")


def combine_quality(windows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """One quality block for the whole asset, from each window's block.

    Before 1.0.2 the windows' quality was dropped, so a windowed transcript reported none:
    no loop verdict, and no count of segments whose word timings were estimated or whose
    words carry no decoder score. Counts are summed, the loop signal takes the worst
    window, and the scores are means weighted by speech seconds. None when no window
    reported quality (the field stays "not measured", not zero).
    """
    reported = [
        (w["quality"], max(float(w.get("content_seconds") or 0.0), 0.0))
        for w in windows
        if w.get("quality")
    ]
    if not reported:
        return None
    out: dict[str, Any] = {}
    for key in _QUALITY_MEANS:
        pairs = [
            (q[key], weight)
            for q, weight in reported
            if isinstance(q.get(key), (int, float)) and not isinstance(q.get(key), bool)
        ]
        total = sum(weight for _, weight in pairs)
        if pairs:
            out[key] = (
                round(sum(value * weight for value, weight in pairs) / total, 6)
                if total > 0
                else round(sum(value for value, _ in pairs) / len(pairs), 6)
            )
        else:
            out[key] = None
    ratios = [
        q["compressionRatio"]
        for q, _ in reported
        if isinstance(q.get("compressionRatio"), (int, float))
    ]
    if ratios:
        out["compressionRatio"] = max(ratios)
    out["probableLoop"] = any(q.get("probableLoop") is True for q, _ in reported)
    for key in _QUALITY_COUNTS:
        values = [
            q[key]
            for q, _ in reported
            if isinstance(q.get(key), int) and not isinstance(q.get(key), bool)
        ]
        if values:
            out[key] = sum(values)
    return out


def _empty_output() -> NodeOutput:
    return NodeOutput(
        data={
            "asr_output": {
                "segments": [],
                "language": None,
                "languageConfidence": None,
                "quality": None,
            },
            "segments": [],
            "segment_count": 0,
            "window_count": 0,
            "failed_windows": 0,
            "windows": [],
            "region_count": 0,
            "language": None,
            "languages_detected": [],
            "language_confidence": None,
            "content_seconds": 0.0,
            "empty": True,
        }
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Fetch every window's finished job and emit the cues as one series."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}
    fail_on_missing = bool(config.get("failOnMissingWindow", True))

    manifest_uri = resolve_manifest_uri(data)
    if manifest_uri is None:
        log.info(
            JOURNAL_EMPTY,
            extra={
                "journal_event": JOURNAL_EMPTY,
                "detail": "The windowed fan-out had no items; there is no speech.",
                "correlation_id": ctx.correlation_id,
            },
        )
        return _empty_output()

    windows, failed = collect_windows(ctx, manifest_uri, fail_on_missing=fail_on_missing, log=log)
    if not windows:
        raise NodeContractError(
            f"no window produced a transcript ({failed} dropped). An all-failed fan-out is "
            "not an asset with no speech."
        )

    segments = concat_segments([(entry["index"], entry["segments"]) for entry in windows])
    languages = [entry["language"] for entry in windows if entry["language"]]
    confidences = [
        entry["language_confidence"]
        for entry in windows
        if entry["language_confidence"] is not None
    ]
    models = {str(entry.get("model")) for entry in windows if entry.get("model")}

    return NodeOutput(
        data={
            # Shaped exactly like a Models job's own ``result.output`` block — what
            # ``transcribe-speech`` consumes on its inline path.
            "asr_output": {
                "segments": segments,
                "language": languages[0] if languages else None,
                "languageConfidence": min(confidences) if confidences else None,
                "quality": combine_quality(windows),
            },
            "segments": segments,
            "segment_count": len(segments),
            "window_count": len(windows),
            "failed_windows": failed,
            "windows": [
                {
                    "index": entry["index"],
                    "start": entry["start"],
                    "end": entry["end"],
                    "content_seconds": entry["content_seconds"],
                    "job_id": entry["job_id"],
                    "segment_count": len(entry["segments"]),
                }
                for entry in windows
            ],
            # Total regions decoded; ``transcribe-speech`` reads ``region_count`` straight
            # off its inline input, so no template ref is needed.
            "region_count": sum(entry["region_count"] for entry in windows),
            "model": next(iter(models)) if len(models) == 1 else None,
            # One language per window; the first is reported and any disagreement is
            # published rather than hidden.
            "language": languages[0] if languages else None,
            "languages_detected": sorted(set(languages)),
            # The MINIMUM: the weakest window is what a consumer deciding whether to trust
            # the language should see.
            "language_confidence": min(confidences) if confidences else None,
            "content_seconds": round(sum(entry["content_seconds"] for entry in windows), 6),
            "manifest_uri": manifest_uri,
        }
    )
