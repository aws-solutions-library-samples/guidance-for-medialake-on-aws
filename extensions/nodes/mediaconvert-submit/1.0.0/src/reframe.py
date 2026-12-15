"""Social-platform reframing for the mediaconvert-submit 2.4+ node.

2.4.0 adds a fourth output kind, ``reframed_video``: a rendition whose **aspect
ratio** differs from the source's — a vertical 9:16 for Reels / Shorts / TikTok, a
1:1 square for feeds, and so on. Up to 2.3.x every video output kept the source's
shape (``Height`` only, ``ScalingBehavior: DEFAULT``); this module decides the
output geometry and how the picture is fitted into it.

Three things live here, all pure (no AWS calls):

* :data:`ASPECT_RATIOS` — the catalog of standard social ratios with their 1080-class
  sizes and the platforms they serve. The trigger form's options and the node's
  validation read the same keys. 2.5.0 adds **custom** ``W:H`` ratios on top of this
  preset list: :func:`normalize_ratio_key` turns any spelling into one canonical key
  and :func:`resolve_ratio` returns the spec for a preset or a custom key. Every
  consumer goes through those two, never the dict directly.
* :class:`Framing` — a discriminated union over how the source is fitted into the
  target shape. ``center_crop`` / ``anchored_crop`` / ``letterbox`` / ``smart_crop``
  are the supported kinds today; ``crop_plan`` is reserved for later (crop boxes produced by
  Elemental Inference and reviewed or drawn by a user). Today it renders a one-box plan
  as a static MediaConvert ``Crop``; a multi-box plan is refused by name.
* :func:`expand_reframe` — turns the ``reframe`` block (one ratio list, one framing,
  one encode template) into concrete ``reframed_video`` outputs so a pipeline can let
  the user pick N ratios without the ladder being dynamic.

Geometry helpers (:func:`target_size`, :func:`crop_rectangle`) compute even pixel
sizes and the crop window from the source dimensions MediaInfo reports.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = [
    "CUSTOM_RATIO_MAX_SIDE",
    "MAX_PLAN_SPANS",
    "plan_spans",
    "CUSTOM_RATIO_MAX_TERM",
    "box_fits_ratio",
    "is_known_ratio",
    "normalize_ratio_key",
    "parse_ratio_list",
    "resolve_ratio",
    "framing_for_ratio",
    "ASPECT_RATIOS",
    "ASPECT_RATIO_KEYS",
    "RESOLUTIONS",
    "SMART_CROP_REGIONS",
    "AnchoredCrop",
    "AspectRatioSpec",
    "CenterCrop",
    "CropBox",
    "CropPlan",
    "Framing",
    "Letterbox",
    "ReframeBlock",
    "ReframeTemplate",
    "SmartCrop",
    "crop_rectangle",
    "expand_reframe",
    "framing_label",
    "smart_crop_allowed",
    "target_size",
]


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AspectRatioSpec:
    """One standard social aspect ratio."""

    key: str
    #: Width:height as a reduced fraction.
    ratio: Fraction
    #: The 1080-class size (the long or short side is 1080, per platform convention).
    width_1080: int
    height_1080: int
    label: str
    platforms: tuple[str, ...]

    @property
    def is_portrait_or_square(self) -> bool:
        return self.ratio <= 1


ASPECT_RATIOS: dict[str, AspectRatioSpec] = {
    spec.key: spec
    for spec in (
        AspectRatioSpec(
            "9x16",
            Fraction(9, 16),
            1080,
            1920,
            "9:16 vertical",
            (
                "TikTok",
                "Instagram Reels",
                "Instagram Stories",
                "YouTube Shorts",
                "Facebook Reels",
                "Snapchat Spotlight",
                "Pinterest video",
            ),
        ),
        AspectRatioSpec(
            "4x5",
            Fraction(4, 5),
            1080,
            1350,
            "4:5 portrait",
            ("Instagram feed", "Facebook feed", "LinkedIn mobile feed", "Threads"),
        ),
        AspectRatioSpec(
            "3x4",
            Fraction(3, 4),
            1080,
            1440,
            "3:4 portrait",
            ("Instagram grid", "Instagram feed"),
        ),
        AspectRatioSpec(
            "1x1",
            Fraction(1, 1),
            1080,
            1080,
            "1:1 square",
            ("Instagram", "Facebook", "LinkedIn", "X"),
        ),
        AspectRatioSpec(
            "2x3",
            Fraction(2, 3),
            1080,
            1620,
            "2:3 portrait",
            ("Pinterest pins",),
        ),
        AspectRatioSpec(
            "16x9",
            Fraction(16, 9),
            1920,
            1080,
            "16:9 landscape",
            ("YouTube", "X", "LinkedIn", "Facebook", "Web"),
        ),
        AspectRatioSpec(
            "1.91x1",
            Fraction(191, 100),
            1200,
            628,
            "1.91:1 landscape",
            ("Link previews", "Facebook ads", "LinkedIn ads", "X ads"),
        ),
    )
}

ASPECT_RATIO_KEYS: tuple[str, ...] = tuple(ASPECT_RATIOS)

#: ``720``/``1080`` scale the catalog size by the short side; ``source`` picks the largest
#: catalog-shaped size that fits inside the source without upscaling.
RESOLUTIONS: tuple[str, ...] = ("720", "1080", "source")

#: Where MediaConvert Smart features (Elemental Inference) are available —
#: https://docs.aws.amazon.com/mediaconvert/latest/ug/elemental-inference.html
SMART_CROP_REGIONS: frozenset[str] = frozenset(
    {"us-east-1", "us-west-2", "eu-west-1", "ap-south-1", "ap-southeast-2"}
)


# ---------------------------------------------------------------------------
# Custom ratios (2.5.0)
# ---------------------------------------------------------------------------

#: Largest term a user may type in ``W:H`` (after spaces are dropped).
CUSTOM_RATIO_MAX_TERM = 100
#: The narrowest and widest custom shapes (1:3 .. 3:1). At the 1080 class the long side
#: is then at most 3240 px, inside every codec's limit with room for ``source``.
_CUSTOM_RATIO_MIN = Fraction(1, 3)
_CUSTOM_RATIO_MAX = Fraction(3, 1)
#: No output side of a custom ratio may exceed this (even, H.264 level-safe).
CUSTOM_RATIO_MAX_SIDE = 4096
#: The short side of a custom ratio's 1080-class size, as for the presets.
_CUSTOM_SHORT_SIDE = 1080

_RATIO_BY_FRACTION: dict[Fraction, str] = {spec.ratio: key for key, spec in ASPECT_RATIOS.items()}


class RatioError(ValueError):
    """A ratio key that is neither a preset nor a valid custom ``W:H``."""


def _split_terms(raw: str) -> tuple[str, str]:
    text = "".join(str(raw).split()).lower()
    for sep in (":", "x", "/"):
        if text.count(sep) == 1:
            left, right = text.split(sep)
            return left, right
    raise RatioError(
        f"aspect ratio {raw!r} is not W:H (for example 5:7 or 9x16); presets: "
        f"{', '.join(ASPECT_RATIO_KEYS)}"
    )


def normalize_ratio_key(raw: str) -> str:
    """The one canonical key for any spelling of a ratio.

    * A preset key is returned as is (``9x16``, ``1.91x1``), and so is any spelling
      that reduces to a preset (``18:32`` → ``9x16``, ``191:100`` → ``1.91x1``), so a
      preset and a custom entry never produce two renditions of one shape.
    * Otherwise ``W:H`` / ``WxH`` / ``W/H`` with whole numbers 1–100 is reduced to
      lowest terms and written ``WxH`` (``10:14`` → ``5x7``).

    Raises :class:`RatioError` (a ``ValueError``) with a message a user can act on.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise RatioError("aspect ratio is empty; use W:H such as 5:7")
    compact = "".join(raw.split()).lower().replace(":", "x")
    if compact in ASPECT_RATIOS:
        return compact
    left, right = _split_terms(raw)
    try:
        if "." in left or "." in right:
            frac = Fraction(left) / Fraction(right)
            whole = False
        else:
            w, h = int(left), int(right)
            frac = Fraction(w, h) if h else None
            whole = True
    except (ValueError, ZeroDivisionError):
        frac = None
    if frac is None or frac <= 0:
        raise RatioError(f"aspect ratio {raw!r} needs two positive numbers, such as 5:7")
    if frac in _RATIO_BY_FRACTION:
        return _RATIO_BY_FRACTION[frac]
    if not whole:
        raise RatioError(
            f"aspect ratio {raw!r}: custom ratios use whole numbers (for example 191:100 "
            "rather than 1.91:1, except for the 1.91x1 preset)"
        )
    if not (1 <= w <= CUSTOM_RATIO_MAX_TERM and 1 <= h <= CUSTOM_RATIO_MAX_TERM):
        raise RatioError(
            f"aspect ratio {raw!r}: each side must be a whole number from 1 to "
            f"{CUSTOM_RATIO_MAX_TERM}"
        )
    if not (_CUSTOM_RATIO_MIN <= frac <= _CUSTOM_RATIO_MAX):
        raise RatioError(
            f"aspect ratio {raw!r} is too {'narrow' if frac < 1 else 'wide'}; custom "
            "ratios must be between 1:3 and 3:1"
        )
    return f"{frac.numerator}x{frac.denominator}"


