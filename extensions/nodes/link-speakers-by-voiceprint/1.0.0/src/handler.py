"""link-speakers-by-voiceprint node handler (1.0.0).

The optional voiceprint fallback for cross-window speaker linking. It
reads the stitch node's output (``transcript_uri`` + ``voiceprint_utterances``), voiceprints
those utterances with the deployed WeSpeaker model through the Models Service (the same
request ``voice-embed-batches`` sends), matches each speaker that overlap co-occurrence left
unlinked against the already-global speakers by voiceprint centroid, writes a NEW relinked
document to the execution prefix (never overwriting the stitch node's), and returns the I4
node output with a ``links`` list.

It embeds for itself rather than sitting behind ``voice-embed-batches`` → ``voice-embed``
because the common case has nothing to embed: a single-window asset yields
``voiceprint_utterances: []``, which ``voice-embed-batches`` refuses. A pre-computed
``embeddings_artifact`` on the input is still honoured.

Pass-through: when the transcript has nothing left to link (``speaker_scope: asset``, no
``link_method: none``) or there are no embeddings, the document is re-emitted unchanged, no
model is called, and ``links`` is empty. The relinking logic lives in ``voiceprint_link.py``
and the request in ``embed_client.py``, both unit-tested without AWS.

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
from embed_client import EmbedError, embed_utterances  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)
from node_middleware.artifact_io import read_artifact  # noqa: E402
from voiceprint_link import LinkParams, VoiceprintLinkError, relink_by_voiceprint  # noqa: E402

__all__ = [
    "handler",
    "resolve_transcript_ref",
    "resolve_utterances",
    "embed_for_linking",
    "read_embeddings",
    "build_params",
]

logger = logging.getLogger(__name__)

#: Same soft floor ``voice-embed-batches`` applies (``SOFT_EMBEDDING_MIN_SEC`` is 0.30); the
#: stitch node already only offers segments >= voiceprintMinSegmentSeconds (1.5 s).
DEFAULT_MIN_EMBEDDING_SECONDS = 0.75
#: Bounded inline wait. One small request against a Lambda model; well inside the node's
#: 300 s timeout with room for a cold start.
DEFAULT_MAX_WAIT_SECONDS = 240.0
DEFAULT_POLL_INTERVAL_SECONDS = 3.0

JOURNAL_RELINKED = "VOICEPRINT_RELINKED"
JOURNAL_PASSTHROUGH = "VOICEPRINT_PASSTHROUGH"

#: The relinked document's filename under the node's artifacts prefix. DISTINCT from the
#: stitch node's name so a relink can never overwrite the stitch output.
TRANSCRIPT_NAME = "transcripts/relinked_transcript.json"


def build_params(config: dict[str, Any]) -> LinkParams:
    value = config.get("similarityThreshold")
    if value is None:
        return LinkParams()
    try:
        threshold = float(value)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"similarityThreshold is not a number: {value!r}") from exc
    try:
        return LinkParams(similarity_threshold=threshold)
    except VoiceprintLinkError as exc:
        raise NodeContractError(str(exc)) from exc


def resolve_transcript_ref(config: dict[str, Any], data: dict[str, Any]) -> str:
    """The stitched transcript URI: the whole-value ``transcriptRef`` config, else the
    primary input's ``transcript_uri``."""
    ref = config.get("transcriptRef") or data.get("transcript_uri") or data.get("transcriptUri")
    ref = str(ref or "").strip()
    if not ref:
        raise NodeContractError(
            "no transcript to relink: set transcriptRef to the stitch node's transcript_uri "
            f"(a whole-value {{{{...}}}} reference). Input keys: {sorted(data)}."
        )
    if not ref.startswith("s3://"):
        raise NodeContractError(f"transcriptRef must be an s3:// URI, got {ref!r}")
    return ref


def _float_config(config: dict[str, Any], key: str, default: float) -> float:
    value = config.get(key)
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"{key} is not a number: {value!r}") from exc


def resolve_utterances(config: dict[str, Any], data: dict[str, Any]) -> list[dict[str, Any]]:
    """The stitch node's ``voiceprint_utterances``: whole-value ``utterancesRef``, else input."""
    configured = config.get("utterancesRef")
    if isinstance(configured, str) and "{{" in configured:
        raise NodeContractError(
            f"the 'utterancesRef' reference {configured!r} did not resolve — the stitch "
            "node's output was not present"
        )
    raw = configured if isinstance(configured, list) else data.get("voiceprint_utterances")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise NodeContractError(f"voiceprint_utterances must be a list, got {type(raw).__name__}")
    return raw


