"""stitch-diarized-windows node handler (1.0.0).

Collects every MOSS window after a ``map-items`` fan-out of ``transcribe-window-submit``,
de-duplicates the overlapping seams, links native speaker labels across windows by overlap
co-occurrence, writes ONE asset-wide ``speech-transcript.v1`` document to the execution
prefix, and returns the I4 node output (sentences for ``build-diarization-output`` plus
``voiceprint_utterances`` for the optional voiceprint-linking pass).

Deterministic and pure once the window documents are in hand: every window decoded the
unchanged asset audio with an explicit region, so its timestamps are already in asset time
and no offset arithmetic happens here. The seam and linking logic lives in ``stitch.py`` and
is unit-tested without AWS; this file is the I/O and middleware around it.

Fetch, not callback: like ``transcribe-window-collect``, each Map iteration was resumed by
its job's completion event before this runs, so the Models Service already holds every job.
We read each chunk's handle off the map manifest, fetch the finished job, and read
``result.output.transcriptUri`` (a window ``speech-transcript.v1`` document) with
``ctx.s3.get_json``.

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

import speech_transcript_contract as contract  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)
from stitch import StitchError, StitchParams, stitch_windows  # noqa: E402

__all__ = ["handler", "collect_window_documents", "resolve_manifest_uri", "build_params"]

logger = logging.getLogger(__name__)

JOURNAL_STITCHED = "WINDOW_STITCH_DONE"
JOURNAL_WINDOW_FAILED = "WINDOW_STITCH_WINDOW_FAILED"

#: The stitched document's filename under the node's artifacts prefix.
TRANSCRIPT_NAME = "transcripts/stitched_transcript.json"


def build_params(config: dict[str, Any]) -> StitchParams:
    """Map node configuration to the pure StitchParams."""

    def _num(key: str, default: float) -> float:
        value = config.get(key)
        if value is None:
            return default
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise NodeContractError(f"parameter {key!r} is not a number: {value!r}") from exc

    def _int(key: str, default: int) -> int:
        value = config.get(key)
        if value is None:
            return default
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise NodeContractError(f"parameter {key!r} is not an integer: {value!r}") from exc

    try:
        return StitchParams(
            overlap_seconds=_num("overlapSeconds", 120.0),
            min_link_seconds=_num("minLinkSeconds", 3.0),
            min_link_fraction=_num("minLinkFraction", 0.5),
            voiceprint_segments_per_speaker=_int("voiceprintSegmentsPerSpeaker", 5),
            voiceprint_min_segment_seconds=_num("voiceprintMinSegmentSeconds", 1.5),
            language_fallback=str(config.get("languageFallback") or "en"),
        )
    except StitchError as exc:
        raise NodeContractError(str(exc)) from exc


def resolve_manifest_uri(data: dict[str, Any]) -> str | None:
    """The map manifest to walk, or ``None`` for a Map that had no items (no speech)."""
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


def _transcript_uri(job: dict[str, Any]) -> str | None:
    """``result.output.transcriptUri`` from a finished job record (envelope-tolerant)."""
    record = job if isinstance(job, dict) else {}
    inner = record.get("data")
    if isinstance(inner, dict) and "result" in inner:
        record = inner
    result = record.get("result") if isinstance(record.get("result"), dict) else {}
    output = result.get("output") if isinstance(result.get("output"), dict) else {}
    uri = output.get("transcriptUri") or output.get("transcript_uri")
    return str(uri) if uri else None


def _job_status(job: dict[str, Any]) -> str:
    record = job if isinstance(job, dict) else {}
    status = record.get("status")
    if not status and isinstance(record.get("data"), dict):
        status = record["data"].get("status")
    return str(status or "").lower()


def collect_window_documents(
    ctx: NodeContext,
    manifest_uri: str,
    *,
    fail_on_incomplete: bool,
    log: Any,
) -> tuple[list[tuple[int, dict[str, Any]]], list[dict[str, Any]], str | None]:
    """Fetch every window's finished job and read its validated transcript document.

    Returns ``(indexed_docs, warnings, incomplete_reason)`` with ``indexed_docs`` the
    ``(window_index, document)`` pairs in window order. A window whose job failed, is unreadable, or whose document fails the contract's
    semantic validator becomes a warning (and ``incomplete_reason = 'window_failed'``) under
    ``fail_on_incomplete=False``; it fails the node otherwise.
    """
    manifest = ctx.s3.get_json(manifest_uri)
    chunks = manifest.get("chunks") if isinstance(manifest, dict) else None
    if not isinstance(chunks, list) or not chunks:
        raise NodeContractError(
            f"map manifest {manifest_uri} lists no chunks. A windowed fan-out that produced "
            "nothing is a broken wire, not a silent asset (which yields no planned windows "
            "and map-items reports `empty: true`)."
        )
    if ctx.models is None:
        raise RuntimeError("ctx.models is not configured (MODELS_SERVICE_URL missing?).")

    indexed: list[tuple[int, dict[str, Any]]] = []
    warnings: list[dict[str, Any]] = []
    incomplete_reason: str | None = None

    for chunk in sorted(chunks, key=lambda entry: int(entry.get("index") or 0)):
        chunk_index = int(chunk.get("index") or 0)
        output_uri = str(chunk.get("output_uri") or "")
        if not output_uri:
            raise NodeContractError(
                f"map manifest {manifest_uri} chunk {chunk_index} names no output document."
            )
        failure: str | None = None
        document: dict[str, Any] | None = None
        try:
            handle = ctx.s3.get_json(output_uri)
            payload = handle.get("data") if isinstance(handle, dict) else None
            if not isinstance(payload, dict):
                raise NodeContractError(
                    f"map chunk output {output_uri} carries no 'data' envelope."
                )
            job_id = str(payload.get("job_id") or payload.get("jobId") or "").strip()
            index = int(payload.get("index") if payload.get("index") is not None else chunk_index)
            if not job_id:
                raise NodeContractError(
                    f"map chunk output {output_uri} carries no 'job_id'. The Map's processor "
                    "must be transcribe-window-submit."
                )
            job = ctx.models.get_job(job_id)
            if _job_status(job) != "succeeded":
                failure = f"window {index} job {job_id} is {_job_status(job)!r}, not succeeded"
            else:
                transcript_uri = _transcript_uri(job)
                if not transcript_uri:
                    failure = f"window {index} job {job_id} has no result.output.transcriptUri"
                else:
                    document = ctx.s3.get_json(transcript_uri)
                    errors = contract.validate_document(document)
                    if errors:
                        failure = (
                            f"window {index} transcript {transcript_uri} violates the "
                            f"speech-transcript contract: {errors[0]}"
                        )
        except NodeContractError:
            raise
        except Exception as exc:  # noqa: BLE001 — a fetch/parse failure is a window failure
            index = chunk_index
            failure = f"window {chunk_index}: {exc}"

        if failure is not None or document is None:
            message = failure or f"window {chunk_index} produced no transcript document"
            if fail_on_incomplete:
                raise NodeContractError(message)
            incomplete_reason = "window_failed"
            warnings.append(
                {"code": "window_failed", "message": message, "window_index": chunk_index}
            )
            log.warning(
                JOURNAL_WINDOW_FAILED,
                extra={
                    "journal_event": JOURNAL_WINDOW_FAILED,
                    "chunk_index": chunk_index,
                    "detail": message,
                    "correlation_id": ctx.correlation_id,
                },
            )
            continue
        indexed.append((index, document))

    indexed.sort(key=lambda pair: pair[0])
    return indexed, warnings, incomplete_reason


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}
    params = build_params(config)
    fail_on_incomplete = bool(config.get("failOnIncompleteWindow", False))
    representation_id = config.get("representationId") or None

    manifest_uri = resolve_manifest_uri(data)
    if manifest_uri is None:
        raise NodeContractError(
            "the windowed fan-out had no items; there is nothing to stitch. A diarizing "
            "transcription pipeline should not reach this node with an empty map."
        )

    indexed_docs, collect_warnings, collect_reason = collect_window_documents(
        ctx, manifest_uri, fail_on_incomplete=fail_on_incomplete, log=log
    )
    window_docs = [doc for _, doc in indexed_docs]
    if not window_docs:
        raise NodeContractError(
            "no window produced a usable transcript; an all-failed fan-out cannot be stitched."
        )

    language = None
    for doc in window_docs:
        if isinstance(doc, dict) and doc.get("language"):
            language = doc["language"]
            break

    duration = data.get("audio_duration_sec") or data.get("duration_seconds")
    try:
        result = stitch_windows(
            window_docs,
            params,
            window_indices=[index for index, _ in indexed_docs],
            duration_seconds=float(duration) if duration is not None else None,
            language=language,
            representation_id=representation_id,
        )
    except StitchError as exc:
        raise NodeContractError(str(exc)) from exc

    document = result["document"]

    # Fold in the collect-stage warnings and downgrade status if any window failed.
    if collect_warnings:
        document["warnings"] = list(document["warnings"]) + collect_warnings
        if collect_reason:
            document["status"] = "incomplete"
            document["incomplete_reason"] = collect_reason
            result["status"] = "incomplete"
            result["incomplete_reason"] = collect_reason

    # The emitted document must hold the contract — fail loudly rather than write a bad doc.
    contract.assert_valid(document)

    transcript_uri = ctx.s3.node_artifact_uri(ctx.instance_id, TRANSCRIPT_NAME)
    ctx.s3.put_json(transcript_uri, document)

    log.info(
        JOURNAL_STITCHED,
        extra={
            "journal_event": JOURNAL_STITCHED,
            "window_count": result["window_count"],
            "speaker_count": result["speaker_count"],
            "speaker_scope": result["speaker_scope"],
            "segment_count": len(document["segments"]),
            "status": document["status"],
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "transcript_uri": transcript_uri,
            "status": document["status"],
            "incomplete_reason": document["incomplete_reason"],
            "language": result["language"],
            "audio_duration_sec": result["duration_seconds"],
            "window_count": result["window_count"],
            "speaker_count": result["speaker_count"],
            "speaker_scope": result["speaker_scope"],
            "sentences": result["sentences"],
            "voiceprint_utterances": result["voiceprint_utterances"],
            "seams": result["seams"],
            "warnings": document["warnings"],
        }
    )
