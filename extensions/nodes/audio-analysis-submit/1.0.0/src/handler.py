"""Submit an audio analysis job: speaker turns, music, or lyrics.

Hands one analysis request to the Models Service asynchronously and returns a job handle
for a downstream ``wait-for-async-job`` step. It never waits: the analysis runs as a
provider task (AudioShake by default) that takes minutes on a full-length asset, which no
synchronous path survives.

**One node, five analyses.** They share everything that matters to a pipeline — one audio
file in, one asynchronous job, one JSON result document out — and differ in the Models
Service mode, the default model and, for the two lyric analyses, a language and a
transcript. The mode is chosen by the ``analysis`` setting rather than inferred from the
model, because the Models Service refuses a model reached through any mode but its own
catalog row's (a diarization model sent ``audio-detect-music`` fails at enqueue), so the
setting and the model must be chosen together, and an explicit setting makes a mismatch an
error the author sees instead of a guess.

**The audio travels as an S3 location, never a link.** The request names an ``s3://`` URI
and the Models Service presigns it when it submits the provider task. A queued job
therefore never carries a URL that can expire while it waits — which is why this node reads
the ``uri`` of a Presigned URL step rather than its ``url``. A lyric transcription names it
``audioS3Uri``, the field every queued transcription is read from; every other analysis
names it ``audioUri``.

**No self-skip.** Unlike Separate Stems, this node has no "nothing to do" path:
``wait-for-async-job`` refuses a handle without a job id, so a skipped submit would fail
the wait step rather than skip it.

"""

from __future__ import annotations

import logging
import os
import re
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = [
    "ANALYSES",
    "LYRIC_ANALYSES",
    "MODELS_EVENT_SOURCE",
    "build_input",
    "handler",
    "resolve_analysis",
    "resolve_audio_uri",
]

logger = logging.getLogger(__name__)

#: The event source the pipelines async-job router correlates Models Service completions
#: on. Must match ``EVENT_SOURCE`` in the Models Service's domain events —
#: ``wait-for-async-job`` registers the task token under this value and the router looks
#: it up by the same key.
MODELS_EVENT_SOURCE = "media-lake.models"

#: analysis -> (Models Service mode, default model reference).
#:
#: The defaults are AudioShake's catalog rows, referenced as ``providerId/providerModelId``
#: so the Models Service resolves them to the onboarded provider. AudioShake is the only
#: provider these modes have today; an alias works too.
ANALYSES: dict[str, tuple[str, str]] = {
    "diarize": ("audio-diarize", "audioshake/diarization"),
    "detect-music": ("audio-detect-music", "audioshake/music_detection"),
    "identify-music": ("audio-identify-music", "audioshake/music_identification"),
    "transcribe-lyrics": ("audio-transcribe", "audioshake/transcription"),
    "align-lyrics": ("audio-align", "audioshake/alignment"),
}

#: The analyses that take a language, and (alignment only) a transcript.
LYRIC_ANALYSES = frozenset({"transcribe-lyrics", "align-lyrics"})

#: A language as the Models Service takes it for a lyric model: ISO 639-1, optionally with
#: a region (``en``, ``en-US``). Checked here so a typo fails the step, before a job exists.
_LANGUAGE = re.compile(r"^[A-Za-z]{2}(?:[-_][A-Za-z0-9]{2,8})*$")


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _unresolved(value: Any) -> bool:
    """A ``{{...}}`` reference nothing substituted: the resolver leaves it as literal text."""
    return isinstance(value, str) and "{{" in value


def resolve_analysis(value: Any) -> str:
    """The ``analysis`` setting as one of :data:`ANALYSES`, case-insensitively.

    Raises:
        ValueError: The setting is absent, unresolved, or names no analysis.
    """
    options = ", ".join(ANALYSES)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"analysis is required: one of {options}")
    analysis = value.strip().lower()
    if analysis not in ANALYSES:
        raise ValueError(f"analysis {value!r} is not one of {options}")
    return analysis


def resolve_audio_uri(config: dict[str, Any], data: dict[str, Any]) -> str:
    """The ``s3://`` URI of the audio to analyse.

    Priority: explicit ``audioUri`` → the upstream output's ``uri`` (Presigned URL emits
    the S3 location it signed under this key, beside the link) → ``normalized.uri``
    (Audio Normalize) → a bare ``audio_uri`` / ``s3_uri``.

    An explicit value is held to ``s3://``: a configured HTTPS link would be refused by
    the Models Service anyway, and failing here names the setting that is wrong. An
    upstream value that is not ``s3://`` is passed over, because a step's ``uri`` is not
    necessarily an S3 location.

    Raises:
        ValueError: The configured URI is unresolved or not ``s3://``, or no upstream key
            holds an ``s3://`` URI.
    """
    configured = config.get("audioUri")
    if isinstance(configured, str) and configured.strip():
        text = configured.strip()
        if _unresolved(text):
            raise ValueError(
                f"audioUri is still an unresolved reference: {text!r}. The step it names "
                "has not run, or its output has no such key."
            )
        if not text.startswith("s3://"):
            raise ValueError(f"Configured audioUri must be an s3:// URI: {text}")
        return text

    normalized = _as_record(data.get("normalized"))
    for candidate in (
        data.get("uri"),
        normalized.get("uri"),
        data.get("audio_uri"),
        data.get("s3_uri"),
    ):
        if isinstance(candidate, str) and candidate.startswith("s3://"):
            return candidate

    raise ValueError(
        "Could not resolve the audio URI. Provide config.audioUri, or place this node "
        "after a step whose output carries an s3:// uri (Presigned URL, Audio Normalize)."
    )


