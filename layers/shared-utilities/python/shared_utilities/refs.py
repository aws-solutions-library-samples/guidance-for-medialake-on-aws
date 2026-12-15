"""The platform reference: an asset, an entity, or an asset segment.

An **asset segment** is *which part of an asset*: an asset id plus an :class:`Extent` — a
time range, a time point, a page range or a region. It is an identity and carries no
metadata, no namespace, no block, no row id and no version; those are *provenance*
(:class:`Provenance`) and travel beside the reference, never inside it. The contract is
``contracts/events/common.defs.schema.json#/$defs/ref`` and the three implementations of it
(this module, ``frontend/src/shared/types/ref.ts`` and the node core mirror) are held
byte-identical by ``contracts/events/fixtures/ref-key.golden.json``.

Canonical key
-------------
:func:`ref_key` is the ONE string identity a reference has — the dedupe key in a bin, the
sort key of a collection item, the React key of a card. Two surfaces that select the same
part of the same asset must produce the same key, so the key is computed with **exact
rational arithmetic**, never floating point:

* a time is ``value / rate`` read as the EXACT decimal the JSON carried (``29.97`` is
  ``2997/100``, not ``30000/1001``), converted to **integer microseconds** with
  round-half-to-even on the exact rational;
* a range's end is ``start + duration`` summed as rationals *before* rounding, so an end
  can never land a microsecond off its own start-plus-duration;
* a region's coordinates are **integer millionths** of the content rect, same rounding.

Equality is exact. A search moment's boundaries depend on the search profile's merge
policy, so the same underlying moment selected under two profiles is two keys — stated,
not hidden.

Why ``Fraction(Decimal(repr(x)))``
----------------------------------
A JSON number arrives in Python as a ``float``. ``Fraction(float)`` would take its binary
expansion (``29.97`` → ``8438000648553717/281474976710656``); ``Fraction(Decimal(repr(x)))``
takes the shortest decimal that round-trips the float, which is the decimal the JSON author
wrote. JavaScript's ``Number#toString`` produces the same shortest round-trip decimal, so the
two languages read the same rational from the same JSON text.
"""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
from typing import Annotated, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    model_validator,
)

__all__ = [
    "AssetRef",
    "AssetSegmentRef",
    "EntityRef",
    "Extent",
    "MetadataSelection",
    "PageRangeExtent",
    "Provenance",
    "RationalTime",
    "Ref",
    "RefError",
    "RegionBox",
    "RegionExtent",
    "SubjectInput",
    "TimePointExtent",
    "TimeRange",
    "TimeRangeExtent",
    "owning_asset_id",
    "parse_ref",
    "parse_subject_input",
    "rational_to_microseconds",
    "ref_key",
    "serialize_extent_param",
    "time_range_microseconds",
]

MICROSECONDS_PER_SECOND = 1_000_000
#: Fixed-point scale for region coordinates (millionths of the content rect).
REGION_SCALE = 1_000_000

#: Width of a microsecond field in a key — 16 digits holds ~317 years.
_US_WIDTH = 16
#: Width of a page field — 6 digits holds 999,999 pages.
_PAGE_WIDTH = 6
#: Width of a region coordinate — 7 digits holds 0 … 1,000,000.
_REGION_WIDTH = 7

#: Keys a reference must NOT carry. Provenance is not identity: a ref that names a
#: namespace, block, row or version would make two references to one place unequal.
_FORBIDDEN_REF_KEYS = frozenset(
    {"namespace", "blockId", "block_id", "rowId", "row_id", "segmentId", "segment_id", "version"}
)


class RefError(ValueError):
    """A reference is malformed."""


def _exact(number: int | float | Decimal | Fraction) -> Fraction:
    """The exact rational a JSON number denotes (see module docstring)."""
    if isinstance(number, Fraction):
        return number
    if isinstance(number, bool):  # bool is an int subclass; refuse rather than read 1/0
        raise RefError("a time or coordinate cannot be a boolean")
    if isinstance(number, int):
        return Fraction(number)
    if isinstance(number, Decimal):
        return Fraction(number)
    if isinstance(number, float):
        if number != number or number in (float("inf"), float("-inf")):
            raise RefError("a time or coordinate must be finite")
        return Fraction(Decimal(repr(number)))
    raise RefError(f"not a number: {number!r}")


