"""Collect every batch's finished alignment after the per-batch fan-out and emit one word list.

``map-items`` (processor: ``align-window-submit``) → this → ``split-sentences-submit``.

By the time this runs every Map iteration was resumed by its job's completion event, so there
is nothing to wait for: each chunk output carries the ``job_id`` the submit node wrote. This
node walks the map manifest in chunk order, fetches each job once, and concatenates the
batches' words. The batches were planned in time order from one transcript and every job
aligned the same unchanged audio, so the words come back in asset time and in transcript
order already.

Everything after that is ``align-words`` 1.1.0's own code: the row validation, the
document-wide ASR probability join, the words artifact, and the output keys, so
``split-sentences-submit`` reads this node exactly as it read ``align-words``.

"""

from __future__ import annotations

import logging
import os
import sys
from difflib import SequenceMatcher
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

log = logging.getLogger(__name__)

__all__ = [
    "ARTIFACT_STAGE",
    "collect_batches",
    "handler",
    "join_asr_probabilities",
    "normalize_words",
    "resolve_manifest_uri",
]

JOURNAL_COLLECTED = "WORD_ALIGNMENT_WINDOW_COLLECTED"
JOURNAL_EMPTY = "WORD_ALIGNMENT_WINDOWS_EMPTY"
JOURNAL_TOO_LITTLE_SPEECH = "WORD_ALIGNMENT_TOO_LITTLE_SPEECH"

#: Below this many joinable words, a coverage miss means too little speech to align (a few
#: words over music or effects), and the run ends empty. At or above it the coverage gate
#: still refuses: a real transcript whose join failed is a fault, not silence. 100 because
#: MIN_ASR_JOIN_COVERAGE tolerates a handful of tokenisation disagreements per document, and
#: ten of them already put any document under 100 words below 0.9 (about 40 s of speech at
#: 150 words a minute). See the node's README.
DEFAULT_TOO_LITTLE_SPEECH_WORDS = 100

#: The artifact stage the word timings are written under.
ARTIFACT_STAGE = "words"

#: Share of joinable words that must pick up an ASR probability before the join is reported as
#: sparse rather than merely logged.
#:
#: Not a refusal — a document with thin probabilities is still a correct transcript, and the
#: words and timings are unaffected. It is a warning because the SHAPE of the loss is
#: misleading: `sentence_confidence` averages only the words that carry a probability, so a
#: sparse join makes confidence read HIGH on exactly the sentences where least was measured.
#: 0.9 rather than something nearer 1.0 because a handful of tokenisation disagreements per
#: document is normal and not worth a line in the log.
MIN_ASR_JOIN_COVERAGE = 0.9