def build_input(analysis: str, audio_uri: str, config: dict[str, Any]) -> dict[str, Any]:
    """The request ``input`` for one analysis.

    A lyric analysis adds the optional ``language`` (ISO 639-1, a region allowed) and, for
    an alignment, the optional ``transcript`` to place in time; absent, AudioShake detects
    the language and transcribes before it aligns. Either setting on an analysis that has
    no use for it is refused rather than dropped, because a dropped transcript would bill
    an alignment of AudioShake's own transcription while the author believed theirs was
    used.

    Raises:
        ValueError: A setting is unresolved, malformed, or not this analysis's.
    """
    language = config.get("language")
    language = language.strip() if isinstance(language, str) else ""
    transcript = config.get("transcript")
    transcript = transcript if isinstance(transcript, str) and transcript.strip() else ""

    for name, value in (("language", language), ("transcript", transcript)):
        if value and _unresolved(value):
            raise ValueError(
                f"{name} is still an unresolved reference: {value[:120]!r}. The step it "
                "names has not run, or its output has no such key."
            )
    if language and analysis not in LYRIC_ANALYSES:
        raise ValueError(f"language is a lyric option; analysis {analysis!r} takes none")
    if transcript and analysis != "align-lyrics":
        raise ValueError(f"transcript is an align-lyrics option; analysis {analysis!r} takes none")
    if language and language.lower() != "auto" and not _LANGUAGE.match(language):
        raise ValueError(f"language {language!r} is not an ISO 639-1 code such as 'en' or 'en-US'")

    if analysis == "transcribe-lyrics":
        request: dict[str, Any] = {"audioS3Uri": audio_uri}
    else:
        request = {"audioUri": audio_uri}
    if language and language.lower() != "auto":
        request["language"] = language
    if transcript:
        request["transcript"] = transcript
    return request


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Submit the analysis job and emit its handle.

    Returns:
        NodeOutput whose ``data`` carries a flat ``event_source``/``job_id`` (what
        ``wait-for-async-job`` reads) and a ``metadata`` block the collect step reads back
        after the wait resumes.
    """
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    analysis = resolve_analysis(config.get("analysis"))
    mode, default_model = ANALYSES[analysis]

    configured_asset = config.get("assetId")
    asset_id = (configured_asset.strip() if isinstance(configured_asset, str) else "") or data.get(
        "asset_id"
    )
    if not asset_id or _unresolved(asset_id):
        raise ValueError(
            "Missing or unresolved asset_id; provide config.assetId or place this node "
            "after a step that emits asset_id."
        )

    audio_uri = resolve_audio_uri(config, data)
    request_input = build_input(analysis, audio_uri, config)
    configured_model = config.get("model")
    model = (configured_model.strip() if isinstance(configured_model, str) else "") or default_model
    if _unresolved(model):
        raise ValueError(f"model is still an unresolved reference: {model!r}")

    response = ctx.models.invoke(
        model,
        request_input,
        mode=mode,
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
        raise RuntimeError(
            f"The Models Service accepted the {analysis} request without returning a "
            f"jobId (response keys: {sorted(response)}). Nothing can wait on it."
        )

    log.info(
        "AUDIO_ANALYSIS_SUBMITTED",
        extra={
            "journal_event": "AUDIO_ANALYSIS_SUBMITTED",
            "asset_id": asset_id,
            "analysis": analysis,
            "mode": mode,
            "job_id": job_id,
            "model": model,
            "audio_uri": audio_uri,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "audio_uri": audio_uri,
            "analysis": analysis,
            "model": model,
            # FLAT, at the top of `data`: the middleware hands `wait-for-async-job` the
            # upstream's whole `data` dict and does not project a sub-object, so a handle
            # nested under a key reads as event_source=None and fails the wait.
            "event_source": MODELS_EVENT_SOURCE,
            "job_id": job_id,
            # Carried through the wait into the collect step's `job_handle.metadata`, so
            # the collector knows the asset and what was asked without re-reading this
            # step's output.
            "metadata": {
                "asset_id": asset_id,
                "analysis": analysis,
                "capability": mode,
                "model": model,
                "language": request_input.get("language"),
                "transcript_supplied": "transcript" in request_input,
            },
            "status": response.get("status"),
        }
    )