def _round_half_even(value: Fraction) -> int:
    """Python's :func:`round` on a Fraction is banker's rounding — spelled out for parity."""
    return round(value)


class _Strict(BaseModel):
    """Closed models: a ref is an identity, so an unknown key is a mistake, not a future."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=True)


#: A JSON number and nothing else — ``True`` is not ``1`` and ``"1"`` is not ``1`` here.
Number = StrictInt | StrictFloat


class RationalTime(_Strict):
    """OTIO RationalTime: ``value / rate`` seconds. ``rate`` must be positive."""

    value: Number
    rate: Number

    @model_validator(mode="after")
    def _positive_rate(self) -> RationalTime:
        if _exact(self.rate) <= 0:
            raise RefError("RationalTime.rate must be > 0")
        return self

    @property
    def seconds(self) -> Fraction:
        return _exact(self.value) / _exact(self.rate)


def rational_to_microseconds(time: RationalTime) -> int:
    """Exact microseconds, round-half-to-even."""
    return _round_half_even(time.seconds * MICROSECONDS_PER_SECOND)


class TimeRange(_Strict):
    """OTIO TimeRange with POSITIVE duration. An instant is a :class:`TimePointExtent`."""

    # OTIO spells it ``start_time``; the camelCase API around it also accepts ``startTime``.
    # Output keeps ``start_time``, so stored refs and ref keys do not change.
    start_time: RationalTime = Field(validation_alias=AliasChoices("start_time", "startTime"))
    duration: RationalTime

    @model_validator(mode="after")
    def _well_formed(self) -> TimeRange:
        if self.start_time.seconds < 0:
            raise RefError("TimeRange.start_time must be >= 0")
        if self.duration.seconds <= 0:
            raise RefError("TimeRange.duration must be > 0; express an instant as a time_point")
        return self


def time_range_microseconds(time_range: TimeRange) -> tuple[int, int]:
    """``(start_us, end_us)`` with the end summed as rationals before rounding."""
    start = time_range.start_time.seconds
    end = start + time_range.duration.seconds
    return (
        _round_half_even(start * MICROSECONDS_PER_SECOND),
        _round_half_even(end * MICROSECONDS_PER_SECOND),
    )


class RegionBox(_Strict):
    """Normalised 0-1 rectangle of the content rect (fractions, never pixels)."""

    x: Number
    y: Number
    width: Number
    height: Number

    @model_validator(mode="after")
    def _inside_unit_rect(self) -> RegionBox:
        x, y, w, h = (_exact(v) for v in (self.x, self.y, self.width, self.height))
        if not (0 <= x <= 1 and 0 <= y <= 1):
            raise RefError("RegionBox x and y must be within [0, 1]")
        if not (0 < w <= 1 and 0 < h <= 1):
            raise RefError("RegionBox width and height must be within (0, 1]")
        if x + w > 1 or y + h > 1:
            raise RefError("RegionBox must lie inside the content rect")
        return self


class TimeRangeExtent(_Strict):
    kind: Literal["time_range"]
    time_range: TimeRange = Field(alias="timeRange")


class TimePointExtent(_Strict):
    kind: Literal["time_point"]
    time: RationalTime

    @model_validator(mode="after")
    def _non_negative(self) -> TimePointExtent:
        if self.time.seconds < 0:
            raise RefError("time_point must be >= 0")
        return self


class PageRangeExtent(_Strict):
    kind: Literal["page_range"]
    page_start: int = Field(alias="pageStart", ge=1)
    page_end: int = Field(alias="pageEnd", ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> PageRangeExtent:
        if self.page_end < self.page_start:
            raise RefError("page_range.pageEnd must be >= pageStart")
        return self


class RegionExtent(_Strict):
    kind: Literal["region"]
    box: RegionBox
    frame_time: RationalTime | None = Field(default=None, alias="frameTime")

    @model_validator(mode="after")
    def _non_negative_frame(self) -> RegionExtent:
        if self.frame_time is not None and self.frame_time.seconds < 0:
            raise RefError("frameTime must be >= 0")
        return self


Extent = Annotated[
    TimeRangeExtent | TimePointExtent | PageRangeExtent | RegionExtent,
    Field(discriminator="kind"),
]


class AssetRef(_Strict):
    kind: Literal["asset"]
    asset_id: str = Field(alias="assetId", min_length=1)


class EntityRef(_Strict):
    kind: Literal["entity"]
    entity_id: str = Field(alias="entityId", min_length=1)


class AssetSegmentRef(_Strict):
    kind: Literal["asset_segment"]
    asset_id: str = Field(alias="assetId", min_length=1)
    extent: Extent


Ref = Annotated[AssetRef | EntityRef | AssetSegmentRef, Field(discriminator="kind")]


class _RefEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ref: Ref


def parse_ref(raw: object) -> AssetRef | EntityRef | AssetSegmentRef:
    """Parse and validate a reference from its wire form.

    Raises:
        RefError: unknown kind, missing or extra keys, a namespace/row/version smuggled
            onto the identity, or an extent that fails its semantic rule (zero-length
            range, page order, box outside the rect, negative time).
    """
    if not isinstance(raw, dict):
        raise RefError(f"a ref must be an object, got {type(raw).__name__}")
    smuggled = sorted(_FORBIDDEN_REF_KEYS & set(raw))
    if smuggled:
        raise RefError(
            f"a ref carries {', '.join(smuggled)} — provenance is not identity; "
            "put lane rows in `provenance` beside the ref"
        )
    try:
        return _RefEnvelope.model_validate({"ref": raw}).ref
    except RefError:
        raise
    except Exception as exc:  # pydantic.ValidationError, surfaced under one type
        raise RefError(str(exc)) from exc


def owning_asset_id(ref: AssetRef | EntityRef | AssetSegmentRef) -> str | None:
    """The asset a reference belongs to, or ``None`` for an entity."""
    return getattr(ref, "asset_id", None)


def _us(value: int) -> str:
    return f"{value:0{_US_WIDTH}d}"


def _region_coordinate(number: int | float) -> str:
    return f"{_round_half_even(_exact(number) * REGION_SCALE):0{_REGION_WIDTH}d}"


def ref_key(ref: AssetRef | EntityRef | AssetSegmentRef) -> str:
    """The canonical, sortable identity string. See the module docstring for the rules."""
    if isinstance(ref, AssetRef):
        return f"ASSET#{ref.asset_id}"
    if isinstance(ref, EntityRef):
        return f"ENTITY#{ref.entity_id}"
    extent = ref.extent
    prefix = f"ASEG#{ref.asset_id}"
    if isinstance(extent, TimeRangeExtent):
        start, end = time_range_microseconds(extent.time_range)
        return f"{prefix}#T#{_us(start)}#{_us(end)}"
    if isinstance(extent, TimePointExtent):
        return f"{prefix}#P#{_us(rational_to_microseconds(extent.time))}"
    if isinstance(extent, PageRangeExtent):
        return f"{prefix}#G#{extent.page_start:0{_PAGE_WIDTH}d}#{extent.page_end:0{_PAGE_WIDTH}d}"
    box = extent.box
    frame = _us(rational_to_microseconds(extent.frame_time)) if extent.frame_time else "-"
    return (
        f"{prefix}#R#{_region_coordinate(box.x)}#{_region_coordinate(box.y)}"
        f"#{_region_coordinate(box.width)}#{_region_coordinate(box.height)}#{frame}"
    )


# ---------------------------------------------------------------------------
# What travels beside a reference
# ---------------------------------------------------------------------------


class Provenance(_Strict):
    """One lane row an asset segment was lifted from. Informative, never identity."""

    namespace: str = Field(min_length=1)
    version: int = Field(ge=1)
    row_id: str = Field(alias="rowId", min_length=1)


class RepresentationPin(_Strict):
    """The source representation version a run was started for.

    Set by the producer that knows which version it announced (the connector's
    ``ObjectIngested``); a node resolving that representation reads this version, not
    whatever is current when the node runs, and derivatives record it as their source
    version.
    """

    representation_id: str = Field(alias="representationId", min_length=1)
    #: The opaque representation version id.
    version_id: str = Field(alias="versionId", min_length=1)


class MetadataSelection(_Strict):
    """Which blocks to carry (by namespace, a block's immutable id) and, when
    reproducibility matters, which versions. ``include`` defaults to ``"all"``.

    ``representation`` pins the source representation version the run is for."""

    include: Literal["all"] | list[str] = "all"
    versions: dict[str, int] | None = None
    representation: RepresentationPin | None = None

    @model_validator(mode="after")
    def _well_formed(self) -> MetadataSelection:
        if isinstance(self.include, list):
            if any(not ns for ns in self.include):
                raise RefError("metadata.include must name non-empty namespaces")
            if len(set(self.include)) != len(self.include):
                raise RefError("metadata.include must not repeat a namespace")
        if self.versions and any(v < 1 for v in self.versions.values()):
            raise RefError("metadata.versions must be >= 1")
        return self


class SubjectInput(_Strict):
    """A reference plus what crosses a domain boundary with it: identity, provenance
    and metadata selection, three separate fields.

    Refuses anything location-shaped: a subject names a thing, it never carries where
    the bytes are (the trigger envelope's rule, now a type)."""

    ref: Ref
    provenance: list[Provenance] = Field(default_factory=list)
    metadata: MetadataSelection | None = None


def parse_subject_input(raw: object) -> SubjectInput:
    if not isinstance(raw, dict):
        raise RefError(f"a subject must be an object, got {type(raw).__name__}")
    if "ref" in raw:
        parse_ref(raw["ref"])  # surfaces the smuggled-key rule with its own message
    try:
        return SubjectInput.model_validate(raw)
    except RefError:
        raise
    except Exception as exc:
        raise RefError(str(exc)) from exc


# ---------------------------------------------------------------------------
# URL form (``?seg=``) — mirrors frontend/src/shared/types/ref.ts
# ---------------------------------------------------------------------------


def _seconds_text(t: RationalTime) -> str:
    """Exact to the microsecond, then trimmed — never a float round trip."""
    us = rational_to_microseconds(t)
    whole, frac = divmod(us, 1_000_000)
    frac_text = f"{frac:06d}".rstrip("0")
    return f"{whole}.{frac_text}" if frac_text else f"{whole}"


def serialize_extent_param(
    extent: TimeRangeExtent | TimePointExtent | PageRangeExtent | RegionExtent,
) -> str:
    """The ``?seg=`` route parameter for an extent.

    ``t:<start>-<end>`` seconds, ``p:<at>``, ``g:<first>-<last>`` pages, or
    ``r:<x>,<y>,<w>,<h>[@<frame>]`` with coordinates in their canonical fixed-point
    form (millionths, the key's rounding) so a URL never carries a float's exponent
    spelling and a round trip lands on the same key. Byte-identical to the frontend's
    ``serializeExtentParam``.
    """
    if isinstance(extent, TimeRangeExtent):
        start_us, end_us = time_range_microseconds(extent.time_range)
        return (
            f"t:{_seconds_text(RationalTime(value=start_us, rate=1_000_000))}"
            f"-{_seconds_text(RationalTime(value=end_us, rate=1_000_000))}"
        )
    if isinstance(extent, TimePointExtent):
        return f"p:{_seconds_text(extent.time)}"
    if isinstance(extent, PageRangeExtent):
        return f"g:{extent.page_start}-{extent.page_end}"

    def coord(number: int | float) -> str:
        millionths = _round_half_even(_exact(number) * REGION_SCALE)
        whole, frac = divmod(millionths, 1_000_000)
        frac_text = f"{frac:06d}".rstrip("0")
        return f"{whole}.{frac_text}" if frac_text else f"{whole}"

    box = extent.box
    w, h = coord(box.width), coord(box.height)
    if w == "0" or h == "0":
        # Thinner than a millionth of the content rect: the canonical key already
        # records it as size 0, and a URL cannot name a region nothing can see.
        raise RefError("a region thinner than one millionth of the frame has no URL form")
    frame = f"@{_seconds_text(extent.frame_time)}" if extent.frame_time is not None else ""
    return f"r:{coord(box.x)},{coord(box.y)},{w},{h}{frame}"