def is_known_ratio(key: str) -> bool:
    """Whether ``key`` is a canonical preset or custom key (no normalisation)."""
    try:
        return normalize_ratio_key(key) == key
    except RatioError:
        return False


def resolve_ratio(key: str) -> AspectRatioSpec:
    """The spec for a canonical preset or custom key.

    A custom spec gets a 1080-class size with a 1080 short side and an even long side,
    labelled ``W:H custom``. Non-canonical spellings are refused: callers normalise
    first (the config models do), so every downstream key is canonical.
    """
    if key in ASPECT_RATIOS:
        return ASPECT_RATIOS[key]
    canonical = normalize_ratio_key(key)
    if canonical != key:
        raise RatioError(f"aspect ratio {key!r} is not canonical; use {canonical!r}")
    w, h = (int(part) for part in key.split("x"))
    ratio = Fraction(w, h)
    if ratio <= 1:
        width, height = _CUSTOM_SHORT_SIDE, _even(int(_CUSTOM_SHORT_SIDE / ratio))
    else:
        width, height = _even(int(_CUSTOM_SHORT_SIDE * ratio)), _CUSTOM_SHORT_SIDE
    if max(width, height) > CUSTOM_RATIO_MAX_SIDE:  # pragma: no cover - bounded above
        raise RatioError(f"aspect ratio {key!r} gives a side over {CUSTOM_RATIO_MAX_SIDE} px")
    return AspectRatioSpec(key, ratio, width, height, f"{w}:{h} custom", ())


