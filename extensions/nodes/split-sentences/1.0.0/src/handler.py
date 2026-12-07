"""split-sentences node handler (1.0.0) — the collect half.

Reads the finished SaT job and turns its character spans into timed sentences, which are
the unit everything downstream works in: one voiceprint per sentence, one speaker label per
sentence, one row per sentence in the transcript document.

That the unit is the sentence is not a guess. m2cv6's observed run trimmed 7 outliers from
``num_sentences: 263``, and ``floor(263 * 0.03) = 7`` matches its
``outlier_global_percentile: 97.0`` exactly.

THE DIGEST CHECK IS THE POINT OF THIS NODE

Character offsets are meaningless without the exact string they index. This node rebuilds
that string from the word list using the same join the submit step used, and refuses to
continue if the SHA-256 differs. Without the check, a word list that changed between the
two steps — a re-run against a re-transcribed asset, a normaliser inserted in the graph —
would produce sentences whose times are all slightly wrong, and nothing would raise. Every
sentence would then carry the wrong audio into its voiceprint.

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
from node_middleware.artifact_io import read_artifact  # noqa: E402
from sentences import join_words, sentences_with_times, text_digest  # noqa: E402

__all__ = ["handler", "resolve_job_id"]

log = logging.getLogger(__name__)


def _record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _resolve(data: dict[str, Any], path: str) -> Any:
    cursor: Any = data
    for part in path.split("."):
        if not isinstance(cursor, dict) or part not in cursor:
            return None
        cursor = cursor[part]
    return cursor


def resolve_job_id(data: dict[str, Any]) -> str | None:
    for source in (_record(data.get("job_handle")), data):
        job_id = source.get("job_id") or source.get("jobId")
        if isinstance(job_id, str) and job_id:
            return job_id
    return None


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}
    metadata = _record(_record(data.get("job_handle")).get("metadata")) or _record(
        data.get("metadata")
    )

    job_id = resolve_job_id(data)
    if job_id is None:
        raise NodeContractError(
            "no upstream sentence-split job — this node collects the result of "
            "split-sentences-submit across a wait-for-async-job step, and found neither a "
            f"job_handle nor a flat job_id in {sorted(data)}"
        )

    # Rebuild the exact string the model saw, from the same path the submit step used.
    #
    # `words` (a whole-value reference) takes precedence over `wordsPath` (a path into
    # this node's own payload), because across a Wait For Async Job step the payload is
    # the RESUME payload: it carries the job handle and the metadata the completion
    # router persisted, and nothing of the upstream data. So a path can only work when
    # producer and collector sit on the same side of the pause, and this node normally
    # does not — which surfaced as "words resolved to no words" on a pipeline whose
    # producer was demonstrably emitting them.
    #
    # Same idiom as `voice-embed-submit`'s `overlapRegions`, and it works for the same
    # reason: `variable_resolver.resolve_value` returns the typed value — a real list —
    # when a config value is a single reference rather than an embedded one.
    configured_words = config.get("words")
    words_artifact = config.get("wordsArtifact")
    words_path = str(config.get("wordsPath") or metadata.get("words_path") or "words")
    if isinstance(words_artifact, str) and "{{" in words_artifact:
        raise NodeContractError(
            f"the 'wordsArtifact' reference {words_artifact!r} did not resolve — the "
            "referenced upstream output was not present. SaT's offsets index the "
            "submitted word list, so continuing would time every sentence wrongly."
        )
    if isinstance(words_artifact, dict):
        # The same artifact `split-sentences-submit` joined and submitted, read back from
        # S3 rather than carried through the pause. The digest check below is what proves
        # they are the same bytes.
        rows: Any = list(read_artifact(ctx.s3.client, words_artifact))
        words_path = "config.wordsArtifact"
    elif isinstance(configured_words, list):
        rows = configured_words
        words_path = "config.words"
    else:
        if isinstance(configured_words, str) and "{{" in configured_words:
            # An unresolved reference would otherwise fall through to the path lookup and
            # be reported as missing words, pointing at the wrong thing entirely.
            raise NodeContractError(
                f"the 'words' reference {configured_words!r} did not resolve — the "
                "referenced upstream output was not present. SaT's offsets index the "
                "submitted word list, so continuing would time every sentence wrongly."
            )
        rows = _resolve(data, words_path)
    if not isinstance(rows, list) or not rows:
        raise NodeContractError(
            f"{words_path} resolved to no words — the character offsets SaT returned are "
            "meaningless without the word list they index. Across a wait-for-async-job "
            "step, set the 'words' config to a reference such as "
            "'{{nodes.<aligner>.output.words}}': the resume payload carries the job "
            "handle only."
        )
    try:
        text, words = join_words(rows)
    except ValueError as exc:
        raise NodeContractError(str(exc)) from exc

    expected = metadata.get("text_sha256")
    if isinstance(expected, str) and expected:
        actual = text_digest(text)
        if actual != expected:
            raise NodeContractError(
                "the word list no longer joins to the text that was submitted "
                f"(expected sha256 {expected}, rebuilt {actual}). SaT's offsets index the "
                "submitted string, so continuing would give every sentence a slightly "
                "wrong time and carry the wrong audio into its voiceprint."
            )

    job = ctx.models.get_job(job_id)
    status = job.get("status")
    if status != "succeeded":
        raise NodeContractError(
            f"sentence-split job {job_id} is {status!r}, not 'succeeded': "
            f"{job.get('error') or job.get('result')}"
        )

    result = _record(job.get("result"))
    spans = result.get("sentences")
    if not isinstance(spans, list):
        raise NodeContractError(
            f"sentence-split job {job_id} succeeded without a sentences list "
            f"(result keys: {sorted(result)})"
        )

    try:
        timed, untimed = sentences_with_times(spans, words)
    except ValueError as exc:
        raise NodeContractError(str(exc)) from exc

    log.info(
        "SENTENCES_SPLIT",
        extra={
            "journal_event": "SENTENCES_SPLIT",
            "job_id": job_id,
            "sentences": len(timed),
            "untimed": len(untimed),
            "words": len(words),
            "correlation_id": ctx.correlation_id,
        },
    )
    if untimed:
        # WARNING, not info: the middleware configures no logging and Lambda's root level is
        # WARNING, so an info journal event here would not surface at all — and this is the one
        # event that means transcript text is about to be LOST. `untimed_sentences` is published
        # below but no pipeline consumes it, so without this line the only trace of a dropped
        # sentence is a `num_sentences` that nothing compares against.
        log.warning(
            "SENTENCES_UNTIMED_AND_UNCONSUMED",
            extra={
                "journal_event": "SENTENCES_UNTIMED_AND_UNCONSUMED",
                "untimed": len(untimed),
                "timed": len(timed),
                # The text itself, capped — a count alone does not say what was lost.
                "sample": [str(row.get("text") or "")[:80] for row in untimed[:3]],
                "correlation_id": ctx.correlation_id,
            },
        )
    return NodeOutput(
        data={
            "sentences": timed,
            # Published rather than dropped — but NOTHING CONSUMES IT, so this is evidence that
            # text was lost, not a rescue of it. `build-diarization-output` reads `sentences`
            # only. Making the text survive would mean either giving it a guessed time (which
            # misplaces it) or extending the m2cv6-compatible document shape; both are decisions,
            # so the loss is made loud instead of quietly implied to be handled.
            "untimed_sentences": untimed,
            "num_sentences": len(timed),
            "num_untimed": len(untimed),
            "word_count": len(words),
            # Passed through so the embedding step does not have to be wired to two
            # different upstreams for the audio and the sentences.
            "audio_uri": data.get("audio_uri") or metadata.get("audio_uri"),
        }
    )
