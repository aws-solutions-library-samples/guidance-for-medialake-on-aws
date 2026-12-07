"""Voiceprint every utterance of an asset, across as many requests as it takes.

``split-sentences`` → this → ``voice-embed`` → ``cluster-speakers``.

It replaces ``voice-embed-submit`` → ``wait-for-async-job`` for assets the WeSpeaker image
cannot take in one request: the image caps a request at 256 regions, so an asset with more
utterances than that could not be voiceprinted at all. A 61-minute asset has 441.

Two phases, and the order is what makes it work: submit EVERY batch, then wait on all of them
under one budget. The jobs run concurrently, so the wall cost is the slowest batch rather than
the sum.

WHAT IT DELIBERATELY DOES NOT DO

Merge vectors with skips, decide what counts as embedded, or write the voiceprint artifact. All
of that is ``voice-embed``'s, and it stays there: ``merge_results`` accounts for every utterance
it was given and its artifact shape is what ``cluster-speakers`` reads. Duplicating it would let
a batched asset and an unbatched one disagree about the same audio. This node hands over the
concatenated ``items`` and the merged metadata, in the same shape a single job would have
produced, and ``voice-embed`` does the rest unchanged.

Handed over as an ARTIFACT REFERENCE rather than inline. One 256-float vector is ~1.3 KB and
441 of them is over a megabyte; ``voice-embed``'s own module docstring records that the inline
form overflowed a Step Functions payload at about 200 seconds of audio, and this node exists
precisely for assets far longer than that.

"""

from __future__ import annotations

import logging
import os
import sys
import time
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

from batching import (  # noqa: E402
    DEFAULT_MAX_WAIT_SECONDS,
    DEFAULT_POLL_INTERVAL_SECONDS,
    BatchError,
    JobFailed,
    await_jobs,
    is_transient_failure,
    merge_items,
    split_batches,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)
from node_middleware.artifact_io import write_artifact  # noqa: E402
from regions import (  # noqa: E402
    MIN_EMBEDDING_DURATION_SEC,
    SOFT_EMBEDDING_MIN_SEC,
    RegionError,
    build_regions,
    resolve_overlap,
)

__all__ = ["MAX_REGIONS_PER_REQUEST", "handler", "submit_batch"]

log = logging.getLogger(__name__)

EMBED_MODE = "audio-embed"
EMBED_MODEL_ID = "wespeaker-voxceleb-resnet34-lm-onnx"

#: The most regions one request may carry.
#:
#: 200, which is the MODELS SERVICE's cap, not the serving image's 256. The Zod schema for
#: ``input.regions`` in ``backend/src/models/api/models.ts`` ends ``.max(200)``, so a request of
#: 201-256 regions is rejected at the REST boundary — with "Invalid request body", which names
#: neither the field nor the limit — and never reaches the image at all.
#:
#: Found by sending 256: a 61-minute asset's first batch failed exactly that way. The effective
#: cap is the LOWER of the two, and the API's is lower. Pinned to the schema itself by
#: ``extensions/nodes/tests/test_embed_region_grading_agrees.py``, which parses that `.max(...)`
#: rather than trusting this comment.
MAX_REGIONS_PER_REQUEST = 200

#: How many times a batch whose job failed for an INFRASTRUCTURE reason is resubmitted.
DEFAULT_TRANSIENT_RETRIES = 1

#: The artifact stage the raw per-batch items are written under.
#:
#: ``voiceprints``, the SAME stage the collector writes, and deliberately not a new one. The
#: first attempt used ``voiceprint-batches`` and was rejected: ``STAGES`` in the middleware is a
#: closed set on purpose — the stage is part of the S3 key, so an unrecognised value writes an
#: artifact nothing looks for — and expanding a layer contract for what is only a transport
#: detail between two nodes is the wrong trade.
#:
#: Reusing it is unambiguous because ``artifact_prefix`` is scoped by ``node_run_id``: this
#: node's handover and the collector's result land under different prefixes in the same run, and
#: each manifest's ``producer`` names the node that wrote it. The collector reads the reference
#: it was handed, never by stage, so nothing resolves the wrong document.
ARTIFACT_STAGE = "voiceprints"


def _resolve(data: dict[str, Any], path: str) -> Any:
    cursor: Any = data
    for part in path.split("."):
        if not isinstance(cursor, dict) or part not in cursor:
            return None
        cursor = cursor[part]
    return cursor


def _float_config(config: dict[str, Any], key: str, default: float) -> float:
    value = config.get(key)
    if value in (None, ""):
        return default
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"{key} must be a number: {exc}") from exc