def parse_ratio_list(value: Any) -> list[str]:
    """A list of raw ratio strings from a list, or a comma/semicolon separated string.

    Trigger forms deliver a multiselect as a list and a text field as one string
    (``"5:7, 21:9"``); an empty string or ``None`` is an empty list.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.replace(";", ",").split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            out.extend(parse_ratio_list(item) if isinstance(item, str) else [item])
        return out
    return [value]


def smart_crop_allowed(ratio_key: str) -> bool:
    """Smart crop supports vertical and square outputs only (width <= height)."""
    try:
        return resolve_ratio(ratio_key).is_portrait_or_square
    except RatioError:
        return False


# ---------------------------------------------------------------------------
# Framing union
# ---------------------------------------------------------------------------


class CenterCrop(BaseModel):
    """Fill the target shape and cut what does not fit, centred (MediaConvert ``FILL``)."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["center_crop"] = "center_crop"


class AnchoredCrop(BaseModel):
    """Fill the target shape, keeping one edge of the source (explicit ``Crop``)."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["anchored_crop"] = "anchored_crop"
    anchor: Literal["left", "right", "top", "bottom"]


class Letterbox(BaseModel):
    """Fit the whole picture inside the target shape; pad the rest black (``FIT``)."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["letterbox"] = "letterbox"


