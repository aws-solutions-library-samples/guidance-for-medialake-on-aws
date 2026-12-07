"""voice-embed-submit node handler (1.1.0).

1.1.0 adds ``utterances``: the utterances as a value (a whole-value reference such as
``{{nodes.speakers_plan.output.sentences}}``), read instead of ``utterancesPath`` when
set. A live hour lists its new stretch's utterances in one step and stages that
stretch's audio in the next, so the utterances are not on this step's direct input. An
unresolved reference is refused, the same rule ``overlapRegions`` follows. Everything
else is 1.0.0's.

Submits one batch of utterances for WeSpeaker voiceprinting and hands a job handle to
`wait-for-async-job`. `voice-embed` reads the result.

WHAT AN UTTERANCE IS HERE

A **sentence**, not a speech turn. That is m2cv6's unit and it is not a guess: its
observed run trimmed 7 outliers from `num_sentences: 263`, and
``floor(263 * 0.03) = 7`` matches its `outlier_global_percentile: 97.0` exactly. So the
thing that gets one voiceprint, and later one speaker label, is one sentence.

The node is written against generic ``{id, start, end}`` items rather than anything
sentence-shaped, because that is all the arithmetic needs and it keeps this usable for a
speech-region input while `split-sentences` is being built.

EXCLUDE_OVERLAP IS DONE HERE, NOT IN THE IMAGE

m2cv6 sets ``embedding.exclude_overlap: true``. This node holds the overlap timeline
(from `diarize-segment`) and the subtraction is pure arithmetic, so it happens here where
it is exhaustively testable without audio — see :mod:`spans`. The image receives the
surviving spans and concatenates their audio into one utterance.

It matters more than it sounds. Measured against the real graph: excluding a one-second
interjection from a five-second sentence moves the voiceprint from 0.0876 to 0.0075
cosine distance from a clean reference of the same voice. An unexcluded overlap does not
produce an error, it produces a voiceprint sitting between two people — and the
clustering then merges two speakers or splits one.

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
from regions import (  # noqa: E402
    MIN_EMBEDDING_DURATION_SEC,
    SOFT_EMBEDDING_MIN_SEC,
    RegionError,
    build_regions,
    resolve_overlap,
)

__all__ = [
    "MAX_REGIONS",
    "MIN_EMBEDDING_DURATION_SEC",
    "MODELS_EVENT_SOURCE",
    "build_regions",
    "handler",
]

log = logging.getLogger(__name__)

MODELS_EVENT_SOURCE = "media-lake.models"
EMBED_MODE = "audio-embed"
EMBED_MODEL_ID = "wespeaker-voxceleb-resnet34-lm-onnx"

#: The most utterances one request may carry, restated so a caller is not told a different
#: limit depending on which side rejects first.
#:
#: 200, NOT the serving image's 256. The Models Service's own Zod schema for ``input.regions``
#: ends ``.max(200)`` (``backend/src/models/api/models.ts``), so 201-256 regions are rejected at
#: the REST boundary with "Invalid request body" — a message naming neither the field nor the
#: limit — before the image is reached. This said 256 until a 61-minute asset sent a batch of
#: exactly that and got the opaque rejection: any asset with 201-256 embeddable utterances would
#: have failed there, PAST this node's own check, with nothing to point at.
#:
#: Pinned to the schema by ``extensions/nodes/tests/test_embed_region_grading_agrees.py``.
MAX_REGIONS = 200


def _resolve(data: dict[str, Any], path: str) -> Any:
    cursor: Any = data
    for part in path.split("."):
        if not isinstance(cursor, dict) or part not in cursor:
            return None
        cursor = cursor[part]
    return cursor


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}

    audio_uri = str(
        config.get("audioUri") or _resolve(data, str(config.get("audioPath") or "audio_uri")) or ""
    ).strip()
    if not audio_uri.startswith("s3://"):
        raise NodeContractError(
            "no s3:// audio URI to embed from — set audioUri, or point audioPath at the "
            f"16 kHz mono WAV the utterances were timed against (resolved {audio_uri!r})"
        )

    utterances_path = str(config.get("utterancesPath") or "sentences")
    overlap_path = str(config.get("overlapPath") or "overlap_regions")

    floor = config.get("min_embedding_duration_sec")
    try:
        min_duration = MIN_EMBEDDING_DURATION_SEC if floor is None else float(floor)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"min_embedding_duration_sec must be a number: {exc}") from exc
    if min_duration < 0:
        raise NodeContractError("min_embedding_duration_sec must be >= 0")

    soft_floor = config.get("soft_embedding_min_sec")
    try:
        soft_duration = SOFT_EMBEDDING_MIN_SEC if soft_floor is None else float(soft_floor)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"soft_embedding_min_sec must be a number: {exc}") from exc
    if soft_duration < 0:
        raise NodeContractError("soft_embedding_min_sec must be >= 0")

    # The overlap timeline comes from `diarize-segment`, which is NOT this node's primary
    # upstream — the sentences are. So it is normally supplied as a whole-value template
    # (`{{nodes.<segment_alias>.output.overlap_regions}}`), which the resolver returns as a
    # real list rather than a string when the config value is a single reference. `overlapPath`
    # remains for the case where an upstream already carries it in the payload.
    #
    # `resolve_overlap` refuses a reference that did not resolve rather than falling back to
    # "no overlap"; see its docstring for why that fallback was the worst failure available.
    try:
        overlap: Any = resolve_overlap(config, data, overlap_path=overlap_path, resolve=_resolve)
    except RegionError as exc:
        raise NodeContractError(str(exc)) from exc

    declared = config.get("utterances")
    if isinstance(declared, str) and declared.strip():
        raise NodeContractError(
            f"utterances did not resolve to a list (got {declared[:80]!r}) — the referenced "
            "upstream output was not present"
        )
    utterances = declared if isinstance(declared, list) else _resolve(data, utterances_path)
    if isinstance(declared, list):
        utterances_path = "config.utterances"

    try:
        embeddable, skipped = build_regions(
            utterances,
            overlap,
            min_duration_sec=min_duration,
            soft_min_duration_sec=soft_duration,
            origin=utterances_path,
        )
    except RegionError as exc:
        # `regions.py` raises a plain ValueError subclass so it stays importable without the
        # middleware layer, which is what lets the two nodes carry byte-identical copies.
        # Re-raised here as the contract error the middleware classifies.
        raise NodeContractError(str(exc)) from exc

    if len(embeddable) > MAX_REGIONS:
        raise NodeContractError(
            f"{len(embeddable)} utterances exceeds the {MAX_REGIONS} per-request cap — use "
            "voice-embed-batches, which splits the utterances across requests, rather than "
            "discovering the limit at the model"
        )
    if not embeddable:
        # Every utterance was fully overlapped or too short. Submitting an empty batch
        # would be refused by the image; reporting it lets the collect step pass the
        # skips through so the transcript keeps the words unlabelled.
        log.info(
            "VOICE_EMBED_NOTHING_EMBEDDABLE",
            extra={
                "journal_event": "VOICE_EMBED_NOTHING_EMBEDDABLE",
                "skipped": len(skipped),
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                "event_source": None,
                "job_id": None,
                "audio_uri": audio_uri,
                "skipped": skipped,
                "metadata": {"capability": EMBED_MODE, "model": EMBED_MODEL_ID},
            }
        )

    response = ctx.models.invoke(
        {"providerId": "internal", "providerModelId": EMBED_MODEL_ID},
        {
            "audioUri": audio_uri,
            # Only id and spans go to the model. The times ride in metadata instead: the
            # image resolves audio from `spans`, and sending start/end as well would leave
            # two sources for the same thing with no stated winner.
            "regions": [{"id": r["id"], "spans": r["spans"]} for r in embeddable],
            # THE SOFT FLOOR, not the high one. The image applies this as its own
            # length check, so passing 0.75 here would make it reject every LOW-tier
            # region this node just decided to embed — the tier would exist in the
            # request and vanish from the result, with a "declined to embed" reason
            # that looks like the model's judgement rather than our arithmetic.
            # m2cv6 documents the same trap at its own extract_embedding call.
            "minDurationSec": soft_duration,
        },
        mode=EMBED_MODE,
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
            "the Models Service accepted the embedding request without returning a jobId "
            f"(response keys: {sorted(response)}). Nothing can wait on it."
        )

    log.info(
        "VOICE_EMBED_SUBMITTED",
        extra={
            "journal_event": "VOICE_EMBED_SUBMITTED",
            "job_id": job_id,
            "embeddable": len(embeddable),
            "skipped": len(skipped),
            "audio_uri": audio_uri,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            # FLAT — what wait-for-async-job reads.
            "event_source": MODELS_EVENT_SOURCE,
            "job_id": job_id,
            "audio_uri": audio_uri,
            # Carried so the collect step can account for every utterance it was given,
            # not only the ones that came back with a vector.
            "skipped": skipped,
            "metadata": {
                "capability": EMBED_MODE,
                "model": EMBED_MODEL_ID,
                "audio_uri": audio_uri,
                "embeddable_ids": [r["id"] for r in embeddable],
                # id -> [start, end], so the collect step can attach times to vectors
                # without being wired back to the sentence list. ~30 bytes per sentence;
                # 263 sentences is well inside a Step Functions payload.
                "utterance_times": {str(r["id"]): [r["start"], r["end"]] for r in embeddable},
                # id -> tier, so the collect step can put it back on each vector. The
                # model neither knows nor needs the tier; only clustering does.
                "utterance_quality": {str(r["id"]): r["quality"] for r in embeddable},
            },
        }
    )