def _record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def normalize_words(rows: Any) -> list[dict[str, Any]]:
    """Validate the model's word rows into the shape the splitter requires.

    ``join_words`` downstream raises on a row whose times are not numeric, naming the
    index — which is the right behaviour there and a confusing place to discover it. So
    the same contract is enforced here, where the message can say which model produced
    the row.

    A row is dropped rather than fatal only when its token is empty after stripping: an
    empty token contributes a separator and shifts every subsequent character offset by
    one, and it has no characters for a sentence boundary to land on anyway.

    ``probability`` is carried through when the model reports one in [0, 1], and OMITTED
    otherwise rather than defaulted. `split-sentences` averages these into each sentence's
    ``confidence`` the way m2cv6 does, and a defaulted 0.0 would drag that mean down while
    reading exactly like a word the model was certain was wrong.
    """
    if not isinstance(rows, list):
        raise NodeContractError(
            f"the alignment job returned words of type {type(rows).__name__}, not a list"
        )
    out: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise NodeContractError(f"words[{index}] is not an object")
        token = str(row.get("word") or "").strip()
        if not token:
            continue
        try:
            start = float(row["start"])
            end = float(row["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise NodeContractError(
                f"words[{index}] ({token!r}) has no usable start/end: {exc}. A word with "
                "no time cannot anchor a sentence boundary."
            ) from exc
        word: dict[str, Any] = {"word": token, "start": start, "end": end}
        probability = row.get("probability")
        if isinstance(probability, (int, float)) and not isinstance(probability, bool):
            value = float(probability)
            if 0.0 <= value <= 1.0:
                word["probability"] = value
        out.append(word)
    return out


def _join_key(token: str) -> str:
    """A word reduced to what both producers agree on: letters, digits, apostrophes.

    The aligner and the ASR tokenise the same transcript slightly differently — punctuation
    attaches on one side and not the other, and case follows the sentence — so a raw string
    comparison would fail on ordinary words and the join would degrade exactly where it is
    least visible.
    """
    return "".join(ch for ch in token.lower() if ch.isalnum() or ch == "'")


def join_asr_probabilities(
    words: list[dict[str, Any]],
    asr_words: list[dict[str, Any]],
    *,
    soft_lookahead: int = 8,
) -> tuple[list[dict[str, Any]], int, int, int]:
    """Put Whisper confidence on aligner timings with a global monotonic join.

    The two token streams represent the same transcript but do not share token
    boundaries: for example Whisper can emit ``["U", "S"]`` where the aligner
    emits ``["US"]``. A greedy forward scan treats that local mismatch as
    permission to take the next unrelated ``"us"`` hundreds of words later,
    permanently moving its cursor past the correct transcript position.

    ``SequenceMatcher`` finds document-wide ordered matching blocks instead.
    Split/merged tokens remain unmeasured, while the next shared token resumes
    immediately. Existing aligner probabilities are always removed: an
    unmatched word has no ASR measurement and must not silently substitute a
    different model's CTC posterior.

    Returns ``(rows, measured, distant, unmeasured)``. ``distant`` counts matching
    blocks that resume after at least ``soft_lookahead`` unmatched ASR tokens; it is a
    diagnostic only and no longer drives matching. ``unmeasured`` counts aligned words
    matched to an ASR word marked ``unmeasured`` (the decoder produced no score for it):
    there was nothing to join, so they get no probability and the caller leaves them
    out of the coverage check.
    """
    if not asr_words:
        return words, 0, 0, 0

    asr_joinable = [
        (index, join_key)
        for index, candidate in enumerate(asr_words)
        if (join_key := _join_key(str(candidate.get("word") or "")))
    ]
    aligned_joinable = [
        (index, join_key)
        for index, word in enumerate(words)
        if (join_key := _join_key(str(word.get("word") or "")))
    ]
    matcher = SequenceMatcher(
        None,
        [join_key for _index, join_key in asr_joinable],
        [join_key for _index, join_key in aligned_joinable],
        autojunk=False,
    )

    probabilities: dict[int, float] = {}
    unmeasured: set[int] = set()
    measured = 0
    distant = 0
    previous_asr_end = 0
    for block in matcher.get_matching_blocks():
        if block.size == 0:
            continue
        if block.a - previous_asr_end >= soft_lookahead:
            distant += 1
        for offset in range(block.size):
            asr_index = asr_joinable[block.a + offset][0]
            aligned_index = aligned_joinable[block.b + offset][0]
            if asr_words[asr_index].get("unmeasured") is True:
                unmeasured.add(aligned_index)
                continue
            probability = asr_words[asr_index].get("probability")
            if isinstance(probability, (int, float)) and not isinstance(probability, bool):
                value = float(probability)
                if 0.0 <= value <= 1.0:
                    probabilities[aligned_index] = value
                    measured += 1
        previous_asr_end = block.a + block.size

    out: list[dict[str, Any]] = []
    for index, word in enumerate(words):
        row = {key: value for key, value in word.items() if key != "probability"}
        if index in probabilities:
            row["probability"] = probabilities[index]
        out.append(row)
    return out, measured, distant, len(unmeasured)


def resolve_manifest_uri(data: dict[str, Any]) -> str | None:
    """The map manifest to walk, or ``None`` for a Map that had no items."""
    if data.get("empty") is True:
        return None
    manifest_uri = str(data.get("manifest_uri") or "").strip()
    if not manifest_uri:
        raise NodeContractError(
            "no 'manifest_uri' to collect from. This node reads map-items' output (reduce "
            f"strategy 'manifest'); keys present: {sorted(data)}. Wire it downstream of the "
            "Map whose processor is align-window-submit."
        )
    if not manifest_uri.startswith("s3://"):
        raise NodeContractError(f"manifest_uri must be an s3:// URI, got {manifest_uri!r}")
    return manifest_uri


def collect_batches(ctx: NodeContext, manifest_uri: str) -> list[dict[str, Any]]:
    """Read every chunk's handle off the manifest, in chunk order, and fetch its job.

    Returns ``[{index, job_id, metadata, result, words}]``. Any chunk without a readable
    handle or a succeeded job fails the node: a missing batch would leave a hole in the word
    list that the sentence splitter cannot see.
    """
    manifest = ctx.s3.get_json(manifest_uri)
    chunks = manifest.get("chunks") if isinstance(manifest, dict) else None
    if not isinstance(chunks, list) or not chunks:
        raise NodeContractError(
            f"map manifest {manifest_uri} lists no chunks. A transcript always plans at "
            "least one batch, so this is a broken wire rather than an asset with no words."
        )
    if ctx.models is None:
        raise RuntimeError(
            "ctx.models is not configured; cannot reach the Models Service "
            "(MODELS_SERVICE_URL missing?)."
        )

    batches: list[dict[str, Any]] = []
    for chunk in sorted(chunks, key=lambda entry: int(entry.get("index") or 0)):
        chunk_index = int(chunk.get("index") or 0)
        output_uri = str(chunk.get("output_uri") or "")
        if not output_uri:
            raise NodeContractError(
                f"map manifest {manifest_uri} chunk {chunk_index} names no output document; "
                "that batch's words would be silently dropped."
            )
        try:
            document = ctx.s3.get_json(output_uri)
        except Exception as exc:
            raise NodeContractError(
                f"chunk {chunk_index} output {output_uri} is unreadable ({exc}). The "
                "iteration failed before its submit wrote a handle, so there is no job to "
                "collect for that batch."
            ) from exc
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
                f"{sorted(payload)}). The Map's processor must be align-window-submit."
            )

        job = ctx.models.get_job(job_id)
        status = job.get("status")
        if status != "succeeded":
            raise NodeContractError(
                f"alignment job {job_id} (batch {payload.get('index')}) is {status!r}, not "
                f"'succeeded': {job.get('error') or job.get('result')}"
            )
        result = _record(job.get("result"))
        words = normalize_words(result.get("words"))
        batches.append(
            {
                "index": int(payload.get("index") or chunk_index),
                "job_id": job_id,
                "metadata": _record(payload.get("metadata")),
                "result": result,
                "words": words,
            }
        )
        log.info(
            JOURNAL_COLLECTED,
            extra={
                "journal_event": JOURNAL_COLLECTED,
                "job_id": job_id,
                "window_index": payload.get("index"),
                "words": len(words),
                "correlation_id": ctx.correlation_id,
            },
        )
    return batches


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}
    try:
        minimum_asr_coverage = float(
            config.get("minimumAsrProbabilityCoverage", MIN_ASR_JOIN_COVERAGE)
        )
    except (TypeError, ValueError) as exc:
        raise NodeContractError("minimumAsrProbabilityCoverage must be a number in [0, 1]") from exc
    if not 0.0 <= minimum_asr_coverage <= 1.0:
        raise NodeContractError("minimumAsrProbabilityCoverage must be in [0, 1]")
    fail_on_sparse_asr = bool(config.get("failOnSparseAsrProbabilityCoverage", True))
    try:
        too_little_speech_words = int(
            config.get("tooLittleSpeechWords", DEFAULT_TOO_LITTLE_SPEECH_WORDS)
        )
    except (TypeError, ValueError) as exc:
        raise NodeContractError("tooLittleSpeechWords must be a whole number") from exc
    if too_little_speech_words < 0:
        raise NodeContractError("tooLittleSpeechWords must be zero or more")

    manifest_uri = resolve_manifest_uri(data)
    if manifest_uri is None:
        log.info(
            JOURNAL_EMPTY,
            extra={
                "journal_event": JOURNAL_EMPTY,
                "detail": "The alignment fan-out had no items.",
                "correlation_id": ctx.correlation_id,
            },
        )
        batches: list[dict[str, Any]] = []
    else:
        batches = collect_batches(ctx, manifest_uri)

    words: list[dict[str, Any]] = [word for batch in batches for word in batch["words"]]
    job_ids = [batch["job_id"] for batch in batches]
    job_id = job_ids[0] if job_ids else ""
    first = batches[0] if batches else {"metadata": {}, "result": {}}
    metadata = first["metadata"]
    result = first["result"]

    # Whisper's confidence onto the aligner's timings, joined over the WHOLE document rather
    # than per batch, so the join sees the same token streams align-words saw.
    asr_words_artifact = config.get("asrWordsArtifact")
    if isinstance(asr_words_artifact, str) and "{{" in asr_words_artifact:
        raise NodeContractError(
            f"the 'asrWordsArtifact' reference {asr_words_artifact!r} did not resolve — the "
            "referenced upstream output was not present. Continuing would publish the "
            "aligner's own posterior as each word's probability, which reads exactly like "
            "the model's confidence and is a different measure."
        )
    asr_word_matches = 0
    asr_unmeasured = 0
    asr_word_coverage: float | None = None
    if isinstance(asr_words_artifact, dict):
        asr_words = list(read_artifact(ctx.s3.client, asr_words_artifact))
        words, asr_word_matches, asr_distant, asr_unmeasured = join_asr_probabilities(
            words, asr_words
        )
        # Coverage measures the JOIN: words the decoder never scored had nothing to join.
        joinable = (
            sum(1 for word in words if _join_key(str(word.get("word") or ""))) - asr_unmeasured
        )
        asr_word_coverage = (asr_word_matches / joinable) if joinable else None
        log.info(
            "ASR_WORD_PROBABILITIES_JOINED",
            extra={
                "journal_event": "ASR_WORD_PROBABILITIES_JOINED",
                "aligned_words": len(words),
                "asr_words": len(asr_words),
                "matched": asr_word_matches,
                "joinable": joinable,
                "coverage": None if asr_word_coverage is None else round(asr_word_coverage, 4),
                "matched_beyond_soft_lookahead": asr_distant,
                "unmeasured": asr_unmeasured,
                "correlation_id": ctx.correlation_id,
            },
        )
        if asr_word_coverage is not None and asr_word_coverage < minimum_asr_coverage:
            log.warning(
                "ASR_WORD_PROBABILITIES_SPARSE",
                extra={
                    "journal_event": "ASR_WORD_PROBABILITIES_SPARSE",
                    "coverage": round(asr_word_coverage, 4),
                    "floor": minimum_asr_coverage,
                    "matched": asr_word_matches,
                    "joinable": joinable,
                    "correlation_id": ctx.correlation_id,
                },
            )
            if joinable < too_little_speech_words:
                # A few words over music or effects (a lyric, a shout, a hallucinated
                # line) are too little speech to align: the join fails because there is
                # next to nothing to join. That is normal input, so the run ends empty
                # and says why instead of failing. A real transcript keeps the gate.
                return _too_little_speech(ctx, joinable, asr_word_coverage, len(batches))
            if fail_on_sparse_asr:
                raise NodeContractError(
                    "ASR word-probability coverage "
                    f"{asr_word_coverage:.1%} is below the required "
                    f"{minimum_asr_coverage:.1%}; refusing to publish misleading "
                    "sentence confidence"
                )

    fail_on_empty = bool(config.get("failOnEmpty", True))
    if not words and fail_on_empty:
        raise NodeContractError(
            f"the alignment returned no aligned words across {len(batches)} batch(es). "
            "Downstream this is indistinguishable from silence, and the sentence splitter "
            "would refuse with a message about words rather than about alignment."
        )

    reference = (
        write_artifact(
            ctx.s3.client,
            bucket=ctx.data_bucket,
            tenant_id=ctx.tenant_id,
            run_id=ctx.node_run_id,
            stage=ARTIFACT_STAGE,
            items=words,
            producer={
                "node_id": ctx.node_id,
                "version": ctx.version,
                "job_id": job_id,
                "job_ids": job_ids,
                "audio_duration_sec": result.get("audioDurationSec"),
            },
        )
        if words
        else None
    )

    log.info(
        "WORDS_ALIGNED",
        extra={
            "journal_event": "WORDS_ALIGNED",
            "job_id": job_id,
            "job_count": len(job_ids),
            "words": len(words),
            "audio_duration_sec": result.get("audioDurationSec"),
            "artifact": reference.uri if reference else "",
            "correlation_id": ctx.correlation_id,
        },
    )

    coverage = None if asr_word_coverage is None else round(asr_word_coverage, 4)
    return NodeOutput(
        data={
            "words_artifact": reference.to_payload() if reference else None,
            "output": {
                "words_artifact": reference.to_payload() if reference else None,
                "word_count": len(words),
                "audio_uri": metadata.get("audio_uri") or result.get("audioUri") or "",
                "audio_duration_sec": result.get("audioDurationSec"),
                "frame_duration_sec": result.get("frameDurationSec"),
                "job_id": job_id,
                "model_id": metadata.get("model") or "",
                "asr_probability_coverage": coverage,
                "asr_probability_matches": asr_word_matches,
                "asr_probability_unavailable": asr_unmeasured,
            },
            "word_count": len(words),
            "asr_probability_coverage": coverage,
            "asr_probability_matches": asr_word_matches,
            "asr_probability_unavailable": asr_unmeasured,
            "job_ids": job_ids,
            "window_count": len(batches),
            "no_speech": False,
            "note": None,
        }
    )


