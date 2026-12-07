"""The platform reference, node-side.

An asset segment is *which part of an asset*: an asset id plus an extent (time range, time
point, page range, region). It carries no namespace, block, row id or version — those are
provenance and travel beside it.

This is the node-side twin of ``shared_utilities.refs`` — **duplicated rather than imported**,
for the same reason as ``service_urls``: node Lambdas are provisioned at runtime and are not
guaranteed to carry the shared-utilities layer, and container nodes carry no layer at all.
It is therefore stdlib-only (no Pydantic) and holds exactly the same contract:
``contracts/events/common.defs.schema.json#/$defs/ref``. Parity is asserted by
``contracts/events/fixtures/ref-key.golden.json`` from both sides, and
``layers/tests`` compares the two implementations' output on the same vectors.

The canonical-key rules (exact decimal reading of JSON numbers, integer microseconds with
round-half-to-even, end summed as rationals before rounding, region coordinates in integer
millionths) are documented once, in ``shared_utilities.refs``; this module implements them,
it does not restate them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from typing import Any, Literal

__all__ = [
    "AssetRef",
    "AssetSegmentRef",
    "EntityRef",
    "MetadataSelection",
    "PageRangeExtent",
    "Provenance",
    "RationalTime",
    "Ref",
    "RefError",
    "RegionBox",
    "RegionExtent",
    "RepresentationPin",
    "SubjectInput",
    "TimePointExtent",
    "TimeRange",
    "TimeRangeExtent",
    "owning_asset_id",
    "parse_ref",
    "parse_subject_input",
    "ref_key",
]

_US = 1_000_000
_REGION_SCALE = 1_000_000
_FORBIDDEN_REF_KEYS = frozenset(
    {"namespace", "blockId", "block_id", "rowId", "row_id", "segmentId", "segment_id", "version"}
)


class RefError(ValueError):
    """A reference is malformed."""


def _exact(number: Any, what: str) -> Fraction:
    if isinstance(number, bool) or not isinstance(number, int | float):
        raise RefError(f"{what} must be a number")
    if isinstance(number, float):
        if number != number or number in (float("inf"), float("-inf")):
            raise RefError(f"{what} must be finite")
        return Fraction(Decimal(repr(number)))
    return Fraction(number)


def _only_keys(obj: dict[str, Any], allowed: set[str], what: str) -> None:
    extra = sorted(set(obj) - allowed)
    if extra:
        raise RefError(f"{what} has unexpected keys: {', '.join(extra)}")


def _require(obj: dict[str, Any], key: str, what: str) -> Any:
    if key not in obj:
        raise RefError(f"{what} is missing {key!r}")
    return obj[key]


def _non_empty_str(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise RefError(f"{what} must be a non-empty string")
    return value


@dataclass(frozen=True)
class RationalTime:
    value: int | float
    rate: int | float

    def __post_init__(self) -> None:
        if _exact(self.rate, "RationalTime.rate") <= 0:
            raise RefError("RationalTime.rate must be > 0")
        _exact(self.value, "RationalTime.value")

    @property
    def seconds(self) -> Fraction:
        return _exact(self.value, "value") / _exact(self.rate, "rate")

    @property
    def microseconds(self) -> int:
        return round(self.seconds * _US)

    @classmethod
    def parse(cls, raw: Any, what: str) -> RationalTime:
        if not isinstance(raw, dict):
            raise RefError(f"{what} must be an object")
        _only_keys(raw, {"value", "rate"}, what)
        return cls(_require(raw, "value", what), _require(raw, "rate", what))


@dataclass(frozen=True)
class TimeRange:
    start_time: RationalTime
    duration: RationalTime

    def __post_init__(self) -> None:
        if self.start_time.seconds < 0:
            raise RefError("TimeRange.start_time must be >= 0")
        if self.duration.seconds <= 0:
            raise RefError("TimeRange.duration must be > 0; express an instant as a time_point")

    @property
    def microseconds(self) -> tuple[int, int]:
        start = self.start_time.seconds
        return round(start * _US), round((start + self.duration.seconds) * _US)

    @classmethod
    def parse(cls, raw: Any) -> TimeRange:
        if not isinstance(raw, dict):
            raise RefError("timeRange must be an object")
        _only_keys(raw, {"start_time", "duration"}, "timeRange")
        return cls(
            RationalTime.parse(_require(raw, "start_time", "timeRange"), "start_time"),
            RationalTime.parse(_require(raw, "duration", "timeRange"), "duration"),
        )


@dataclass(frozen=True)
class RegionBox:
    x: int | float
    y: int | float
    width: int | float
    height: int | float

    def __post_init__(self) -> None:
        x, y, w, h = (
            _exact(v, n)
            for v, n in ((self.x, "x"), (self.y, "y"), (self.width, "w"), (self.height, "h"))
        )
        if not (0 <= x <= 1 and 0 <= y <= 1):
            raise RefError("RegionBox x and y must be within [0, 1]")
        if not (0 < w <= 1 and 0 < h <= 1):
            raise RefError("RegionBox width and height must be within (0, 1]")
        if x + w > 1 or y + h > 1:
            raise RefError("RegionBox must lie inside the content rect")

    @classmethod
    def parse(cls, raw: Any) -> RegionBox:
        if not isinstance(raw, dict):
            raise RefError("box must be an object")
        _only_keys(raw, {"x", "y", "width", "height"}, "box")
        return cls(*(_require(raw, k, "box") for k in ("x", "y", "width", "height")))


@dataclass(frozen=True)
class TimeRangeExtent:
    time_range: TimeRange
    kind: Literal["time_range"] = "time_range"


@dataclass(frozen=True)
class TimePointExtent:
    time: RationalTime
    kind: Literal["time_point"] = "time_point"

    def __post_init__(self) -> None:
        if self.time.seconds < 0:
            raise RefError("time_point must be >= 0")


@dataclass(frozen=True)
class PageRangeExtent:
    page_start: int
    page_end: int
    kind: Literal["page_range"] = "page_range"

    def __post_init__(self) -> None:
        for name, value in (("pageStart", self.page_start), ("pageEnd", self.page_end)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise RefError(f"page_range.{name} must be an integer >= 1")
        if self.page_end < self.page_start:
            raise RefError("page_range.pageEnd must be >= pageStart")


@dataclass(frozen=True)
class RegionExtent:
    box: RegionBox
    frame_time: RationalTime | None = None
    kind: Literal["region"] = "region"

    def __post_init__(self) -> None:
        if self.frame_time is not None and self.frame_time.seconds < 0:
            raise RefError("frameTime must be >= 0")


Extent = TimeRangeExtent | TimePointExtent | PageRangeExtent | RegionExtent


def _parse_extent(raw: Any) -> Extent:
    if not isinstance(raw, dict):
        raise RefError("extent must be an object")
    kind = raw.get("kind")
    if kind == "time_range":
        _only_keys(raw, {"kind", "timeRange"}, "time_range extent")
        return TimeRangeExtent(TimeRange.parse(_require(raw, "timeRange", "time_range extent")))
    if kind == "time_point":
        _only_keys(raw, {"kind", "time"}, "time_point extent")
        return TimePointExtent(
            RationalTime.parse(_require(raw, "time", "time_point extent"), "time")
        )
    if kind == "page_range":
        _only_keys(raw, {"kind", "pageStart", "pageEnd"}, "page_range extent")
        return PageRangeExtent(
            _require(raw, "pageStart", "page_range extent"),
            _require(raw, "pageEnd", "page_range extent"),
        )
    if kind == "region":
        _only_keys(raw, {"kind", "box", "frameTime"}, "region extent")
        frame = raw.get("frameTime")
        return RegionExtent(
            RegionBox.parse(_require(raw, "box", "region extent")),
            RationalTime.parse(frame, "frameTime") if frame is not None else None,
        )
    raise RefError(f"unknown extent kind {kind!r}")


@dataclass(frozen=True)
class AssetRef:
    asset_id: str
    kind: Literal["asset"] = "asset"


@dataclass(frozen=True)
class EntityRef:
    entity_id: str
    kind: Literal["entity"] = "entity"


@dataclass(frozen=True)
class AssetSegmentRef:
    asset_id: str
    extent: Extent
    kind: Literal["asset_segment"] = "asset_segment"


Ref = AssetRef | EntityRef | AssetSegmentRef


def parse_ref(raw: Any) -> Ref:
    """Parse and validate a reference from its wire form; raises :class:`RefError`."""
    if not isinstance(raw, dict):
        raise RefError(f"a ref must be an object, got {type(raw).__name__}")
    smuggled = sorted(_FORBIDDEN_REF_KEYS & set(raw))
    if smuggled:
        raise RefError(
            f"a ref carries {', '.join(smuggled)} — provenance is not identity; "
            "put lane rows in `provenance` beside the ref"
        )
    kind = raw.get("kind")
    if kind == "asset":
        _only_keys(raw, {"kind", "assetId"}, "asset ref")
        return AssetRef(_non_empty_str(_require(raw, "assetId", "asset ref"), "assetId"))
    if kind == "entity":
        _only_keys(raw, {"kind", "entityId"}, "entity ref")
        return EntityRef(_non_empty_str(_require(raw, "entityId", "entity ref"), "entityId"))
    if kind == "asset_segment":
        _only_keys(raw, {"kind", "assetId", "extent"}, "asset_segment ref")
        return AssetSegmentRef(
            _non_empty_str(_require(raw, "assetId", "asset_segment ref"), "assetId"),
            _parse_extent(_require(raw, "extent", "asset_segment ref")),
        )
    raise RefError(f"unknown ref kind {kind!r}")


def owning_asset_id(ref: Ref) -> str | None:
    return getattr(ref, "asset_id", None)


def _us(value: int) -> str:
    return f"{value:016d}"


def _coord(number: int | float) -> str:
    return f"{round(_exact(number, 'coordinate') * _REGION_SCALE):07d}"


def ref_key(ref: Ref) -> str:
    """The canonical identity string; byte-identical to ``shared_utilities.refs.ref_key``."""
    if isinstance(ref, AssetRef):
        return f"ASSET#{ref.asset_id}"
    if isinstance(ref, EntityRef):
        return f"ENTITY#{ref.entity_id}"
    prefix = f"ASEG#{ref.asset_id}"
    extent = ref.extent
    if isinstance(extent, TimeRangeExtent):
        start, end = extent.time_range.microseconds
        return f"{prefix}#T#{_us(start)}#{_us(end)}"
    if isinstance(extent, TimePointExtent):
        return f"{prefix}#P#{_us(extent.time.microseconds)}"
    if isinstance(extent, PageRangeExtent):
        return f"{prefix}#G#{extent.page_start:06d}#{extent.page_end:06d}"
    box = extent.box
    frame = _us(extent.frame_time.microseconds) if extent.frame_time else "-"
    return f"{prefix}#R#{_coord(box.x)}#{_coord(box.y)}#{_coord(box.width)}#{_coord(box.height)}#{frame}"


@dataclass(frozen=True)
class Provenance:
    namespace: str
    version: int
    row_id: str

    @classmethod
    def parse(cls, raw: Any) -> Provenance:
        if not isinstance(raw, dict):
            raise RefError("provenance entry must be an object")
        _only_keys(raw, {"namespace", "version", "rowId"}, "provenance")
        version = _require(raw, "version", "provenance")
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise RefError("provenance.version must be an integer >= 1")
        return cls(
            _non_empty_str(_require(raw, "namespace", "provenance"), "provenance.namespace"),
            version,
            _non_empty_str(_require(raw, "rowId", "provenance"), "provenance.rowId"),
        )


@dataclass(frozen=True)
class RepresentationPin:
    """The source representation version a run was started for."""

    representation_id: str
    version_id: str

    @classmethod
    def parse(cls, raw: Any) -> RepresentationPin:
        if not isinstance(raw, dict):
            raise RefError("metadata.representation must be an object")
        _only_keys(raw, {"representationId", "versionId"}, "metadata.representation")
        rep = _require(raw, "representationId", "metadata.representation")
        ver = _require(raw, "versionId", "metadata.representation")
        if not isinstance(rep, str) or not rep or not isinstance(ver, str) or not ver:
            raise RefError("metadata.representation needs a representationId and a versionId")
        return cls(rep, ver)


@dataclass(frozen=True)
class MetadataSelection:
    include: Literal["all"] | tuple[str, ...] = "all"
    versions: dict[str, int] = field(default_factory=dict)
    representation: RepresentationPin | None = None

    @classmethod
    def parse(cls, raw: Any) -> MetadataSelection:
        if not isinstance(raw, dict):
            raise RefError("metadata must be an object")
        _only_keys(raw, {"include", "versions", "representation"}, "metadata")
        include: Literal["all"] | tuple[str, ...] = "all"
        if "include" in raw and raw["include"] != "all":
            items = raw["include"]
            if not isinstance(items, list) or any(not isinstance(i, str) or not i for i in items):
                raise RefError("metadata.include must be 'all' or a list of namespaces")
            if len(set(items)) != len(items):
                raise RefError("metadata.include must not repeat a namespace")
            include = tuple(items)
        versions: dict[str, int] = {}
        if raw.get("versions") is not None:
            if not isinstance(raw["versions"], dict):
                raise RefError("metadata.versions must be an object")
            for ns, v in raw["versions"].items():
                if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                    raise RefError(f"metadata.versions[{ns!r}] must be an integer >= 1")
                versions[ns] = v
        pin = raw.get("representation")
        return cls(include, versions, RepresentationPin.parse(pin) if pin is not None else None)


@dataclass(frozen=True)
class SubjectInput:
    ref: Ref
    provenance: tuple[Provenance, ...] = ()
    metadata: MetadataSelection | None = None


def parse_subject_input(raw: Any) -> SubjectInput:
    if not isinstance(raw, dict):
        raise RefError(f"a subject must be an object, got {type(raw).__name__}")
    _only_keys(raw, {"ref", "provenance", "metadata"}, "subject")
    ref = parse_ref(_require(raw, "ref", "subject"))
    prov = raw.get("provenance") or []
    if not isinstance(prov, list):
        raise RefError("subject.provenance must be a list")
    meta = raw.get("metadata")
    return SubjectInput(
        ref,
        tuple(Provenance.parse(p) for p in prov),
        MetadataSelection.parse(meta) if meta is not None else None,
    )
