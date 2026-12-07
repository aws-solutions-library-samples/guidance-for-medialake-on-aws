"""Submit an async SPEECH transcription and return a job handle.

The first half of the diarization transcribe pair: ``transcribe-speech-submit`` →
``wait-for-async-job`` → ``transcribe-speech``. It resolves the ASR audio and the speech
regions, widens the regions into decode windows, queues the transcription, and returns a
``job_id`` for something else to park on.

WHY THIS EXISTS RATHER THAN REUSING THE LYRICS PAIR

It is m2cv6's ``Run whisper, align, sentence splitting models``, and it is the only stage of
that workflow the port had no node of its own for — every other one got a purpose-built pair
(``diarize-segment``, ``align-words``, ``split-sentences``, ``voice-embed``,
``cluster-speakers``, ``build-diarization-output``, ``separate-speaker-channels``). The
transcribe step borrowed ``lyrics-transcribe-submit`` / ``lyrics-collect`` instead, and that
one shortcut is the direct cause of five things:

* **A guessed contract.** The lyrics node takes ``{startMs, endMs}`` and the segmenter emits
  ``{start, end}`` in seconds, so it inferred the caller from the region SHAPE at runtime and
  gated the window widening on that guess. One silent flip either way and it would transcribe
  a song's worth of speech, or hand the decoder a 0.5 s fragment.
* **Speech tuning inside a music node.** ``mergeGapSeconds``, ``minWindowSeconds`` and
  ``padSeconds`` — all diarization concerns, with measurements from a speech clip — sat in a
  node two live music pipelines also run.
* **`language_confidence` reported as 0.0** against m2cv6's 0.9999, because the lyrics
  collect surface carries a language NAME and no probability. See ``transcribe-speech``.
* **`merge_gap_threshold_sec` missing.** m2cv6's ASR config has it; a lyrics node had no
  reason to.
* **Telemetry labelled `LYRICS_*`** for a speech diarization run.

The lyrics pair is left exactly as it was, for the music pipelines it was written for.

WHAT IT DELIBERATELY DOES NOT DO

Clamp, rebase or summarise. All of that needs the RESULT, so it belongs to
``transcribe-speech``. Splitting it any other way would put the region arithmetic in two
nodes, and a double-applied offset is invisible in the output.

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
from windows import (  # noqa: E402
    DEFAULT_MERGE_GAP_SECONDS,
    DEFAULT_MIN_WINDOW_SECONDS,
    DEFAULT_PAD_SECONDS,
    RegionError,
    coerce_regions,
    plan_windows,
)

__all__ = ["handler", "resolve_audio", "resolve_windows"]

logger = logging.getLogger(__name__)

JOURNAL_SUBMITTED = "SPEECH_TRANSCRIBE_SUBMITTED"
JOURNAL_SKIPPED = "SPEECH_TRANSCRIBE_SKIPPED"

#: Models Service alias. An alias rather than a provider model id, so re-pinning the model is
#: a catalog change instead of an edit to every pipeline.
DEFAULT_MODEL = "speech-transcribe-default"

#: The event source ``wait-for-async-job`` matches on.
MODELS_EVENT_SOURCE = "media-lake.models"

#: m2cv6's ``asr_cfg.beam_size``, and its own 1..5 validation bound. Restated here so a
#: pipeline author is refused at the node rather than after a cold start and a model
#: download. Gated against the image's copy by
#: ``extensions/nodes/tests/test_beam_size_bounds_agree.py``.
M2CV6_BEAM_SIZE = 2
MAX_BEAM_SIZE = 5


def resolve_audio(config: dict[str, Any], data: dict[str, Any]) -> tuple[str, str | None]:
    """The 16 kHz mono WAV to transcribe, config first, plus any presigned URL.

    Refuses anything that is not ``s3://``. It does NOT accept the 44.1 kHz analysis master
    in place of the ASR derivative: resampling at a non-integer ratio inside the model costs
    word error rate and reports nothing, and the whole reason ``audio-normalize`` emits a
    16 kHz mono derivative is so that resample happens once, deliberately, upstream.
    """
    configured = str(config.get("audioS3Uri") or "").strip()
    if configured:
        if "{{" in configured:
            raise NodeContractError(
                f"unresolved variable in audioS3Uri {configured!r} — the referenced "
                "upstream output was not present."
            )
        if not configured.startswith("s3://"):
            raise NodeContractError(f"audioS3Uri must be an s3:// URI, got {configured!r}")
        return configured, (str(config.get("audioUrl") or "").strip() or None)

    derivative = data.get("asr_derivative")
    if isinstance(derivative, dict):
        uri = str(derivative.get("uri") or "").strip()
        if uri.startswith("s3://"):
            return uri, None

    raise NodeContractError(
        "no s3:// ASR audio to transcribe. Set audioS3Uri, or point it at "
        "audio-normalize's asr_derivative (which needs emit_asr_derivative enabled). "
        f"Upstream keys present: {sorted(data)}"
    )


def resolve_windows(config: dict[str, Any], data: dict[str, Any]) -> list[dict[str, int]]:
    """Speech regions → decode windows, in milliseconds.

    An unresolved template reference is refused rather than treated as "no regions": falling
    through would transcribe the WHOLE FILE and report success, which is the failure this
    port already made once and spent a run diagnosing.
    """
    configured = config.get("regions")
    if isinstance(configured, str):
        if "{{" in configured:
            raise NodeContractError(
                f"unresolved variable in regions {configured!r} — the referenced upstream "
                "output was not present. Falling back to the whole file would transcribe "
                "the entire asset and report success."
            )
        configured = None

    raw = configured if configured is not None else data.get("speech_regions")
    if raw is None:
        raw = data.get("regions")

    try:
        regions = coerce_regions(raw)
    except RegionError as exc:
        raise NodeContractError(str(exc)) from exc

    if not regions:
        return []

    return plan_windows(
        regions,
        merge_gap_ms=int(float(config.get("mergeGapSeconds", DEFAULT_MERGE_GAP_SECONDS)) * 1000),
        min_window_ms=int(float(config.get("minWindowSeconds", DEFAULT_MIN_WINDOW_SECONDS)) * 1000),
        pad_ms=int(float(config.get("padSeconds", DEFAULT_PAD_SECONDS)) * 1000),
    )


def _skipped_output(*, asset_id: str, reason: str) -> NodeOutput:
    """The nothing-to-do answer, carrying every key the success path carries.

    ``job_id: None`` and ``event_source: None`` are what let ``wait-for-async-job`` pass
    straight through instead of parking forever on a job that was never submitted.
    """
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "audio_s3_uri": None,
            "event_source": None,
            "job_id": None,
            "language": None,
            "translate": False,
            "duration_seconds": None,
            "regions": [],
            "region_count": 0,
            "model": None,
            "skipped": True,
            "skipped_reason": reason,
            "status": "skipped",
        },
        status="skipped",
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Queue the transcription and return a handle for ``wait-for-async-job``."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    model = str(config.get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    asset_id = str(config.get("assetId") or "").strip() or data.get("asset_id") or ""
    if isinstance(asset_id, str) and "{{" in asset_id:
        raise NodeContractError(
            f"unresolved variable in assetId {asset_id!r} — the referenced upstream output "
            "was not present."
        )

    windows = resolve_windows(config, data)
    if not windows:
        # The segmenter found no speech. Not an error — a silent asset legitimately reaches
        # here with nothing to transcribe — but it must NOT fall through to a whole-file
        # pass, which is what an empty region list means to the invoke schema.
        log.info(
            JOURNAL_SKIPPED,
            extra={
                "journal_event": JOURNAL_SKIPPED,
                "asset_id": asset_id,
                "detail": "The segmenter found no speech regions; nothing to transcribe.",
                "correlation_id": ctx.correlation_id,
            },
        )
        return _skipped_output(asset_id=asset_id, reason="no_speech_detected")

    audio_s3_uri, audio_url = resolve_audio(config, data)
    language = str(config.get("language") or "").strip() or None
    translate = bool(config.get("translate", False))

    # m2cv6's `asr_cfg.beam_size` is 2. Absent here means the model's own default, which
    # for the internal ONNX ASR is 1 (greedy) — see that image's docstring for why: m2cv6
    # fans out over 6-minute chunks where it decodes whole assets, so a width of 2 doubles
    # the decoder passes and can exceed the Lambda wall on a 10-minute programme.
    # m2cv6's `asr_cfg.initial_prompt`, default "". Domain vocabulary the decoder would
    # otherwise mis-spell consistently; not transcribed, absent from the output.
    initial_prompt = str(config.get("initialPrompt") or "").strip() or None
    if initial_prompt and "{{" in initial_prompt:
        raise NodeContractError(
            f"unresolved variable in initialPrompt {initial_prompt!r} — a literal "
            "'{{...}}' would be handed to the decoder as prior text and would prime it "
            "with template syntax."
        )

    beam_size: int | None = None
    configured_beam = config.get("beamSize")
    if configured_beam not in (None, ""):
        try:
            beam_size = int(configured_beam)
        except (TypeError, ValueError) as exc:
            raise NodeContractError(f"beamSize must be an integer: {exc}") from exc
        if not 1 <= beam_size <= MAX_BEAM_SIZE:
            raise NodeContractError(
                f"beamSize must be between 1 and {MAX_BEAM_SIZE} (got {beam_size}); m2cv6 "
                f"validates the same range and runs {M2CV6_BEAM_SIZE}. Each beam is a "
                "forward pass per token, so a wide beam on a long asset ends as a timeout."
            )

    if ctx.models is None:
        raise RuntimeError(
            "ctx.models is not configured; cannot reach the Models Service "
            "(MODELS_SERVICE_URL missing?)."
        )

    # Resolved HERE and carried forward, not re-resolved in collect: the clamp bound must be
    # the same number on both sides of the wait, and an asset whose duration is corrected in
    # between would otherwise clamp against a different value than the windows were chosen
    # against.
    duration_seconds: float | None = None
    duration_source = "unprobed"
    configured_duration = config.get("durationSeconds")
    if configured_duration not in (None, ""):
        try:
            duration_seconds = float(configured_duration)
            duration_source = "config"
        except (TypeError, ValueError):
            duration_seconds = None
    if duration_seconds is None and asset_id and ctx.assets is not None:
        probed = ctx.assets.get_duration_seconds(asset_id)
        if probed:
            duration_seconds = float(probed)
            duration_source = "asset"

    response = ctx.models.transcribe(
        model,
        # Sent alongside the s3 URI. An internal transport uses the latter; an external
        # provider needs the former, and this node does not decide which it got.
        audio_url or audio_s3_uri,
        audio_s3_uri=audio_s3_uri,
        language=language,
        translate=translate,
        regions=windows,
        beam_size=beam_size,
        initial_prompt=initial_prompt,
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
            "The Models Service accepted the request without returning a jobId "
            f"(response keys: {sorted(response)}). Nothing can wait on it. An inline "
            "response here means `async_` did not reach the service."
        )

    log.info(
        JOURNAL_SUBMITTED,
        extra={
            "journal_event": JOURNAL_SUBMITTED,
            "job_id": job_id,
            "model": model,
            "asset_id": asset_id,
            "audio_s3_uri": audio_s3_uri,
            "window_count": len(windows),
            "window_seconds": round(
                sum((w["endMs"] - w["startMs"]) / 1000.0 for w in windows if w["endMs"]), 3
            ),
            "language": language or "auto",
            "translate": translate,
            "beam_size": beam_size or "model-default",
            "initial_prompt_chars": len(initial_prompt or ""),
            "duration_source": duration_source,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "audio_s3_uri": audio_s3_uri,
            # Flat `event_source` / `job_id` at the top of `data`, NOT nested under a
            # `job_handle` key: the middleware hands the upstream's whole `data` dict to the
            # wait handler and does not project a sub-object, so nesting them makes
            # wait-for-async-job read None for both and fail while this output still looks
            # correct in isolation.
            "event_source": MODELS_EVENT_SOURCE,
            "job_id": job_id,
            "language": language,
            "translate": translate,
            "duration_seconds": duration_seconds,
            "regions": windows,
            "region_count": len(windows),
            "model": model,
            "skipped": False,
            "skipped_reason": None,
            "status": response.get("status"),
        }
    )