def _too_little_speech(
    ctx: NodeContext, joinable: int, coverage: float, window_count: int
) -> NodeOutput:
    """The empty result for a file with too little speech to align: no words artifact,
    ``no_speech`` set for the pipeline to route on, and a note that says why."""
    note = (
        f"Too little speech to align: {joinable} words, of which {coverage:.0%} matched the "
        "transcription. No speaker turns and no captions were written."
    )
    log.info(
        JOURNAL_TOO_LITTLE_SPEECH,
        extra={
            "journal_event": JOURNAL_TOO_LITTLE_SPEECH,
            "joinable": joinable,
            "coverage": round(coverage, 4),
            "correlation_id": ctx.correlation_id,
        },
    )
    rounded = round(coverage, 4)
    return NodeOutput(
        data={
            "words_artifact": None,
            "output": {
                "words_artifact": None,
                "word_count": 0,
                "audio_uri": "",
                "audio_duration_sec": None,
                "frame_duration_sec": None,
                "job_id": "",
                "model_id": "",
                "asr_probability_coverage": rounded,
                "asr_probability_matches": 0,
                "asr_probability_unavailable": 0,
            },
            "word_count": 0,
            "asr_probability_coverage": rounded,
            "asr_probability_matches": 0,
            "asr_probability_unavailable": 0,
            "job_ids": [],
            "window_count": window_count,
            "no_speech": True,
            "note": note,
        }
    )