def _resolve_audio(config: dict[str, Any], data: dict[str, Any], audio_path: str) -> str:
    """The 16 kHz mono WAV the utterance times were measured against."""
    configured = str(config.get("audioUri") or "").strip()
    resolved = configured or str(_resolve(data, audio_path) or "").strip()
    if "{{" in resolved:
        raise NodeContractError(
            f"unresolved variable in audioUri {resolved!r} — the referenced upstream output "
            "was not present."
        )
    if not resolved.startswith("s3://"):
        raise NodeContractError(
            f"no s3:// audio URI to embed from — set audioUri, or point audioPath at the "
            f"16 kHz mono WAV the utterances were timed against (resolved {resolved!r})"
        )
    return resolved


def submit_batch(
    ctx: NodeContext,
    batch: list[dict[str, Any]],
    *,
    index: int,
    audio_uri: str,
    soft_duration: float,
    log_: Any,
) -> dict[str, Any]:
    """Queue ONE batch's embedding job. Does not wait.

    Submitting is separated from waiting on purpose: every batch is queued first so the jobs
    run concurrently and the caller then waits on all of them under one budget.
    """
    if ctx.models is None:
        raise RuntimeError(
            "ctx.models is not configured; cannot reach the Models Service "
            "(MODELS_SERVICE_URL missing?)."
        )

    response = ctx.models.invoke(
        {"providerId": "internal", "providerModelId": EMBED_MODEL_ID},
        {
            "audioUri": audio_uri,
            # Only id and spans go to the model. The times ride in metadata instead: the image
            # resolves audio from `spans`, and sending start/end as well would leave two
            # sources for the same thing with no stated winner.
            "regions": [{"id": r["id"], "spans": r["spans"]} for r in batch],
            # THE SOFT FLOOR, not the high one. The image applies this as its own length
            # check, so passing 0.75 would make it reject every LOW-tier region that was just
            # decided to embed — the tier would exist in the request and vanish from the
            # result, with a "declined to embed" reason that looks like the model's judgement
            # rather than our arithmetic.
            "minDurationSec": soft_duration,
        },
        mode=EMBED_MODE,
        async_=True,
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
            "batchIndex": index,
        },
    )
    job_id = response.get("jobId")
    if not job_id:
        raise NodeContractError(
            "the Models Service accepted the embedding request without returning a jobId "
            f"(response keys: {sorted(response)}). Nothing can wait on it."
        )

    log_.info(
        "VOICE_EMBED_BATCH_SUBMITTED",
        extra={
            "journal_event": "VOICE_EMBED_BATCH_SUBMITTED",
            "job_id": job_id,
            "batch_index": index,
            "regions": len(batch),
            "correlation_id": ctx.correlation_id,
        },
    )
    return {"index": index, "job_id": str(job_id), "regions": batch}


