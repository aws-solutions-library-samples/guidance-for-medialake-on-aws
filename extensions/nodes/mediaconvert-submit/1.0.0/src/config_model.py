"""Configuration validation model for the mediaconvert-submit 2.4+ node.

2.0.0 restructured the flat 1.x configuration into a structured
``outputs[]`` ladder; 2.1.0 adds a third output
kind, ``audio_stem``; 2.4.0 adds a fourth, ``reframed_video`` (a rendition
at a different aspect ratio — see ``reframe.py``), and a ``reframe`` block
that expands into one ``reframed_video`` per selected ratio:

* ``input`` — ``{source_mode: upstream|asset_service, asset_rendition?}``
* ``outputs[]`` — 1–10 items, each a ``proxy_video`` rendition
  (codec / rate control / quality / resolution / bitrate / container /
  audio settings / name modifier), a ``frame_sequence``
  (format / interval / width / name modifier), or an ``audio_stem``
  (audio codec / bitrate / channels / sample rate / name modifier)
* ``acceleration_mode`` and ``dry_run`` carried from 1.x

``audio_stem`` produces an audio-only rendition alongside the video
outputs. NOTE: it does NOT escape MediaConvert's job-level timeline
conformance — see the :class:`AudioStemOutput` caveat.

The Pydantic models below mirror the manifest ``config_schema`` exactly so
handler-side validation and design-time schema validation agree.

"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from reframe import (
    CenterCrop,
    Framing,
    ReframeBlock,
    box_fits_ratio,
    coerce_framing,
    expand_reframe,
    normalize_ratio_key,
    smart_crop_allowed,
)

__all__ = [
    "MAX_OUTPUTS",
    "AudioStemOutput",
    "FrameSequenceOutput",
    "InputConfig",
    "MediaConvertSubmitConfigV2",
    "OutputSpec",
    "ProxyVideoOutput",
    "ReframedVideoOutput",
    "audio_stem_container",
    "audio_stem_extension",
]

#: Ladder cap, applied AFTER ``reframe`` expansion.
MAX_OUTPUTS = 10

#: Characters allowed in a MediaConvert NameModifier (subset, conservative).
_NAME_MODIFIER_SAFE = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"


class InputConfig(BaseModel):
    """Source-resolution block (``input`` in the config schema)."""

    model_config = ConfigDict(extra="forbid")

    source_mode: Literal["upstream", "asset_service"]
    asset_rendition: str = Field(default="original", min_length=1)
    # MediaConvert conforms every output of a job to the job's video timeline,
    # so a source whose audio outlives its video track (observed live: a 17s
    # video track carrying 130.6s of audio) yields outputs truncated at the
    # video end — players stop there and the rest of the program is
    # unreachable in-app. ``pad_video`` maps to MediaConvert's
    # ``Input.VideoSelector.PadVideo = BLACK``: black frames are synthesized
    # so the video (and therefore the job timeline) matches the audio
    # duration and outputs carry the complete program. No effect on sources
    # whose tracks already align.
    pad_video: bool = False
    # 2.3.0: when the run's subject is an ASSET SEGMENT with a time
    # window, cut the job input to that window (MediaConvert InputClippings) so every
    # output is just the segment. A whole-asset subject is transcoded whole.
    clip_to_subject_segment: bool = False
    # Frames per second used to express the window as a timecode. Absent → read from
    # the source representation's technical metadata (MediaInfo ``video[0].frameRate``).
    clip_frame_rate: float | None = Field(default=None, gt=0, le=240)


class ProxyVideoOutput(BaseModel):
    """A single proxy video rendition in the output ladder."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["proxy_video"] = "proxy_video"
    name: str = ""
    codec: Literal["H264", "H265"]
    rate_control: Literal["QVBR", "VBR", "CBR"] = "QVBR"
    quality_level: int = Field(default=7, ge=1, le=10)
    max_height: int = Field(default=720, ge=240, le=4320)
    max_bitrate_kbps: int = Field(default=2500, ge=500, le=50000)
    container: Literal["MP4"] = "MP4"
    # Audio settings for the rendition.
    audio_codec: Literal["AAC", "MP3", "OPUS"] = "AAC"
    audio_bitrate_kbps: int = Field(default=128, ge=32, le=320)
    audio_channels: int = Field(default=2, ge=1, le=8)
    audio_sample_rate: int = Field(default=48000, ge=22050, le=96000)
    # MediaConvert NameModifier appended to the output file name. When
    # empty, one is derived from ``name`` (or the output index).
    name_modifier: str = ""

    @field_validator("name_modifier")
    @classmethod
    def validate_name_modifier(cls, v: str) -> str:
        if v and any(c not in _NAME_MODIFIER_SAFE for c in v):
            msg = f"name_modifier contains unsupported characters: {v!r}"
            raise ValueError(msg)
        return v


