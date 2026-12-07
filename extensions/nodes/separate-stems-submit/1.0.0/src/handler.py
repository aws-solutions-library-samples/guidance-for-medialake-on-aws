"""Submit an audio source-separation job.

Hands a separation request to the Models Service asynchronously and returns a
job handle for a downstream ``wait-for-async-job`` step. It never waits: the
model runs on a scale-to-zero GPU endpoint or a SaaS provider and a full-length
asset takes minutes, which no synchronous path survives.

Three behaviours carry the design:

**Self-skip on no music.** When the upstream detector reports
``has_music: false`` the node emits no job handle and returns
``status="skipped"``. This is the cost gate for speech-only content — and it is
also *why* there is no ``conditional-branch`` in the pipeline: a Choice-bearing
pipeline is emitted sequentially by the SFN generator and loses the parallelism
the three analysis chains depend on, so gating lives in the nodes instead.

**Region hints.** Detected music regions ride the request. The serving
container crops to them, so a two-hour video with twelve minutes of music pays
for roughly twelve minutes of GPU rather than two hours — while remaining ONE
invocation, with no per-segment fan-out in the state machine.

**The stem list is SENT (1.1.0).** 1.0.0 logged and echoed its ``stems`` setting
and never put it on the request, so every provider received the same implicit
"whatever you produce". It now resolves the setting — a preset name or a
comma-separated list of stem ids — into ``input.stems``. The field is
provider-agnostic: an internal Demucs endpoint ignores it and emits its fixed
stems, while AudioShake makes one task target per id. Validation happens here,
before anything is submitted, so a typo fails the step with a message naming the
bad id instead of failing one provider target after credits are reserved.

The model is referenced by ALIAS (``audio-separation-default``) by default, so
re-pinning Demucs or moving it between endpoints is a catalog change rather than
a pipeline edit; a ``providerId/providerModelId`` reference (``audioshake/vocals``)
works too.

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
    "DEFAULT_STEMS",
    "MAX_STEMS",
    "MODELS_EVENT_SOURCE",
    "STEM_PRESETS",
    "build_request_stems",
    "handler",
    "resolve_audio_uri",
    "resolve_num_speakers",
    "resolve_regions",
    "resolve_stems",
]

logger = logging.getLogger(__name__)

DEFAULT_MODEL_ALIAS = "audio-separation-default"

#: The event source the pipelines async-job router correlates Models Service
#: completions on. Must match `EVENT_SOURCE` in the Models Service's domain
#: events — `wait-for-async-job` registers the task token under this value and
#: the router looks it up by the same key.
MODELS_EVENT_SOURCE = "media-lake.models"

#: Named stem sets. ``four`` is the canonical Demucs output and stays the default,
#: so a pipeline that never set ``stems`` asks for exactly what it always got.
STEM_PRESETS: dict[str, tuple[str, ...]] = {
    "two": ("vocals", "instrumental"),
    "four": ("vocals", "drums", "bass", "other"),
    "six": ("vocals", "drums", "bass", "guitar", "piano", "other"),
    # Dialogue / music / effects — the dubbing split.
    "dme": ("dialogue", "music_fx", "effects"),
}

#: 1.0.0's second select option, kept so a pipeline moved onto this version keeps
#: its meaning ("vocals + accompaniment") instead of sending a stem id named
#: ``vocals-only`` that no provider produces.
_LEGACY_PRESET_ALIASES: dict[str, str] = {"vocals-only": "two"}

DEFAULT_STEMS = "four"

#: The Models Service's ``audio-separate`` contract caps ``input.stems`` at 20
#: unique entries — AudioShake's per-task target limit.
MAX_STEMS = 20

#: One stem id: what a provider can name a separation target. Applied after
#: lower-casing, so the setting is case-insensitive.
_STEM_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")

#: The stem whose provider target takes a speaker count.
_MULTI_VOICE = "multi_voice"


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _preset_names() -> str:
    return ", ".join(sorted(STEM_PRESETS))


def _expand_preset(name: str) -> list[str] | None:
    preset = _LEGACY_PRESET_ALIASES.get(name, name)
    return list(STEM_PRESETS[preset]) if preset in STEM_PRESETS else None


def resolve_stems(value: Any) -> list[str]:
    """Resolve the ``stems`` setting into an ordered, de-duplicated list of stem ids.

    Accepted forms:

    * absent / blank — the ``four`` preset (1.0.0's default, unchanged);
    * a preset name on its own (``two``, ``four``, ``six``, ``dme``);
    * a comma-separated list of stem ids (``vocals, drums``) or a JSON list of them.

    Ids are matched case-insensitively against ``^[a-z0-9][a-z0-9_-]{0,63}$``,
    de-duplicated keeping the first occurrence, and capped at 20. Empty segments
    (a trailing comma) are ignored, so ``four,`` is still the preset. A preset name
    inside a list is refused rather than guessed at: ``four,guitar`` is either a typo
    or a request for a stem literally called ``four``, and sending it would fail one
    provider target after the job was accepted.

    Raises:
        ValueError: The value names no stem, an id is malformed, a preset is mixed
            into a list, or more than 20 distinct stems are requested.
    """
    if value is None:
        return list(STEM_PRESETS[DEFAULT_STEMS])
    if isinstance(value, str):
        if not value.strip():
            return list(STEM_PRESETS[DEFAULT_STEMS])
        raw = value.split(",")
    elif isinstance(value, list):
        raw = []
        for entry in value:
            if not isinstance(entry, str):
                raise ValueError(
                    f"stems list entries must be stem id strings; got {type(entry).__name__} "
                    f"{entry!r}"
                )
            raw.append(entry)
    else:
        raise ValueError(
            f"stems must be a preset name ({_preset_names()}) or a comma-separated list of "
            f"stem ids; got {type(value).__name__} {value!r}"
        )

    segments = [segment.strip().lower() for segment in raw]
    segments = [segment for segment in segments if segment]
    if len(segments) == 1:
        preset = _expand_preset(segments[0])
        if preset is not None:
            return preset

    stems: list[str] = []
    for stem in segments:
        if _expand_preset(stem) is not None:
            raise ValueError(
                f"stems {value!r} mixes the preset name {stem!r} into a list of stem ids. "
                f"Use a preset on its own ({_preset_names()}) or list the stem ids."
            )
        if not _STEM_ID.fullmatch(stem):
            raise ValueError(
                f"stems {value!r} contains {stem!r}, which is not a stem id: an id is 1-64 "
                "characters of a-z, 0-9, '_' and '-', starting with a letter or digit "
                f"(case-insensitive). Presets: {_preset_names()}."
            )
        if stem not in stems:
            stems.append(stem)

    if not stems:
        raise ValueError(
            f"stems {value!r} names no stem. Use a preset ({_preset_names()}) or a "
            "comma-separated list of stem ids such as 'vocals,instrumental'."
        )
    if len(stems) > MAX_STEMS:
        raise ValueError(
            f"stems {value!r} asks for {len(stems)} distinct stems; a separation request "
            f"carries at most {MAX_STEMS}."
        )
    return stems


def resolve_num_speakers(value: Any) -> int | None:
    """The optional ``num_speakers`` setting as an integer >= 1, or ``None`` when unset.

    A digit string is accepted because a template variable substituted into the
    configuration arrives as text. A boolean is refused even though Python treats it
    as an int: ``true`` speakers is a wiring mistake, not a count of one.

    Raises:
        ValueError: The value is set but is not an integer >= 1.
    """
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        # ASCII only: str.isdigit() also accepts "²", which int() then rejects.
        if not (text.isascii() and text.isdigit()):
            raise ValueError(f"num_speakers must be an integer >= 1; got {value!r}")
        count = int(text)
    elif isinstance(value, bool):
        raise ValueError(f"num_speakers must be an integer >= 1; got {value!r}")
    elif isinstance(value, int):
        count = value
    elif isinstance(value, float) and value.is_integer():
        count = int(value)
    else:
        raise ValueError(f"num_speakers must be an integer >= 1; got {value!r}")
    if count < 1:
        raise ValueError(f"num_speakers must be an integer >= 1; got {value!r}")
    return count


def build_request_stems(stems: list[str], num_speakers: int | None) -> list[str | dict[str, Any]]:
    """The ``input.stems`` list the Models Service receives.

    Plain ids, except ``multi_voice`` when a speaker count is configured: that entry
    becomes ``{"id": "multi_voice", "numSpeakers": n}`` in place, so the target order
    the author wrote is the order the provider sees.
    """
    if num_speakers is None:
        return list(stems)
    return [
        {"id": stem, "numSpeakers": num_speakers} if stem == _MULTI_VOICE else stem
        for stem in stems
    ]


def resolve_audio_uri(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the analysis master's ``s3://`` URI.

    Priority: explicit config → the ``normalized`` managed component from
    ``audio-normalize`` → a bare ``audio_uri``/``s3_uri`` on the upstream data.
    """
    configured = config.get("audioUri")
    if isinstance(configured, str) and configured.strip():
        if not configured.startswith("s3://"):
            raise ValueError(f"Configured audioUri must be an s3:// URI: {configured}")
        return configured

    normalized = _as_record(data.get("normalized"))
    for candidate in (
        normalized.get("uri"),
        data.get("audio_uri"),
        data.get("s3_uri"),
    ):
        if isinstance(candidate, str) and candidate.startswith("s3://"):
            return candidate

    raise ValueError(
        "Could not resolve the audio URI. Provide config.audioUri, or place this "
        "node after audio-normalize so its `normalized` component is on the input."
    )


def resolve_regions(data: dict[str, Any]) -> list[dict[str, int]]:
    """Music regions from the upstream detector, normalized and validated.

    Malformed entries are DROPPED rather than failing the job: a region list is
    an optimization hint, and refusing the whole separation because one region
    came back without an end time would trade a cheap job for no job at all.
    Every surviving region is a positive-duration span.
    """
    raw = data.get("music_segments")
    if not isinstance(raw, list):
        return []
    regions: list[dict[str, int]] = []
    for entry in raw:
        record = _as_record(entry)
        start = record.get("startMs")
        end = record.get("endMs")
        if not isinstance(start, int) or not isinstance(end, int):
            continue
        if start < 0 or end <= start:
            continue
        regions.append({"startMs": start, "endMs": end})
    return regions


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Submit the separation job and emit its handle.

    Returns:
        NodeOutput whose ``data`` carries a flat ``event_source``/``job_id`` (for
        ``wait-for-async-job``), the echoed ``regions`` and ``asset_id`` the
        collect step needs, and ``status="skipped"`` with a null handle when no
        music was detected.
    """
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    asset_id = (config.get("assetId") or "").strip() or data.get("asset_id")
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError(
            "Missing or unresolved asset_id; provide config.assetId or place this "
            "node after a step that emits asset_id."
        )

    # Resolved BEFORE the no-music skip: both are static configuration, so a bad value
    # is an authoring error that should surface on the first run of the pipeline, not
    # on the first asset that happens to contain music.
    stems = resolve_stems(config.get("stems"))
    num_speakers = resolve_num_speakers(config.get("num_speakers"))
    request_stems = build_request_stems(stems, num_speakers)
    if num_speakers is not None and _MULTI_VOICE not in stems:
        log.warning(
            "SEPARATION_NUM_SPEAKERS_IGNORED",
            extra={
                "journal_event": "SEPARATION_NUM_SPEAKERS_IGNORED",
                "reason": "multi_voice_not_requested",
                "num_speakers": num_speakers,
                "stems": stems,
                "asset_id": asset_id,
                "correlation_id": ctx.correlation_id,
            },
        )

    require_music = bool(config.get("requireMusic", True))
    has_music = data.get("has_music")
    if require_music and has_music is False:
        # Not an error and not a failure — the common case for speech-only
        # content. Downstream collect/register steps see a null handle and
        # no-op, so the rest of the pipeline completes untouched.
        log.info(
            "SEPARATION_SKIPPED",
            extra={
                "journal_event": "SEPARATION_SKIPPED",
                "reason": "no_music_detected",
                "asset_id": asset_id,
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                "asset_id": asset_id,
                # Flat, and null, matching the emitted shape on the success path so a
                # downstream reader sees the same keys either way.
                "event_source": None,
                "job_id": None,
                "regions": [],
                "skipped": {
                    "reason": "no_music_detected",
                    "detail": (
                        "The upstream detector reported no music; separation was "
                        "not submitted and downstream registration is a no-op."
                    ),
                },
            },
            status="skipped",
        )

    audio_uri = resolve_audio_uri(config, data)
    regions = resolve_regions(data)
    model = (config.get("model") or "").strip() or DEFAULT_MODEL_ALIAS

    model_input: dict[str, Any] = {"audioUri": audio_uri, "stems": request_stems}
    if regions:
        model_input["regions"] = regions

    response = ctx.models.invoke(
        model,
        model_input,
        mode="audio-separate",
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
            f"The Models Service accepted the separation request without returning a "
            f"jobId (response keys: {sorted(response)}). Nothing can wait on it."
        )

    log.info(
        "SEPARATION_SUBMITTED",
        extra={
            "journal_event": "SEPARATION_SUBMITTED",
            "asset_id": asset_id,
            "job_id": job_id,
            "model": model,
            "stems": stems,
            "num_speakers": num_speakers,
            "region_count": len(regions),
            "audio_uri": audio_uri,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "audio_uri": audio_uri,
            # The shape `wait-for-async-job` actually reads: `event_source` and
            # `job_id` at the TOP of `data`, exactly as `transcribe-submit` emits
            # them. The middleware hands the upstream's whole `data` dict to the wait
            # handler and does NOT extract a sub-object — `sourceHandle: job_handle`
            # on the edge is a graph label, not a projection. Nesting these under a
            # `job_handle` key (which this node did) makes the wait node read
            # `event_source=None, job_id=None` and fail, while the upstream output
            # looks correct in isolation.
            "event_source": MODELS_EVENT_SOURCE,
            "job_id": job_id,
            "metadata": {
                "asset_id": asset_id,
                "capability": "audio-separate",
                "model": model,
                # The RESOLVED list (1.0.0 echoed the raw setting, e.g. "four"), so
                # whoever reads the handle sees what was actually requested.
                "stems": stems,
                # Echoed so the collect step can map per-region results back
                # to asset time without re-reading the detector's output.
                "regions": regions,
            },
            "regions": regions,
            "status": response.get("status"),
        }
    )
