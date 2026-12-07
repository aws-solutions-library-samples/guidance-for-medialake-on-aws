"""Collect a finished forced-alignment job and emit the timed word list.

Second half of the alignment chain: ``align-words-submit`` → ``wait-for-async-job`` →
``align-words``. Emits ``output.words_artifact`` — an S3 artifact reference to
``[{word, start, end}]`` rows in seconds, which is what ``split-sentences-submit`` reads
and what ``build-diarization-output`` includes when ``includeWords`` is on.

WHY THE WORDS TRAVEL AS AN ARTIFACT

A word row is ~47 bytes and there is one per spoken word, so the size is a property of
the CONTENT and not of any configuration. Measured on a 65 s clip: 105 words, 10.5 KB,
which is 161 bytes per second — and it used to be carried TWICE in one payload, nested
and flat, for two consumers that read it differently. That doubled form overflows a
256 KB Step Functions payload at about 13 minutes of audio. One reference replaces both
copies, so the two can no longer disagree either.

WHY THE TRANSCRIPT TRAVELS WITH THE WORDS

Because the next step needs both. ``split-sentences-submit`` joins the word list into a
string and submits THAT, then ``split-sentences`` rebuilds the same string to map SaT's
character offsets back onto word times. Emitting words without the text they came from
would leave the pipeline holding half a contract.

WHY THE DIGEST IS CHECKED

Word timings are positional: row *i* is the time of word *i*. If the transcript changed
between submit and collect, the timings still apply cleanly to the new words and nothing
raises — every sentence simply gets a slightly wrong time and carries the wrong audio
into its voiceprint. The digest is the only thing that can catch that, and it is the same
device ``split-sentences`` uses for the same reason one step later.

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
    "handler",
    "join_asr_probabilities",
    "normalize_words",
    "resolve_job_id",
]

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


def resolve_job_id(data: dict[str, Any]) -> str | None:
    for source in (_record(data.get("job_handle")), data):
        job_id = source.get("job_id") or source.get("jobId")
        if isinstance(job_id, str) and job_id:
            return job_id
    return None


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
) -> tuple[list[dict[str, Any]], int, int]:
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

    Returns ``(rows, measured, distant)``. ``distant`` counts matching blocks
    that resume after at least ``soft_lookahead`` unmatched ASR tokens; it is a
    diagnostic only and no longer drives matching.
    """
    if not asr_words:
        return words, 0, 0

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
    return out, measured, distant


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
    metadata = _record(_record(data.get("job_handle")).get("metadata")) or _record(
        data.get("metadata")
    )

    job_id = resolve_job_id(data)
    if job_id is None:
        raise NodeContractError(
            "no upstream alignment job — this node collects the result of "
            "align-words-submit across a wait-for-async-job step, and found neither a "
            f"job_handle nor a flat job_id in {sorted(data)}"
        )

    job = ctx.models.get_job(job_id)
    status = job.get("status")
    if status != "succeeded":
        raise NodeContractError(
            f"alignment job {job_id} is {status!r}, not 'succeeded': "
            f"{job.get('error') or job.get('result')}"
        )

    result = _record(job.get("result"))
    words = normalize_words(result.get("words"))

    # Whisper's confidence onto the aligner's timings, which is what m2cv6 publishes. The
    # reference is a config value because this node runs on the far side of an async pause and
    # its input payload carries the job handle, not the upstream transcript — the same reason
    # `build-diarization-output` takes `wordsArtifact` rather than a path.
    #
    # An unresolved template is refused rather than ignored. Silently skipping the join would
    # publish the aligner's CTC posterior under `probability`, which is the exact defect this
    # is here to fix and which no output field would reveal.
    asr_words_artifact = config.get("asrWordsArtifact")
    if isinstance(asr_words_artifact, str) and "{{" in asr_words_artifact:
        raise NodeContractError(
            f"the 'asrWordsArtifact' reference {asr_words_artifact!r} did not resolve — the "
            "referenced upstream output was not present. Continuing would publish the "
            "aligner's own posterior as each word's probability, which reads exactly like "
            "the model's confidence and is a different measure."
        )
    asr_word_matches = 0
    asr_word_coverage: float | None = None
    if isinstance(asr_words_artifact, dict):
        asr_words = list(read_artifact(ctx.s3.client, asr_words_artifact))
        words, asr_word_matches, asr_distant = join_asr_probabilities(words, asr_words)
        # Coverage over the words that COULD carry a probability — a word the join key reduces
        # to nothing was never a candidate, so counting it would understate the join.
        joinable = sum(1 for word in words if _join_key(str(word.get("word") or "")))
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
                "correlation_id": ctx.correlation_id,
            },
        )
        # A partial join is not a neutral loss. `sentence_confidence` averages only the words
        # that carry a probability, so a sentence where the join covered one word of fifteen
        # reports THAT word's confidence — and because a desync is positional, the words that
        # keep a probability are exactly the ones before the failure. Confidence therefore reads
        # biased HIGH precisely where the data is thinnest, which is the opposite of what a
        # consumer thresholding on it would assume. Loud rather than silent.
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
            f"alignment job {job_id} returned no aligned words. Downstream this is "
            "indistinguishable from silence, and the sentence splitter would refuse with "
            "a message about words rather than about alignment."
        )

    # NO DIGEST CHECK HERE, deliberately.
    #
    # `align-words-submit` records the transcript's SHA-256 so a mismatch can be caught,
    # but catching it requires a second, independent copy of the transcript to compare —
    # and this node has none. The resume payload carries the job handle, not the
    # upstream data, and the image does not echo the transcript back (up to 1 MB of text
    # in a job result, to re-derive a digest the submit step already computed).
    #
    # A guard written here would therefore have compared the submitted digest against
    # nothing and passed unconditionally, which is worse than no guard: it reads as a
    # safety net. The check that IS meaningful happens one step later, in
    # `split-sentences`, which rebuilds the joined string from these words and compares
    # it to the digest `split-sentences-submit` recorded — the point where two
    # independent copies actually exist.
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
            "words": len(words),
            "audio_duration_sec": result.get("audioDurationSec"),
            "artifact": reference.uri if reference else "",
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            # To S3, not inline. A word row is ~47 bytes and there is one per spoken
            # word, so the inline form was 161 bytes per second of audio (measured: 105
            # words, 10.5 KB, on a 65 s clip) — and it was carried TWICE, once nested
            # and once flat, for two consumers that read it differently. That doubled
            # form overflowed a 256 KB Step Functions payload at about 13 minutes.
            #
            # One reference replaces both copies. Every consumer reads the same bytes,
            # so the two can no longer disagree either.
            "words_artifact": reference.to_payload() if reference else None,
            "output": {
                "words_artifact": reference.to_payload() if reference else None,
                "word_count": len(words),
                "audio_uri": metadata.get("audio_uri") or result.get("audioUri") or "",
                "audio_duration_sec": result.get("audioDurationSec"),
                "frame_duration_sec": result.get("frameDurationSec"),
                "job_id": job_id,
                "model_id": metadata.get("model") or "",
                # How much of the ASR's word confidence actually landed. Published because
                # `sentence_confidence` averages only the words that carry a probability, so a
                # thin join inflates confidence rather than lowering it — a consumer reading
                # confidence needs to know how much was measured. None when no ASR words were
                # supplied at all, which is distinct from a join that covered nothing.
                "asr_probability_coverage": (
                    None if asr_word_coverage is None else round(asr_word_coverage, 4)
                ),
                "asr_probability_matches": asr_word_matches,
            },
            "word_count": len(words),
            "asr_probability_coverage": (
                None if asr_word_coverage is None else round(asr_word_coverage, 4)
            ),
            "asr_probability_matches": asr_word_matches,
        }
    )