class FrameSequenceOutput(BaseModel):
    """A frame-capture output in the output ladder."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["frame_sequence"] = "frame_sequence"
    name: str = ""
    format: Literal["JPEG", "PNG"]
    interval_seconds: int = Field(default=1, ge=1, le=60)
    width: int = Field(default=320, ge=64, le=1920)
    name_modifier: str = ""

    @field_validator("name_modifier")
    @classmethod
    def validate_name_modifier(cls, v: str) -> str:
        if v and any(c not in _NAME_MODIFIER_SAFE for c in v):
            msg = f"name_modifier contains unsupported characters: {v!r}"
            raise ValueError(msg)
        return v


class AudioStemOutput(BaseModel):
    """An audio-only output in the output ladder.

    Emits an OutputGroup with **no VideoDescription** — an audio rendition
    produced alongside the video outputs in one job.

    CAVEAT (verified live): MediaConvert conforms **every** output of a job
    to the job's video timeline when the input carries a video track. A
    source whose audio outlives its video (a 17s video track with 130.6s of
    audio) yields an audio_stem truncated to ~17s, exactly like the muxed
    proxy. Use this kind for renditions of normally-conformed sources; when
    the FULL audio essence must be preserved regardless of the video track,
    extract it outside MediaConvert (the ffmpeg ``audio-proxy`` node — see
    default-video-pipeline 1.3.2).

    The container is derived from the codec (no config knob): AAC ships in
    MP4 (``audio/mp4``), MP3 ships in RAW (a bare ``.mp3``); OPUS is
    intentionally not offered because MediaConvert cannot put it in either
    of those containers.
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["audio_stem"] = "audio_stem"
    name: str = ""
    audio_codec: Literal["AAC", "MP3"] = "AAC"
    audio_bitrate_kbps: int = Field(default=128, ge=32, le=320)
    audio_channels: int = Field(default=2, ge=1, le=8)
    audio_sample_rate: int = Field(default=48000, ge=22050, le=96000)
    name_modifier: str = ""

    @field_validator("name_modifier")
    @classmethod
    def validate_name_modifier(cls, v: str) -> str:
        if v and any(c not in _NAME_MODIFIER_SAFE for c in v):
            msg = f"name_modifier contains unsupported characters: {v!r}"
            raise ValueError(msg)
        return v