def _items_of(job: dict[str, Any]) -> list[dict[str, Any]]:
    """The model's ``items`` list from a succeeded job record."""
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    items = result.get("items")
    return items if isinstance(items, list) else []


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Grade the utterances, embed them in as many requests as the cap requires, hand over."""
    log_ = ctx.logger or log
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    utterances_path = str(config.get("utterancesPath") or "sentences")
    overlap_path = str(config.get("overlapPath") or "overlap_regions")
    audio_path = str(config.get("audioPath") or "audio_uri")

    audio_uri = _resolve_audio(config, data, audio_path)
    min_duration = _float_config(config, "min_embedding_duration_sec", MIN_EMBEDDING_DURATION_SEC)
    soft_duration = _float_config(config, "soft_embedding_min_sec", SOFT_EMBEDDING_MIN_SEC)
    if min_duration < 0 or soft_duration < 0:
        raise NodeContractError("the embedding floors must be >= 0")

    # The overlap timeline comes from `diarize-segment`, which is NOT this node's primary
    # upstream — the sentences are. `resolve_overlap` refuses a reference that did not resolve
    # rather than falling back to "no overlap"; see its docstring for why that fallback was the
    # worst failure available here.
    try:
        overlap: Any = resolve_overlap(config, data, overlap_path=overlap_path, resolve=_resolve)
    except RegionError as exc:
        raise NodeContractError(str(exc)) from exc

    try:
        embeddable, skipped = build_regions(
            _resolve(data, utterances_path),
            overlap,
            min_duration_sec=min_duration,
            soft_min_duration_sec=soft_duration,
            origin=utterances_path,
        )
    except RegionError as exc:
        raise NodeContractError(str(exc)) from exc

    if not embeddable:
        # Every utterance was fully overlapped or too short. Reported rather than submitted:
        # an empty request is refused by the image, and passing the skips through is what lets
        # the transcript keep the words unlabelled instead of losing them.
        log_.info(
            "VOICE_EMBED_BATCHES_NOTHING_EMBEDDABLE",
            extra={
                "journal_event": "VOICE_EMBED_BATCHES_NOTHING_EMBEDDABLE",
                "skipped": len(skipped),
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                "items_artifact": None,
                "batch_count": 0,
                "embedded_items": 0,
                "audio_uri": audio_uri,
                "skipped": skipped,
                "metadata": {"capability": EMBED_MODE, "model": EMBED_MODEL_ID},
            }
        )

    cap = int(_float_config(config, "maxRegionsPerRequest", float(MAX_REGIONS_PER_REQUEST)))
    try:
        batches = split_batches(embeddable, max_per_request=cap)
    except BatchError as exc:
        raise NodeContractError(str(exc)) from exc

    # ---- queue every batch
    submitted = [
        submit_batch(
            ctx,
            batch,
            index=index,
            audio_uri=audio_uri,
            soft_duration=soft_duration,
            log_=log_,
        )
        for index, batch in enumerate(batches)
    ]

    # ---- wait for all of them, retrying only INFRASTRUCTURE failures
    #
    # Resubmitted inside THIS invocation: the Models client keys idempotency on a
    # per-invocation call index, so a second invoke gets a new key and a new job. A Step
    # Functions retry would present the same key and be handed the same failed job back.
    attempts = int(_float_config(config, "transientRetries", DEFAULT_TRANSIENT_RETRIES)) + 1
    awaited: dict[str, dict[str, Any]] = {}
    for attempt in range(1, attempts + 1):
        try:
            awaited = await_jobs(
                [entry["job_id"] for entry in submitted],
                ctx.models.get_job,
                sleep=time.sleep,
                now=time.monotonic,
                max_wait_seconds=_float_config(config, "maxWaitSeconds", DEFAULT_MAX_WAIT_SECONDS),
                poll_interval_seconds=_float_config(
                    config, "pollIntervalSeconds", DEFAULT_POLL_INTERVAL_SECONDS
                ),
            )
            break
        except JobFailed as exc:
            failed = next((e for e in submitted if e["job_id"] == exc.job_id), None)
            if failed is None or attempt >= attempts or not is_transient_failure(exc.detail):
                raise NodeContractError(str(exc)) from exc
            log_.warning(
                "VOICE_EMBED_BATCH_RETRIED",
                extra={
                    "journal_event": "VOICE_EMBED_BATCH_RETRIED",
                    "job_id": exc.job_id,
                    "batch_index": failed["index"],
                    "attempt": attempt,
                    "of": attempts,
                    "detail": exc.detail,
                    "correlation_id": ctx.correlation_id,
                },
            )
            submitted[submitted.index(failed)] = submit_batch(
                ctx,
                failed["regions"],
                index=failed["index"],
                audio_uri=audio_uri,
                soft_duration=soft_duration,
                log_=log_,
            )
        except BatchError as exc:
            raise NodeContractError(str(exc)) from exc

    # ---- concatenate and hand over
    items, duplicates = merge_items(
        [_items_of(awaited[entry["job_id"]]["job"]) for entry in submitted]
    )
    if duplicates:
        raise NodeContractError(
            f"{len(duplicates)} utterance id(s) came back from more than one batch "
            f"(first: {duplicates[:5]}). Batches are disjoint slices of one list, so this "
            "means the batching or the model echoed a region — and merging it would give one "
            "utterance two different voiceprints."
        )

    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage=ARTIFACT_STAGE,
        items=items,
        producer={
            "node_id": ctx.node_id,
            "version": ctx.version,
            "batch_count": len(submitted),
            "job_ids": [entry["job_id"] for entry in submitted],
        },
    )

    log_.info(
        "VOICE_EMBED_BATCHES_COMPLETED",
        extra={
            "journal_event": "VOICE_EMBED_BATCHES_COMPLETED",
            "batch_count": len(submitted),
            "embeddable": len(embeddable),
            "returned_items": len(items),
            "skipped": len(skipped),
            "artifact": reference.uri,
            "waited_seconds": max(
                (awaited[e["job_id"]]["waited_seconds"] for e in submitted), default=0.0
            ),
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            # The handover. `voice-embed` reads this instead of fetching a job, then does the
            # accounting and writes the voiceprint artifact exactly as it does for one job.
            "items_artifact": reference.to_payload(),
            "batch_count": len(submitted),
            "embedded_items": len(items),
            "audio_uri": audio_uri,
            "skipped": skipped,
            "metadata": {
                "capability": EMBED_MODE,
                "model": EMBED_MODEL_ID,
                "audio_uri": audio_uri,
                "embeddable_ids": [r["id"] for r in embeddable],
                "utterance_times": {str(r["id"]): [r["start"], r["end"]] for r in embeddable},
                "utterance_quality": {str(r["id"]): r["quality"] for r in embeddable},
            },
            # The slowest batch, not the sum — published so a regression to serial waiting is
            # visible in the output rather than only as slowness.
            "waited_seconds": max(
                (awaited[e["job_id"]]["waited_seconds"] for e in submitted), default=0.0
            ),
        }
    )