def embed_for_linking(
    ctx: NodeContext, config: dict[str, Any], utterances: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Voiceprint the utterances through the Models Service; ``([], [])`` when there are none."""
    if not utterances:
        return [], []
    audio_uri = str(config.get("audioUri") or "").strip()
    if not audio_uri or "{{" in audio_uri:
        raise NodeContractError(
            "audioUri is required when there are speakers to link by voiceprint — point it at "
            "audio-normalize's asr_derivative (e.g. "
            "{{nodes.audio_normalize.output.asr_derivative.uri}})"
        )
    try:
        return embed_utterances(
            ctx.models,
            utterances,
            audio_uri=audio_uri,
            min_seconds=_float_config(config, "minEmbeddingSeconds", DEFAULT_MIN_EMBEDDING_SECONDS),
            max_wait_seconds=_float_config(config, "maxWaitSeconds", DEFAULT_MAX_WAIT_SECONDS),
            poll_interval_seconds=_float_config(
                config, "pollIntervalSeconds", DEFAULT_POLL_INTERVAL_SECONDS
            ),
            metadata={
                "nodeId": ctx.node_id,
                "instanceId": ctx.instance_id,
                "pipelineId": ctx.pipeline_id,
                "executionId": ctx.execution_id,
            },
        )
    except EmbedError as exc:
        raise NodeContractError(str(exc)) from exc


def read_embeddings(ctx: NodeContext, data: dict[str, Any]) -> list[dict[str, Any]]:
    """Read a pre-computed voice-embed embeddings artifact into ``{id, embedding}`` rows.

    Optional: the pipeline normally lets this node embed for itself (see
    ``embed_client``). An absent artifact is a real, non-error outcome. A reference that is
    present but unreadable is a failure — the embeddings exist and are simply unread (the
    voice-embed convention)."""
    reference = data.get("embeddings_artifact")
    if not isinstance(reference, dict):
        return []
    try:
        return list(read_artifact(ctx.s3.client, reference))
    except Exception as exc:  # noqa: BLE001
        raise NodeContractError(
            f"the voiceprint embeddings at {reference.get('uri')} could not be read: {exc}. "
            "The embeddings exist (voice-embed succeeded), so this is a transport or "
            "integrity failure, not an empty result."
        ) from exc


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}
    params = build_params(config)

    transcript_ref = resolve_transcript_ref(config, data)
    document = ctx.s3.get_json(transcript_ref)
    errors = contract.validate_document(document)
    if errors:
        raise NodeContractError(
            f"the stitched transcript {transcript_ref} violates the speech-transcript "
            f"contract before relinking: {errors[0]}"
        )

    # A pre-computed artifact wins (a graph that already ran voice-embed); otherwise embed the
    # stitch node's voiceprint_utterances here — and only when there are any, which is never
    # for a single-window asset.
    embeddings = read_embeddings(ctx, data)
    embed_skipped: list[dict[str, Any]] = []
    if not embeddings:
        embeddings, embed_skipped = embed_for_linking(ctx, config, resolve_utterances(config, data))
    if embed_skipped:
        log.info(
            "VOICEPRINT_UTTERANCES_SKIPPED",
            extra={
                "journal_event": "VOICEPRINT_UTTERANCES_SKIPPED",
                "skipped": len(embed_skipped),
                "correlation_id": ctx.correlation_id,
            },
        )

    try:
        result = relink_by_voiceprint(document, embeddings, params)
    except VoiceprintLinkError as exc:
        raise NodeContractError(str(exc)) from exc

    relinked = result["document"]
    contract.assert_valid(relinked)

    transcript_uri = ctx.s3.node_artifact_uri(ctx.instance_id, TRANSCRIPT_NAME)
    ctx.s3.put_json(transcript_uri, relinked)

    if result["links"]:
        log.info(
            JOURNAL_RELINKED,
            extra={
                "journal_event": JOURNAL_RELINKED,
                "links": len(result["links"]),
                "speaker_count": result["speaker_count"],
                "speaker_scope": result["speaker_scope"],
                "correlation_id": ctx.correlation_id,
            },
        )
    else:
        log.info(
            JOURNAL_PASSTHROUGH,
            extra={
                "journal_event": JOURNAL_PASSTHROUGH,
                "detail": "nothing to link or no embeddings; transcript passed through",
                "speaker_scope": result["speaker_scope"],
                "correlation_id": ctx.correlation_id,
            },
        )

    return NodeOutput(
        data={
            "transcript_uri": transcript_uri,
            "status": result["status"],
            "incomplete_reason": result["incomplete_reason"],
            "language": result["language"],
            "audio_duration_sec": config.get("audioDurationSeconds")
            if config.get("audioDurationSeconds") is not None
            else result["duration_seconds"],
            "window_count": _window_count(relinked),
            "speaker_count": result["speaker_count"],
            "speaker_scope": result["speaker_scope"],
            "sentences": result["sentences"],
            "voiceprint_utterances": [],
            "seams": result["seams"],
            "warnings": result["warnings"],
            "links": result["links"],
        }
    )


def _window_count(document: dict[str, Any]) -> int:
    windows = {
        seg.get("window_index")
        for seg in document.get("segments", [])
        if isinstance(seg, dict) and seg.get("window_index") is not None
    }
    return len(windows)