class ReframedVideoOutput(BaseModel):
    """A rendition at a different aspect ratio than the source (2.4.0).

    Unlike ``proxy_video`` (which sets only a max height and keeps the
    source shape), a reframed output has a fixed ``aspect_ratio`` from the
    catalog, a ``resolution`` class that fixes its pixel size, and a
    ``framing`` that says how the source picture is fitted into it. Output
    bytes are never registered by this node: the completion leg reports them
    and ``register-renditions`` registers them (as representations of the
    parent or as derived assets).
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["reframed_video"] = "reframed_video"
    name: str = ""
    aspect_ratio: str
    # A default is not validated, so it must already be a model: 2.4.0's
    # ``coerce_framing("center_crop")`` returned a dict and an output without a
    # framing failed with AttributeError instead of defaulting to a centre crop.
    framing: Framing = Field(default_factory=CenterCrop)
    resolution: Literal["720", "1080", "source"] = "1080"
    codec: Literal["H264", "H265"] = "H264"
    rate_control: Literal["QVBR", "VBR", "CBR"] = "QVBR"
    quality_level: int = Field(default=8, ge=1, le=10)
    max_bitrate_kbps: int = Field(default=8000, ge=500, le=50000)
    container: Literal["MP4"] = "MP4"
    audio_codec: Literal["AAC", "MP3", "OPUS"] = "AAC"
    audio_bitrate_kbps: int = Field(default=128, ge=32, le=320)
    audio_channels: int = Field(default=2, ge=1, le=8)
    audio_sample_rate: int = Field(default=48000, ge=22050, le=96000)
    name_modifier: str = ""

    @field_validator("aspect_ratio")
    @classmethod
    def _known_ratio(cls, v: str) -> str:
        # A preset key or a custom W:H (2.5.0), always stored in its canonical form.
        return normalize_ratio_key(v)

    @field_validator("framing", mode="before")
    @classmethod
    def _coerce_framing(cls, v: Any) -> Any:
        return coerce_framing(v)

    @field_validator("name_modifier")
    @classmethod
    def validate_name_modifier(cls, v: str) -> str:
        if v and any(c not in _NAME_MODIFIER_SAFE for c in v):
            msg = f"name_modifier contains unsupported characters: {v!r}"
            raise ValueError(msg)
        return v

    @model_validator(mode="after")
    def _framing_fits_ratio(self) -> ReframedVideoOutput:
        if self.framing.kind == "smart_crop" and not smart_crop_allowed(self.aspect_ratio):
            msg = (
                f"framing 'smart_crop' supports vertical or square outputs only; "
                f"{self.aspect_ratio!r} is landscape. Use center_crop or letterbox."
            )
            raise ValueError(msg)
        if self.framing.kind == "crop_plan":
            plan_ratio = self.framing.aspect_ratio
            if plan_ratio is not None and plan_ratio != self.aspect_ratio:
                msg = (
                    f"crop_plan was drawn for {plan_ratio!r} but this output is "
                    f"{self.aspect_ratio!r}; a box of another shape would be padded, not cropped."
                )
                raise ValueError(msg)
            # Every box, not only the first: since 2.6.0 each one renders a span.
            for index, box in enumerate(self.framing.boxes):
                if not box_fits_ratio(box, self.aspect_ratio):
                    msg = (
                        f"crop_plan box {index + 1} (from {box.t_ms} ms) is "
                        f"{box.width}x{box.height}, which does not have the "
                        f"{self.aspect_ratio} shape; a box of another shape would be padded, "
                        "not cropped."
                    )
                    raise ValueError(msg)
        return self


def audio_stem_container(codec: str) -> str:
    """MediaConvert container for an audio stem codec (AAC→MP4, MP3→RAW)."""
    return "MP4" if codec == "AAC" else "RAW"


def audio_stem_extension(codec: str) -> str:
    """Output file extension MediaConvert produces for an audio stem codec."""
    return ".mp4" if codec == "AAC" else ".mp3"


#: Discriminated union over the four output kinds.
OutputSpec = Annotated[
    ProxyVideoOutput | FrameSequenceOutput | AudioStemOutput | ReframedVideoOutput,
    Field(discriminator="kind"),
]


class MediaConvertSubmitConfigV2(BaseModel):
    """Validated configuration for the mediaconvert-submit 2.x node (2.4.0 shape).

    ``outputs`` may be empty in the raw config when ``reframe`` is set: the block
    expands into ``reframed_video`` outputs that are APPENDED to the ladder before
    the per-job validators run, so every downstream reader sees one flat list.
    """

    model_config = ConfigDict(extra="forbid")

    input: InputConfig
    outputs: list[OutputSpec] = Field(default_factory=list, max_length=MAX_OUTPUTS)
    #: 2.4.0: one ``reframed_video`` per selected ratio, from trigger-form input.
    reframe: ReframeBlock | None = None
    acceleration_mode: Literal["DISABLED", "ENABLED", "PREFERRED"] = "PREFERRED"
    dry_run: bool = False
    # 2.3.0: register the outputs as representations of the source asset (the 2.x
    # behaviour) or only report where they were written. A segment clip is not a
    # viewing proxy of the whole asset, so a clipping pipeline turns this off.
    register_outputs: bool = True
    # 2.4.0: the asset the renditions belong to, and the representation they derive
    # from, when neither arrives on the upstream payload or the run's subject. Both
    # are declared ``wired`` parameters (a ``{{...}}`` reference the pipeline body
    # sets), read by the handler after validation; ``extra="forbid"`` would otherwise
    # refuse the very keys the manifest declares.
    asset_id: str = ""
    representation_id: str = ""

    @property
    def proxy_video_outputs(self) -> list[ProxyVideoOutput]:
        """All ``proxy_video`` outputs, in ladder order."""
        return [o for o in self.outputs if isinstance(o, ProxyVideoOutput)]

    @property
    def frame_sequence_outputs(self) -> list[FrameSequenceOutput]:
        """All ``frame_sequence`` outputs, in ladder order."""
        return [o for o in self.outputs if isinstance(o, FrameSequenceOutput)]

    @property
    def audio_stem_outputs(self) -> list[AudioStemOutput]:
        """All ``audio_stem`` outputs, in ladder order."""
        return [o for o in self.outputs if isinstance(o, AudioStemOutput)]

    @property
    def reframed_video_outputs(self) -> list[ReframedVideoOutput]:
        """All ``reframed_video`` outputs (explicit and expanded), in ladder order."""
        return [o for o in self.outputs if isinstance(o, ReframedVideoOutput)]

    @property
    def uses_smart_crop(self) -> bool:
        return any(o.framing.kind == "smart_crop" for o in self.reframed_video_outputs)

    @property
    def stitched_plan_output(self) -> ReframedVideoOutput | None:
        """The output whose multi-span crop plan makes this a stitched job (2.6.0)."""
        for output in self.reframed_video_outputs:
            framing = output.framing
            if framing.kind == "crop_plan" and framing.is_multi_span:
                return output
        return None

    @property
    def effective_acceleration_mode(self) -> str:
        """Smart crop (AWS docs) and multi-span plans run without acceleration.

        ``PREFERRED`` is downgraded to ``DISABLED`` silently (it was only a
        preference); ``ENABLED`` is refused by :meth:`_smart_crop_excludes_acceleration`
        and :meth:`_stitched_plan_runs_alone`.
        """
        if self.uses_smart_crop or self.stitched_plan_output is not None:
            return "DISABLED"
        return self.acceleration_mode

    @model_validator(mode="before")
    @classmethod
    def _expand_reframe_block(cls, data: Any) -> Any:
        """Append the ``reframe`` block's outputs to ``outputs`` (2.4.0)."""
        if not isinstance(data, dict):
            return data
        raw = data.get("reframe")
        if raw is None:
            return data
        block = raw if isinstance(raw, ReframeBlock) else ReframeBlock.model_validate(raw)
        outputs = list(data.get("outputs") or [])
        outputs.extend(expand_reframe(block))
        return {**data, "outputs": outputs, "reframe": block}

    @model_validator(mode="after")
    def _at_least_one_output(self) -> MediaConvertSubmitConfigV2:
        if not self.outputs:
            msg = "outputs must contain at least one output (or set a reframe block)"
            raise ValueError(msg)
        if len(self.outputs) > MAX_OUTPUTS:
            msg = (
                f"a job may carry at most {MAX_OUTPUTS} outputs; {len(self.outputs)} after "
                "expanding the reframe block. Select fewer ratios or shorten the ladder."
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _smart_crop_excludes_acceleration(self) -> MediaConvertSubmitConfigV2:
        """``smart_crop`` cannot run on an accelerated job (MediaConvert docs).

        ``PREFERRED`` is downgraded at submit time; an explicit ``ENABLED`` is a
        contradiction the author must resolve.
        """
        if self.uses_smart_crop and self.acceleration_mode == "ENABLED":
            msg = (
                "framing 'smart_crop' (Elemental Inference) is incompatible with "
                "acceleration_mode 'ENABLED'. Set acceleration_mode to DISABLED or "
                "PREFERRED (PREFERRED is downgraded automatically)."
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _stitched_plan_runs_alone(self) -> MediaConvertSubmitConfigV2:
        """A multi-span crop plan is the job's only output (2.6.0).

        The plan is the input's ``Crop`` plus video overlays, and both apply to EVERY
        output of the job: a second output would be cut to the same boxes. So the plan
        renders alone; other ratios or a proxy go in another run.
        """
        plan_output = self.stitched_plan_output
        if plan_output is None:
            return self
        if len(self.outputs) != 1:
            msg = (
                "a crop_plan with several boxes renders as its own job: each span's crop "
                "applies to every output of the job. Render "
                f"{plan_output.aspect_ratio!r} on its own and the other "
                f"{len(self.outputs) - 1} output(s) in another run."
            )
            raise ValueError(msg)
        if self.acceleration_mode == "ENABLED":
            msg = (
                "a crop_plan with several boxes runs without accelerated transcoding (it is "
                "rendered with video overlays). Set acceleration_mode to DISABLED or PREFERRED."
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _pad_video_excludes_frame_sequences(self) -> MediaConvertSubmitConfigV2:
        """``pad_video`` cannot share a job with a ``frame_sequence`` output.

        MediaConvert rejects the whole job otherwise (verified live):
        ``PadVideo`` requires EVERY output group to carry an audio output,
        and a RAW frame-capture group cannot. Failing here turns a runtime
        CreateJob rejection — which failed every ingest of the pipeline —
        into a design-time configuration error.
        """
        if self.input.pad_video and self.frame_sequence_outputs:
            msg = (
                "input.pad_video cannot be combined with a frame_sequence "
                "output: MediaConvert requires every output group of a padded "
                "job to carry an audio output, and a frame-capture group "
                "cannot. Put the frame sequence in a separate unpadded "
                "mediaconvert-submit job."
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _frame_sequences_need_a_video_output(self) -> MediaConvertSubmitConfigV2:
        """A job whose only outputs are frame captures is invalid.

        MediaConvert rejects it (verified live): "The only outputs in your
        job are Frame capture to JPEG. You must include at least one output
        that has full video." Audio-only outputs do not satisfy the
        requirement. Include a proxy_video output in the same job — a small
        throwaway carrier rendition works when the frames are all you need.
        """
        if self.frame_sequence_outputs and not (
            self.proxy_video_outputs or self.reframed_video_outputs
        ):
            msg = (
                "A job containing frame_sequence outputs must also contain at "
                "least one proxy_video (or reframed_video) output: MediaConvert rejects jobs whose "
                "only outputs are frame captures ('You must include at least "
                "one output that has full video'). Add a proxy_video output — "
                "a low-resolution carrier rendition suffices if the frames "
                "are all you need."
            )
            raise ValueError(msg)
        return self


def resolve_name_modifier(output: OutputSpec, index: int) -> str:
    """Return the effective MediaConvert NameModifier for an output.

    Priority: explicit ``name_modifier`` → sanitised ``name`` → positional
    fallback ``out{index}``. MediaConvert requires distinct NameModifiers
    when multiple outputs share a destination; per-output destinations
    make this a naming convenience rather than a collision guard.
    """
    if output.name_modifier:
        return output.name_modifier
    if output.name:
        sanitised = "".join(c if c in _NAME_MODIFIER_SAFE else "_" for c in output.name)
        return f"_{sanitised}" if not sanitised.startswith(("_", "-")) else sanitised
    return f"_out{index}"