class SmartCrop(BaseModel):
    """Elemental Inference picks the region of interest per shot (``SMART_CROP``)."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["smart_crop"] = "smart_crop"


#: The most spans a plan may render: the first span is the input crop and every later
#: one is a video overlay, and MediaConvert allows at most 99 overlays per job.
MAX_PLAN_SPANS = 100


class CropBox(BaseModel):
    """One crop window on the source, in source pixels, from ``t_ms`` onwards.

    ``t_ms`` is SOURCE media time. A box holds until the next box's ``t_ms`` (or the
    end of the render), so a plan's spans are contiguous by construction: there is no
    way to write a gap or an overlap.

    The box must have the target ratio (within a one-pixel tolerance) — a plan box
    that does not is a plan for a different output.

    Offsets and sizes are rounded down to even numbers (2.8.4), because MediaConvert's
    ``Crop`` refuses odd values. Rounding down keeps the box inside the source. Before
    2.8.4 an odd box (one written through the API, not the editor) failed the job.
    """

    model_config = ConfigDict(extra="forbid")
    t_ms: int = Field(default=0, ge=0)
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(ge=2)
    height: int = Field(ge=2)

    @field_validator("x", "y", "width", "height")
    @classmethod
    def _round_down_to_even(cls, v: int) -> int:
        return _even(v)


class CropPlan(BaseModel):
    """A time-coded set of crop boxes (Inference-produced, hand-drawn, or adjusted).

    One box renders as a static output ``Crop`` (as in 2.4). Several boxes (2.6.0) render
    in one job: the first span is the input's ``Crop`` and every later span a cropped
    video overlay of the same file, so audio is never cut. Boxes must be in strictly
    increasing ``t_ms``.
    """

    model_config = ConfigDict(extra="forbid")
    kind: Literal["crop_plan"] = "crop_plan"
    source: Literal["inference", "manual", "adjusted"] = "manual"
    boxes: list[CropBox] = Field(min_length=1, max_length=MAX_PLAN_SPANS)
    #: Which ratio the boxes were drawn for; ``None`` means "every selected ratio" and
    #: is only valid when one ratio is selected.
    aspect_ratio: str | None = None
    #: The source size the boxes were drawn against. When given, a source of another
    #: size is refused rather than cropped with boxes meant for a different frame.
    source_width: int | None = Field(default=None, ge=2)
    source_height: int | None = Field(default=None, ge=2)
    #: Provenance (2.8.0), carried onto the rendition: the plan's lane, its name, and the
    #: saved version rendered (None when the editor rendered an unsaved plan).
    plan_namespace: str | None = None
    plan_name: str | None = None
    plan_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _ordered_boxes(self) -> CropPlan:
        times = [b.t_ms for b in self.boxes]
        for prev, cur in zip(times, times[1:], strict=False):
            if cur <= prev:
                msg = (
                    "crop_plan boxes must be in strictly increasing t_ms (each box holds "
                    f"until the next); {cur} ms follows {prev} ms"
                )
                raise ValueError(msg)
        if (self.source_width is None) != (self.source_height is None):
            msg = "crop_plan.source_width and source_height are given together or not at all"
            raise ValueError(msg)
        if self.aspect_ratio is not None:
            try:
                self.aspect_ratio = normalize_ratio_key(self.aspect_ratio)
            except RatioError as exc:
                msg = f"crop_plan.aspect_ratio: {exc}"
                raise ValueError(msg) from None
        return self

    @property
    def is_multi_span(self) -> bool:
        return len(self.boxes) > 1


Framing = Annotated[
    CenterCrop | AnchoredCrop | Letterbox | SmartCrop | CropPlan,
    Field(discriminator="kind"),
]

#: Kinds a trigger form can offer as a plain select (string → object coercion below).
_SIMPLE_FRAMING_KINDS = {"center_crop", "letterbox", "smart_crop"}


def coerce_framing(value: Any) -> Any:
    """Accept the trigger-form spelling ``"center_crop"`` as ``{"kind": "center_crop"}``.

    ``anchored_crop`` and ``crop_plan`` carry data and must be objects.
    """
    if isinstance(value, str):
        if value in _SIMPLE_FRAMING_KINDS:
            return {"kind": value}
        if value.startswith("anchored_crop:"):
            return {"kind": "anchored_crop", "anchor": value.split(":", 1)[1]}
    return value


def framing_label(framing: Any) -> str:
    """A short human label used in logs and the registered technical metadata."""
    kind = getattr(framing, "kind", "")
    if kind == "anchored_crop":
        return f"anchored_crop:{framing.anchor}"
    if kind == "crop_plan":
        return f"crop_plan:{framing.source}"
    return kind


# ---------------------------------------------------------------------------
# Reframe block
# ---------------------------------------------------------------------------


class ReframeTemplate(BaseModel):
    """Encode settings shared by every expanded ``reframed_video`` output."""

    model_config = ConfigDict(extra="forbid")
    codec: Literal["H264", "H265"] = "H264"
    rate_control: Literal["QVBR", "VBR", "CBR"] = "QVBR"
    quality_level: int = Field(default=8, ge=1, le=10)
    max_bitrate_kbps: int = Field(default=8000, ge=500, le=50000)
    container: Literal["MP4"] = "MP4"
    audio_codec: Literal["AAC", "MP3", "OPUS"] = "AAC"
    audio_bitrate_kbps: int = Field(default=128, ge=32, le=320)
    audio_channels: int = Field(default=2, ge=1, le=8)
    audio_sample_rate: int = Field(default=48000, ge=22050, le=96000)


class ReframeBlock(BaseModel):
    """``reframe`` config: expands to one ``reframed_video`` output per ratio.

    Every field may arrive from a ``{{…}}`` reference (a trigger-form value), which
    the variable resolver substitutes before the handler runs — a whole-string
    reference keeps the upstream type, so ``aspect_ratios`` arrives as a list.
    """

    model_config = ConfigDict(extra="forbid")
    #: Preset keys from the trigger form's multiselect (custom keys are accepted too).
    aspect_ratios: list[str] = Field(default_factory=list)
    #: Custom ``W:H`` ratios (2.5.0), e.g. from a text field: ``"5:7, 21:9"``. Merged
    #: into ``aspect_ratios`` after the presets, normalised and de-duplicated.
    custom_aspect_ratios: list[str] = Field(default_factory=list)
    framing: Framing = Field(default_factory=CenterCrop)
    resolution: Literal["720", "1080", "source"] = "1080"
    template: ReframeTemplate = Field(default_factory=ReframeTemplate)
    #: Output name prefix; the ratio key is appended (``social_9x16``).
    name_prefix: str = "social"
    #: 2.7.0: render a stored crop plan — ``{aspect_ratio, version}`` of its
    #: ``reframe.crop.<ratio>`` lane. The handler reads the lane and replaces the ratio
    #: list and framing with it before this block is validated, so a validated block
    #: never carries a reference it has not resolved. ``None`` / ``""`` / ``{}`` = unset.
    crop_plan_ref: dict[str, Any] | None = None

    @field_validator("crop_plan_ref", mode="before")
    @classmethod
    def _empty_ref_is_none(cls, v: Any) -> Any:
        return None if v in (None, "", {}) else v

    @field_validator("aspect_ratios", "custom_aspect_ratios", mode="before")
    @classmethod
    def _accept_strings(cls, v: Any) -> Any:
        # A select or text trigger field delivers one (possibly comma-separated) string.
        return parse_ratio_list(v)

    @field_validator("aspect_ratios", "custom_aspect_ratios")
    @classmethod
    def _canonical_ratios(cls, v: list[str], info: Any) -> list[str]:
        out: list[str] = []
        errors: list[str] = []
        for raw in v:
            try:
                out.append(normalize_ratio_key(str(raw)))
            except RatioError as exc:
                errors.append(str(exc))
        if errors:
            raise ValueError(f"reframe.{info.field_name}: " + "; ".join(errors))
        return list(dict.fromkeys(out))

    @model_validator(mode="after")
    def _merge_custom(self) -> ReframeBlock:
        merged = list(dict.fromkeys([*self.aspect_ratios, *self.custom_aspect_ratios]))
        if not merged:
            msg = "reframe needs at least one aspect ratio: pick a preset or enter a custom W:H"
            raise ValueError(msg)
        self.aspect_ratios = merged
        self.custom_aspect_ratios = []
        return self

    @field_validator("framing", mode="before")
    @classmethod
    def _coerce_framing(cls, v: Any) -> Any:
        return coerce_framing(v)

    @model_validator(mode="after")
    def _framing_fits_ratios(self) -> ReframeBlock:
        if self.framing.kind == "smart_crop":
            bad = [r for r in self.aspect_ratios if not smart_crop_allowed(r)]
            if bad:
                msg = (
                    f"framing 'smart_crop' supports vertical or square outputs only "
                    f"(width <= height); not {bad!r}. Use center_crop or letterbox for "
                    "landscape ratios."
                )
                raise ValueError(msg)
        if self.framing.kind == "crop_plan":
            plan: CropPlan = self.framing  # type: ignore[assignment]
            if plan.aspect_ratio is None and len(self.aspect_ratios) != 1:
                msg = (
                    "a crop_plan without aspect_ratio applies to exactly one selected "
                    "ratio; set crop_plan.aspect_ratio or select a single ratio"
                )
                raise ValueError(msg)
            if plan.aspect_ratio is not None and plan.aspect_ratio not in self.aspect_ratios:
                msg = (
                    f"crop_plan.aspect_ratio {plan.aspect_ratio!r} is not among the "
                    f"selected ratios {self.aspect_ratios!r}"
                )
                raise ValueError(msg)
        return self


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------


def _even(n: int) -> int:
    """Round down to an even number (H.264/H.265 4:2:0 need even dimensions)."""
    n = int(n)
    return n if n % 2 == 0 else n - 1


def target_size(
    ratio_key: str,
    resolution: str,
    *,
    source_width: int | None = None,
    source_height: int | None = None,
) -> tuple[int, int]:
    """Output ``(width, height)`` for a ratio at a resolution class.

    ``720`` and ``1080`` scale the catalog's 1080-class size by its short side.
    ``source`` returns the largest size of the target shape that fits inside the
    source frame without upscaling (falls back to the 1080-class size when the source
    dimensions are unknown).
    """
    spec = resolve_ratio(ratio_key)
    if resolution == "source" and source_width and source_height:
        # Largest W×H with W/H == ratio inside the source box.
        if Fraction(source_width, source_height) >= spec.ratio:
            height = source_height
            width = int(height * spec.ratio)
        else:
            width = source_width
            height = int(width / spec.ratio)
        return _even(width), _even(height)
    if resolution == "720":
        short = min(spec.width_1080, spec.height_1080)
        scale = Fraction(720, short)
        return _even(spec.width_1080 * scale), _even(spec.height_1080 * scale)
    return spec.width_1080, spec.height_1080


def crop_rectangle(
    source_width: int,
    source_height: int,
    ratio_key: str,
    anchor: str,
) -> dict[str, int]:
    """The MediaConvert ``Crop`` rectangle that gives ``ratio`` while keeping ``anchor``.

    The crop is the largest window of the target shape inside the source. ``left`` /
    ``right`` matter when the source is wider than the target (horizontal cut), ``top``
    / ``bottom`` when it is taller; the other axis is always full-size. All values are
    even, as MediaConvert requires.
    """
    spec = resolve_ratio(ratio_key)
    if source_width <= 0 or source_height <= 0:
        raise ValueError("source dimensions must be positive to compute a crop")
    if Fraction(source_width, source_height) >= spec.ratio:
        # Source is wider than target: crop horizontally.
        height = _even(source_height)
        width = _even(int(height * spec.ratio))
        y = 0
        if anchor == "left":
            x = 0
        elif anchor == "right":
            x = _even(source_width - width)
        else:
            x = _even((source_width - width) // 2)
    else:
        width = _even(source_width)
        height = _even(int(width / spec.ratio))
        x = 0
        if anchor == "top":
            y = 0
        elif anchor == "bottom":
            y = _even(source_height - height)
        else:
            y = _even((source_height - height) // 2)
    return {"X": max(0, x), "Y": max(0, y), "Width": width, "Height": height}


# ---------------------------------------------------------------------------
# Expansion
# ---------------------------------------------------------------------------


def box_fits_ratio(box: CropBox, ratio_key: str) -> bool:
    """Whether a crop box has the target shape, within even-rounding tolerance.

    A box of another shape would be padded by ``ScalingBehavior: DEFAULT`` into
    the output, which is not the crop the plan asked for.
    """
    target = resolve_ratio(ratio_key).ratio
    actual = Fraction(box.width, box.height)
    return abs(actual - target) <= Fraction(4, min(box.width, box.height))


def framing_for_ratio(framing: Any, ratio: str) -> Any:
    """The framing one expanded ratio gets.

    A ``crop_plan`` is drawn for ONE ratio (its ``aspect_ratio``, or the only
    selected one). Applying its box to a differently shaped output would cut a
    rectangle of the wrong shape, so every other ratio in the selection falls
    back to a centre crop.
    """
    if getattr(framing, "kind", "") == "crop_plan":
        plan: CropPlan = framing
        if plan.aspect_ratio is not None and plan.aspect_ratio != ratio:
            return CenterCrop()
    return framing


def expand_reframe(block: ReframeBlock) -> list[dict[str, Any]]:
    """One ``reframed_video`` output dict per selected ratio, in selection order."""
    outputs: list[dict[str, Any]] = []
    t = block.template
    for ratio in block.aspect_ratios:
        framing = framing_for_ratio(block.framing, ratio).model_dump()
        outputs.append(
            {
                "kind": "reframed_video",
                "name": f"{block.name_prefix}_{ratio}".replace(".", "_"),
                "aspect_ratio": ratio,
                "framing": framing,
                "resolution": block.resolution,
                "codec": t.codec,
                "rate_control": t.rate_control,
                "quality_level": t.quality_level,
                "max_bitrate_kbps": t.max_bitrate_kbps,
                "container": t.container,
                "audio_codec": t.audio_codec,
                "audio_bitrate_kbps": t.audio_bitrate_kbps,
                "audio_channels": t.audio_channels,
                "audio_sample_rate": t.audio_sample_rate,
            }
        )
    return outputs


# ---------------------------------------------------------------------------
# Multi-span plans (2.6.0)
# ---------------------------------------------------------------------------


def _frame_index(ms: int, rate: Fraction) -> int:
    """The frame that starts at or contains ``ms`` (nearest boundary, half up)."""
    exact = Fraction(ms) * rate / 1000
    return int(exact + Fraction(1, 2))


def plan_spans(
    plan: CropPlan,
    *,
    window_start_ms: int,
    window_end_ms: int | None,
    frame_rate: float,
) -> list[dict[str, Any]]:
    """The plan's spans inside the render window, snapped to whole frames.

    Every boundary (each box's ``t_ms`` and the window edges) becomes ONE frame index,
    and span ``i`` is frames ``[f_i, f_{i+1})``. Converting each span separately with
    ``clip_timecodes`` would put a frame in two spans whenever a boundary falls between
    frames; computing the boundaries once makes the spans tile the window exactly.

    ``window_end_ms`` ``None`` means "to the end of the file": the last span then has
    no ``end_frame`` and its input clip carries only a start time.

    Raises ``ValueError`` when the first box starts after the window does (nothing
    covers the opening frames) or when a span is shorter than one frame.
    """
    rate = Fraction(str(frame_rate))
    if rate <= 0:
        raise ValueError(f"crop plan frame rate must be positive, got {frame_rate!r}")
    if window_end_ms is not None and window_end_ms <= window_start_ms:
        raise ValueError(
            f"render window must end after it starts: {window_start_ms}–{window_end_ms} ms"
        )
    boxes = plan.boxes
    if boxes[0].t_ms > window_start_ms:
        msg = (
            f"the crop plan starts at {boxes[0].t_ms} ms, after the render starts at "
            f"{window_start_ms} ms; the first box must cover the start"
        )
        raise ValueError(msg)
    # Boxes active inside the window: the last one starting at or before the window
    # start, then every one that starts inside it.
    first = max(i for i, b in enumerate(boxes) if b.t_ms <= window_start_ms)
    active = [
        b
        for b in boxes[first:]
        if b is boxes[first] or window_end_ms is None or b.t_ms < window_end_ms
    ]
    starts = [window_start_ms] + [b.t_ms for b in active[1:]]
    start_frames = [_frame_index(t, rate) for t in starts]
    end_frame = _frame_index(window_end_ms, rate) if window_end_ms is not None else None
    bounds = [*start_frames[1:], end_frame]
    spans: list[dict[str, Any]] = []
    for box, f_start, f_end in zip(active, start_frames, bounds, strict=True):
        if f_end is not None and f_end <= f_start:
            msg = (
                f"the crop span starting at {box.t_ms} ms is shorter than one frame at "
                f"{frame_rate} fps; merge it with its neighbour"
            )
            raise ValueError(msg)
        spans.append(
            {
                "t_ms": box.t_ms,
                "start_frame": f_start,
                "end_frame": f_end,
                "crop": {"X": box.x, "Y": box.y, "Width": box.width, "Height": box.height},
            }
        )
    return spans
