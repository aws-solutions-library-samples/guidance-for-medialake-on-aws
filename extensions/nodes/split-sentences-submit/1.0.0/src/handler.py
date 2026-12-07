"""split-sentences-submit node handler (1.0.0).

Joins the ASR word list into one string, submits it to SaT for sentence segmentation, and
hands a job handle to `wait-for-async-job`. `split-sentences` maps the returned character
spans back onto word timings.

WHY THE TEXT IS BUILT FROM WORDS AND NOT TAKEN FROM THE TRANSCRIPT

Because the collect step has to map character offsets back to times, and words are the only
thing that carries both characters and timing. If this submitted Whisper's own joined
transcript instead, its offsets would refer to a string the collect step cannot reconstruct
from the word list — punctuation, casing and spacing all differ — and every sentence
boundary would land on the wrong word.

The join is defined once in :mod:`sentences` and used by both nodes for exactly that
reason. To make the requirement enforceable rather than documented, this records the SHA-256
of what it sent; the collect step rebuilds the string and refuses to continue if the digest
differs. A digest is 64 characters where a transcript is tens of kilobytes, so it crosses
the async boundary comfortably.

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
from sentences import join_words, text_digest  # noqa: E402

__all__ = ["MAX_TEXT_CHARS", "MODELS_EVENT_SOURCE", "SPLIT_MODE", "handler"]

log = logging.getLogger(__name__)

MODELS_EVENT_SOURCE = "media-lake.models"
SPLIT_MODE = "text-segment"
SPLIT_MODEL_ID = "sat-3l-sm-onnx"

#: The serving image's cap, restated so a caller is not told a different limit depending on
#: which side rejects first.
MAX_TEXT_CHARS = 1_000_000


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

    words_path = str(config.get("wordsPath") or "words")
    # An artifact reference wins over a path. `align-words` writes its word rows to S3
    # because the count follows the content, and this node sits across a wait from it
    # anyway — the resume payload carries the job handle, not the upstream data.
    words_artifact = config.get("wordsArtifact")
    if isinstance(words_artifact, str) and "{{" in words_artifact:
        raise NodeContractError(
            f"the 'wordsArtifact' reference {words_artifact!r} did not resolve — the "
            "referenced upstream output was not present. Falling back to the path would "
            "report 'no words' and blame the aligner for producing nothing."
        )
    if isinstance(words_artifact, dict):
        rows: Any = list(read_artifact(ctx.s3.client, words_artifact))
        words_path = "config.wordsArtifact"
    else:
        rows = _resolve(data, words_path)
    if not isinstance(rows, list) or not rows:
        raise NodeContractError(
            f"{words_path} resolved to no words — this node splits the ASR word list into "
            "sentences, so it runs downstream of transcription"
        )

    try:
        text, words = join_words(rows)
    except ValueError as exc:
        raise NodeContractError(str(exc)) from exc

    if not text.strip():
        raise NodeContractError(
            f"{words_path} carried {len(rows)} rows but every token was empty — there is "
            "no text to split"
        )
    if len(text) > MAX_TEXT_CHARS:
        raise NodeContractError(
            f"the joined transcript is {len(text)} characters, over the {MAX_TEXT_CHARS} "
            "cap — split per chunk rather than per asset"
        )

    model_input: dict[str, Any] = {"text": text}
    threshold = config.get("threshold")
    if threshold is not None:
        try:
            model_input["threshold"] = float(threshold)
        except (TypeError, ValueError) as exc:
            raise NodeContractError(f"threshold must be a number: {exc}") from exc

    response = ctx.models.invoke(
        {"providerId": "internal", "providerModelId": SPLIT_MODEL_ID},
        model_input,
        mode=SPLIT_MODE,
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
            "the Models Service accepted the split request without returning a jobId "
            f"(response keys: {sorted(response)}). Nothing can wait on it."
        )

    digest = text_digest(text)
    log.info(
        "SENTENCE_SPLIT_SUBMITTED",
        extra={
            "journal_event": "SENTENCE_SPLIT_SUBMITTED",
            "job_id": job_id,
            "words": len(words),
            "chars": len(text),
            "text_sha256": digest,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            # FLAT — what wait-for-async-job reads.
            "event_source": MODELS_EVENT_SOURCE,
            "job_id": job_id,
            "metadata": {
                "capability": SPLIT_MODE,
                "model": SPLIT_MODEL_ID,
                # The digest, not the text. See the module docstring: this is what lets
                # the collect step prove it rebuilt the same string the model saw.
                "text_sha256": digest,
                "text_chars": len(text),
                "word_count": len(words),
                "words_path": words_path,
            },
        }
    )
