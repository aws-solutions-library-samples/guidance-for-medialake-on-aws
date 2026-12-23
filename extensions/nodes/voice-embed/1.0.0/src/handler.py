"""voice-embed node handler (1.0.0) — the collect half.

Reads the finished voiceprint job and returns one 256-d vector per embeddable utterance,
plus every utterance that could not be embedded and why. `cluster-speakers` consumes this.

WHY IT ACCOUNTS FOR EVERY UTTERANCE

The submit step splits its input into embeddable and skipped, and carries the skipped list
across the wait. This node merges the job's vectors back with those skips so the output
covers the whole input — because the transcript downstream keeps an unlabelled sentence's
words, and it can only do that if it knows the sentence existed. Returning only the
vectors would make "this sentence was too overlapped to identify" indistinguishable from
"this sentence was never submitted", and the second is a bug.

An id the job returns that was never submitted is a hard failure rather than a warning:
it means the vectors and the utterances are misaligned, and a misaligned voiceprint is
attributed to the wrong person — which reads as a plausible speaker label and cannot be
detected downstream.

WHY THE VOICEPRINTS TRAVEL AS AN ARTIFACT

A 256-float vector serializes to roughly 1.3 KB, and the number of them is a property of
the CONTENT — one per sentence — not of this node's configuration. Measured on a 65 s
two-speaker clip the inline form was 83 KB, which is 1284 bytes per second of audio and a
ceiling of about 200 SECONDS before a 256 KB Step Functions payload overflows. So the
vectors go to S3 and a reference travels instead; the counts and the unembeddable list,
both bounded and both read by templates, stay inline.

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
from node_middleware.artifact_io import read_artifact, write_artifact  # noqa: E402

__all__ = [
    "EXPECTED_DIMENSION",
    "ARTIFACT_STAGE",
    "handler",
    "merge_results",
    "resolve_job_id",
]

log = logging.getLogger(__name__)

#: The artifact stage the voiceprints are written under.
ARTIFACT_STAGE = "voiceprints"

#: WeSpeaker ResNet34-LM's output width, confirmed from the pinned graph's signature
#: (``last_hidden_state [B, 256]``) and from m2cv6's ``embedding_dim: 256``.
#:
#: Checked rather than assumed: the voice index is sized for 256, and storing a
#: differently-shaped vector corrupts that index in a way no later read detects.
EXPECTED_DIMENSION = 256

#: What the run's output says when no sentence could be embedded.
NO_VOICE_NOTE = (
    "No sentence was long or clear enough for a voiceprint, so there is no voice to cluster: "
    "no speaker turns and no captions were written."
)


def _record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def resolve_job_id(data: dict[str, Any]) -> str | None:
    """The job id from a resumed ``wait-for-async-job`` payload, or ``None``.

    ``None`` is a real outcome, not an error: the submit step returns a null handle when
    every utterance was too overlapped to embed, and this node then passes the skips
    through rather than failing a pipeline whose audio simply had no clean single-speaker
    stretches.
    """
    for source in (_record(data.get("job_handle")), data):
        job_id = source.get("job_id") or source.get("jobId")
        if isinstance(job_id, str) and job_id:
            return job_id
    return None


def merge_results(
    items: list[dict[str, Any]],
    skipped: list[dict[str, Any]],
    *,
    submitted_ids: list[Any] | None = None,
    times: dict[str, Any] | None = None,
    quality: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Merge the job's items with the submit step's skips into one accounting.

    Returns ``(embedded, unembeddable)``. An item the model declined — too short even
    after exclusion — moves from ``items`` into ``unembeddable`` carrying the model's own
    reason, so the two ways an utterance can end up without a vector are reported the same
    way downstream.

    Raises:
        NodeContractError: On a returned id that was not submitted, or a vector of the
            wrong width. Both mean the vectors and the utterances are misaligned, and the
            symptom is a confident wrong speaker label rather than an error.
    """
    known = set(map(str, submitted_ids)) if submitted_ids is not None else None

    embedded: list[dict[str, Any]] = []
    unembeddable: list[dict[str, Any]] = list(skipped)

    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise NodeContractError(f"job result items[{index}] is not an object")
        uid = item.get("id", index)
        if known is not None and str(uid) not in known:
            raise NodeContractError(
                f"the job returned an embedding for id {uid!r}, which was never "
                f"submitted (submitted: {sorted(known)}). The vectors and the utterances "
                "are misaligned, which would attribute a voice to the wrong person."
            )

        vector = item.get("embedding")
        if vector is None:
            unembeddable.append(
                {
                    "id": uid,
                    "reason": str(item.get("reason") or "the model declined to embed it"),
                    "retained_sec": item.get("retainedSec"),
                }
            )
            continue

        if not isinstance(vector, list) or len(vector) != EXPECTED_DIMENSION:
            raise NodeContractError(
                f"embedding for id {uid!r} has width "
                f"{len(vector) if isinstance(vector, list) else type(vector).__name__}, "
                f"expected {EXPECTED_DIMENSION}. The voice index is sized for "
                f"{EXPECTED_DIMENSION}, and storing another width corrupts it in a way no "
                "later read detects."
            )

        row: dict[str, Any] = {
            "id": uid,
            "embedding": [float(x) for x in vector],
            "retained_sec": item.get("retainedSec"),
        }
        # Times, from the submit step's metadata. `cluster-speakers` orders its speaker
        # labels by first utterance so SPEAKER_00 is stable across runs, and a voiceprint
        # carries no time of its own. Absent rather than guessed when unavailable: a
        # defaulted 0.0 would make every utterance tie for "first" and the label order
        # would then depend on dict iteration.
        span = (times or {}).get(str(uid))
        if isinstance(span, (list, tuple)) and len(span) == 2:
            row["start"] = float(span[0])
            row["end"] = float(span[1])
        # The TIER, from the submit step's metadata. Defaulted to "high" when absent so a
        # submit step that predates the tiers keeps working: the alternative — defaulting
        # to "low" — would exclude every vector from clustering and report one speaker.
        tier = (quality or {}).get(str(uid))
        row["quality"] = str(tier) if isinstance(tier, str) and tier else "high"
        embedded.append(row)

    return embedded, unembeddable


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}
    skipped = [s for s in (data.get("skipped") or []) if isinstance(s, dict)]
    metadata = _record(_record(data.get("job_handle")).get("metadata")) or _record(
        data.get("metadata")
    )

    # A BATCHED handover: `voice-embed-batches` split the utterances across as many requests
    # as the image's 256-region cap required, waited for all of them, and wrote the
    # concatenated raw items as an artifact. There is no single job id and there must not be —
    # a job per batch is the whole point.
    #
    # Everything below this is the SAME code as the one-job path, which is the reason the
    # handover stops here rather than in a second node: `merge_results` accounts for every
    # utterance that was submitted, and the artifact it produces is what `cluster-speakers`
    # reads. A batched asset and an unbatched one must not be able to disagree about either.
    batched = data.get("items_artifact")
    if isinstance(batched, dict):
        job_id = None
        try:
            items = list(read_artifact(ctx.s3.client, batched))
        except Exception as exc:
            raise NodeContractError(
                f"the batched voiceprint handover at {batched.get('uri')} could not be read: "
                f"{exc}. The embeddings exist — every batch job succeeded — so this is a "
                "transport or integrity failure, not an empty result."
            ) from exc
    else:
        job_id = resolve_job_id(data)
        if job_id is None:
            # The submit step embedded nothing. Not a failure — see resolve_job_id.
            log.info(
                "VOICE_EMBED_NOTHING_TO_COLLECT",
                extra={
                    "journal_event": "VOICE_EMBED_NOTHING_TO_COLLECT",
                    "unembeddable": len(skipped),
                    "correlation_id": ctx.correlation_id,
                },
            )
            return NodeOutput(
                data={
                    # Total surface, so a consumer reading a key that exists on the success
                    # path does not get a KeyError only on the empty path.
                    "embeddings_artifact": None,
                    "unembeddable": skipped,
                    "num_embedded": 0,
                    "num_unembeddable": len(skipped),
                    "dimension": EXPECTED_DIMENSION,
                    "audio_uri": data.get("audio_uri") or metadata.get("audio_uri"),
                    "no_speech": True,
                    "note": NO_VOICE_NOTE,
                }
            )

        job = ctx.models.get_job(job_id)
        status = job.get("status")
        if status != "succeeded":
            raise NodeContractError(
                f"voiceprint job {job_id} is {status!r}, not 'succeeded': "
                f"{job.get('error') or job.get('result')}"
            )

        result = _record(job.get("result"))
        items = result.get("items")
        if not isinstance(items, list):
            # A large result is spilled to S3 and answered as `resultRef`; the models client
            # inlines it on the way through. If the ref is still here, that download did not
            # succeed — the job DID produce embeddings and they are simply unread. Saying so
            # is the difference between looking at the model and looking at a presigned URL
            # that expired, and this exact case (777 KB of embeddings from a 20-minute asset)
            # is what the message used to send people the wrong way about.
            ref = job.get("resultRef")
            if isinstance(ref, dict):
                raise NodeContractError(
                    f"voiceprint job {job_id} succeeded and its result was spilled to S3 "
                    f"({ref.get('sizeBytes')} bytes, ref expires {ref.get('expiresAt')}), but "
                    "that object could not be read. The embeddings exist; this is a transport "
                    "failure, not an empty result."
                )
            raise NodeContractError(
                f"voiceprint job {job_id} succeeded without an items list "
                f"(result keys: {sorted(result)})"
            )

    submitted = metadata.get("embeddable_ids")
    times = metadata.get("utterance_times")
    quality = metadata.get("utterance_quality")
    embedded, unembeddable = merge_results(
        items,
        skipped,
        submitted_ids=submitted if isinstance(submitted, list) else None,
        times=times if isinstance(times, dict) else None,
        quality=quality if isinstance(quality, dict) else None,
    )

    # To S3, not inline. See the module docstring: one 256-float vector per sentence is
    # ~1.3 KB, the count follows the content, and the inline form overflowed a Step
    # Functions payload at about 200 seconds of audio.
    reference = (
        write_artifact(
            ctx.s3.client,
            bucket=ctx.data_bucket,
            tenant_id=ctx.tenant_id,
            run_id=ctx.node_run_id,
            stage=ARTIFACT_STAGE,
            items=embedded,
            producer={
                "node_id": ctx.node_id,
                "version": ctx.version,
                "job_id": job_id,
                "dimension": EXPECTED_DIMENSION,
            },
        )
        if embedded
        else None
    )

    log.info(
        "VOICE_EMBEDDED",
        extra={
            "journal_event": "VOICE_EMBEDDED",
            "job_id": job_id,
            "embedded": len(embedded),
            "unembeddable": len(unembeddable),
            "artifact": reference.uri if reference else "",
            "correlation_id": ctx.correlation_id,
        },
    )
    return NodeOutput(
        data={
            "embeddings_artifact": reference.to_payload() if reference else None,
            # Both lists, so the transcript can keep an unlabelled sentence's words
            # rather than losing them. This one stays inline: it carries a reason
            # string per skipped sentence and no vector, so it is bounded by the
            # sentence count rather than by 256 floats each.
            "unembeddable": unembeddable,
            "num_embedded": len(embedded),
            "num_unembeddable": len(unembeddable),
            "dimension": EXPECTED_DIMENSION,
            "audio_uri": data.get("audio_uri") or metadata.get("audio_uri"),
            # No sentence was long or clean enough for a voiceprint: there is no voice to
            # cluster. Normal input, so the pipeline routes on it and ends the run empty.
            "no_speech": not embedded,
            "note": None if embedded else NO_VOICE_NOTE,
        }
    )
