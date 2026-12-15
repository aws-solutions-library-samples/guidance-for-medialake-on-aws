"""Normalized, transport-independent TAMS models."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from urllib.parse import urlsplit
from uuid import UUID

type TamsTagValue = str | tuple[str, ...]

_TIMESTAMP_PATTERN = r"-?(?:0|[1-9][0-9]*):(?:0|[1-9][0-9]{0,8})"
_TIME_RANGE_PATTERN = re.compile(
    rf"^(?P<opening>[\[(])?(?P<start>{_TIMESTAMP_PATTERN})?"
    rf"(?P<separator>_)?(?P<end>{_TIMESTAMP_PATTERN})?(?P<closing>[\])])?$"
)


def _resource_id(value: str) -> str:
    try:
        return str(UUID(value))
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"invalid TAMS resource id: {value!r}") from exc


def _resource_ids(values: tuple[str, ...] | None) -> tuple[str, ...] | None:
    if values is None:
        return None
    return tuple(_resource_id(value) for value in values)


def _aware(value: datetime | None, field_name: str) -> datetime | None:
    if value is not None and value.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return value


def _tags(values: Mapping[str, str | list[str] | tuple[str, ...]]) -> Mapping[str, TamsTagValue]:
    # Tags normalize to a read-only mapping, which is not hashable. Every model that
    # carries tags declares the field ``hash=False`` so frozen instances stay usable in
    # sets and dict keys while tags still take part in equality.
    normalized: dict[str, TamsTagValue] = {}
    for key, value in values.items():
        if not key:
            raise ValueError("tag names cannot be empty")
        normalized[key] = tuple(value) if isinstance(value, (list, tuple)) else value
    return MappingProxyType(normalized)


def _collection_members(
    members: tuple[Mapping[str, str], ...],
    field_name: str,
) -> tuple[Mapping[str, str], ...]:
    """Normalize a read-side ``*_collection`` list into immutable ``id``/``role`` members.

    Shared by ``TamsSource.source_collection`` and ``TamsFlow.flow_collection`` so one
    topology is described the same way whichever end of the graph it is read from.

    ``role`` is OPTIONAL here, unlike the write model: the store is not obliged to
    label a member it returns, and a missing label is a member to classify from its
    Flow's essence metadata rather than a reply to reject. A member with no ``id``,
    a non-object member, or a DUPLICATE id is malformed and raises — a collection
    that names the same child twice cannot say what the topology is, and silently
    de-duplicating it would hide exactly the contradiction the caller must fail on.
    """
    normalized: list[Mapping[str, str]] = []
    for member in members:
        if not isinstance(member, Mapping):
            raise ValueError(f"{field_name} members must be objects")
        entry = {"id": _resource_id(member.get("id", ""))}
        role = member.get("role")
        if role is not None:
            entry["role"] = str(role)
        normalized.append(MappingProxyType(entry))
    if len({member["id"] for member in normalized}) != len(normalized):
        raise ValueError(f"{field_name} member ids must be unique")
    return tuple(normalized)


@dataclass(frozen=True, slots=True, order=True)
class TamsTimestamp:
    """Signed nanosecond position on a TAMS timeline."""

    total_nanoseconds: int

    @classmethod
    def from_parts(cls, seconds: int, nanoseconds: int = 0) -> TamsTimestamp:
        """Build a timestamp, applying a negative seconds sign to both parts."""
        if not 0 <= nanoseconds < 1_000_000_000:
            raise ValueError("nanoseconds must be between 0 and 999999999")
        sign = -1 if seconds < 0 else 1
        return cls(seconds * 1_000_000_000 + sign * nanoseconds)

    @classmethod
    def parse(cls, value: str) -> TamsTimestamp:
        """Parse the TAMS ``seconds:nanoseconds`` representation."""
        try:
            seconds_text, nanoseconds_text = value.split(":", maxsplit=1)
            if (
                not nanoseconds_text.isdigit()
                or len(nanoseconds_text) > 9
                or (len(nanoseconds_text) > 1 and nanoseconds_text.startswith("0"))
            ):
                raise ValueError
            seconds = int(seconds_text)
            if str(seconds) != seconds_text and not (seconds == 0 and seconds_text in {"-0", "0"}):
                raise ValueError
            nanoseconds = int(nanoseconds_text)
            sign = -1 if seconds_text.startswith("-") else 1
            return cls(seconds * 1_000_000_000 + sign * nanoseconds)
        except (AttributeError, ValueError) as exc:
            raise ValueError(f"invalid TAMS timestamp: {value!r}") from exc

    def __str__(self) -> str:
        sign = "-" if self.total_nanoseconds < 0 else ""
        seconds, nanoseconds = divmod(abs(self.total_nanoseconds), 1_000_000_000)
        return f"{sign}{seconds}:{nanoseconds}"


@dataclass(frozen=True, slots=True)
class TamsTimeRange:
    """A complete TAMS TimeRange with explicit inclusivity."""

    start: TamsTimestamp | None
    end: TamsTimestamp | None
    include_start: bool = True
    include_end: bool = False
    empty: bool = False

    def __post_init__(self) -> None:
        if self.empty:
            if self.start is not None or self.end is not None:
                raise ValueError("empty TAMS time range cannot have bounds")
            object.__setattr__(self, "include_start", False)
            object.__setattr__(self, "include_end", False)
            return

        if (
            self.start is not None
            and self.end is not None
            and (
                self.start > self.end
                or (self.start == self.end and not (self.include_start and self.include_end))
            )
        ):
            object.__setattr__(self, "start", None)
            object.__setattr__(self, "end", None)
            object.__setattr__(self, "include_start", False)
            object.__setattr__(self, "include_end", False)
            object.__setattr__(self, "empty", True)
            return

        object.__setattr__(
            self,
            "include_start",
            self.start is not None and self.include_start,
        )
        object.__setattr__(
            self,
            "include_end",
            self.end is not None and self.include_end,
        )

    @classmethod
    def parse(cls, value: str) -> TamsTimeRange:
        """Parse and canonicalize every TimeRange form defined by TAMS."""
        match = _TIME_RANGE_PATTERN.fullmatch(value) if isinstance(value, str) else None
        if match is None or not value:
            raise ValueError(f"invalid TAMS time range: {value!r}")

        opening = match.group("opening")
        start = match.group("start")
        separator = match.group("separator")
        end = match.group("end")
        closing = match.group("closing")
        if separator is None:
            valid = (start is not None and opening != "(" and closing != ")") or (
                start is None and (opening, closing) == ("(", ")")
            )
        elif start is None and end is None:
            valid = opening is None and closing is None
        else:
            valid = True
        if not valid:
            raise ValueError(f"invalid TAMS time range: {value!r}")

        if separator is None:
            if start is None:
                return cls.never()
            timestamp = TamsTimestamp.parse(start)
            return cls(
                start=timestamp,
                end=timestamp,
                include_start=True,
                include_end=True,
            )
        return cls(
            start=TamsTimestamp.parse(start) if start is not None else None,
            end=TamsTimestamp.parse(end) if end is not None else None,
            include_start=start is not None and opening != "(",
            include_end=end is not None and closing != ")",
        )

    @classmethod
    def from_start(
        cls,
        start: TamsTimestamp,
        *,
        inclusive: bool = True,
    ) -> TamsTimeRange:
        """Build a range from one position to the end of the timeline."""
        return cls(
            start=start,
            end=None,
            include_start=inclusive,
            include_end=False,
        )

    @classmethod
    def eternity(cls) -> TamsTimeRange:
        """Return the unbounded range covering the entire timeline."""
        return cls(start=None, end=None, include_start=False, include_end=False)

    @classmethod
    def never(cls) -> TamsTimeRange:
        """Return the empty range."""
        return cls(start=None, end=None, empty=True)

    @property
    def bounded(self) -> bool:
        """Return whether both range bounds are present."""
        return self.start is not None and self.end is not None

    @property
    def instantaneous(self) -> bool:
        """Return whether the range contains exactly one timestamp."""
        return (
            not self.empty
            and self.start is not None
            and self.start == self.end
            and self.include_start
            and self.include_end
        )

    def validate_segment(self, field_name: str = "timerange") -> None:
        """Require the narrower TimeRange shape defined for Flow Segments."""
        if self.empty or not self.bounded:
            raise ValueError(f"Flow Segment {field_name} must be bounded and non-empty")
        if not self.include_start:
            raise ValueError(f"Flow Segment {field_name} start must be inclusive")

    def overlaps(self, other: TamsTimeRange) -> bool:
        """Return whether two ranges share at least one nanosecond position."""
        if self.empty or other.empty:
            return False
        if self.end is not None and other.start is not None:
            if self.end < other.start:
                return False
            if self.end == other.start and not (self.include_end and other.include_start):
                return False
        if other.end is not None and self.start is not None:
            if other.end < self.start:
                return False
            if other.end == self.start and not (other.include_end and self.include_start):
                return False
        return True

    def __str__(self) -> str:
        if self.empty:
            return "()"
        if self.instantaneous:
            return f"[{self.start}]"
        opening = "[" if self.include_start else "("
        closing = "]" if self.include_end else ")"
        start = f"{opening}{self.start}" if self.start is not None else ""
        end = f"{self.end}{closing}" if self.end is not None else ""
        return f"{start}_{end}"


@dataclass(frozen=True, slots=True)
class TamsSource:
    """Source fields shared by all client consumers.

    ``collected_by`` points UP to the collection Source that groups this one;
    ``source_collection`` points DOWN to the per-essence Sources it groups. A split
    topology is only trustworthy when both directions agree, so the durable multi
    Source's ``source_collection`` is what a child Flow's ``source_id`` is checked
    against before that child is treated as part of this asset.
    """

    id: str
    format: str
    label: str | None = None
    description: str | None = None
    collected_by: tuple[str, ...] = ()
    source_collection: tuple[Mapping[str, str], ...] = field(
        default_factory=tuple,
        hash=False,
    )
    tags: Mapping[str, TamsTagValue] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _resource_id(self.id))
        object.__setattr__(
            self,
            "collected_by",
            tuple(_resource_id(value) for value in self.collected_by),
        )
        object.__setattr__(
            self,
            "source_collection",
            _collection_members(self.source_collection, "source_collection"),
        )
        object.__setattr__(self, "tags", _tags(self.tags))
        if not self.format:
            raise ValueError("format cannot be empty")

    @property
    def collected_source_ids(self) -> frozenset[str]:
        """The per-essence Source ids this Source declares it collects."""
        return frozenset(member["id"] for member in self.source_collection)


@dataclass(frozen=True, slots=True)
class TamsFlow:
    """Flow fields needed for resolution and media access.

    ``collected_by`` points UP to the parent multi Flow; ``flow_collection`` points
    DOWN to the children that parent groups. A split topology needs both directions:
    the store returns each essence Flow under its OWN per-essence Source, so a caller
    holding one essence Flow can only reach its sibling by climbing to the parent and
    reading the collection back down. Both are returned by ``GET /flows``, so
    populating them costs no extra request.
    """

    id: str
    source_id: str
    format: str
    label: str | None = None
    codec: str | None = None
    container: str | None = None
    essence_parameters: Mapping[str, object] = field(default_factory=dict, hash=False)
    created: datetime | None = None
    segments_updated: datetime | None = None
    collected_by: tuple[str, ...] = ()
    flow_collection: tuple[Mapping[str, str], ...] = field(
        default_factory=tuple,
        hash=False,
    )
    tags: Mapping[str, TamsTagValue] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _resource_id(self.id))
        object.__setattr__(self, "source_id", _resource_id(self.source_id))
        object.__setattr__(self, "created", _aware(self.created, "created"))
        object.__setattr__(
            self,
            "segments_updated",
            _aware(self.segments_updated, "segments_updated"),
        )
        object.__setattr__(
            self,
            "collected_by",
            tuple(_resource_id(value) for value in self.collected_by),
        )
        object.__setattr__(
            self,
            "flow_collection",
            _collection_members(self.flow_collection, "flow_collection"),
        )
        object.__setattr__(
            self,
            "essence_parameters",
            MappingProxyType(dict(self.essence_parameters)),
        )
        object.__setattr__(self, "tags", _tags(self.tags))
        if not self.format:
            raise ValueError("format cannot be empty")

    @property
    def collected_flow_ids(self) -> tuple[str, ...]:
        """The child Flow ids this Flow declares it collects, in declared order."""
        return tuple(member["id"] for member in self.flow_collection)

    def declared_role(self, flow_id: str) -> str | None:
        """The role this Flow's collection declares for one child, when it labels it."""
        for member in self.flow_collection:
            if member["id"] == flow_id:
                return member.get("role")
        return None


@dataclass(frozen=True, slots=True)
class TamsFlowDefinition:
    """One Flow as ``GET /flows/{id}`` returns it.

    Carries what the list shape does not: the declared ``segment_duration`` and the bit
    rates (TAMS states both rates in units of 1000 bits per second), plus the
    service-managed ``collected_by`` and ``segments_updated`` so a collection member
    read by id keeps its edge up to the parent and its generation evidence.
    """

    id: str
    source_id: str
    format: str
    label: str | None = None
    description: str | None = None
    generation: int | None = None
    codec: str | None = None
    container: str | None = None
    essence_parameters: Mapping[str, object] = field(
        default_factory=dict,
        hash=False,
    )
    tags: Mapping[str, TamsTagValue] = field(default_factory=dict, hash=False)
    avg_bit_rate: int | None = None
    max_bit_rate: int | None = None
    segment_duration: Mapping[str, int] | None = field(default=None, hash=False)
    flow_collection: tuple[Mapping[str, str], ...] = field(
        default_factory=tuple,
        hash=False,
    )
    collected_by: tuple[str, ...] = ()
    segments_updated: datetime | None = None
    #: Store-managed facts the renditions snapshot shows (``tams.flow/1``).
    read_only: bool | None = None
    status: str | None = None
    metadata_version: str | None = None
    created: datetime | None = None
    metadata_updated: datetime | None = None
    #: Only on a by-id read with ``include_timerange=true``; ``GET /flows`` never carries it.
    timerange: TamsTimeRange | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _resource_id(self.id))
        object.__setattr__(self, "source_id", _resource_id(self.source_id))
        object.__setattr__(self, "tags", _tags(self.tags))
        object.__setattr__(
            self,
            "collected_by",
            tuple(_resource_id(value) for value in self.collected_by),
        )
        object.__setattr__(
            self,
            "segments_updated",
            _aware(self.segments_updated, "segments_updated"),
        )
        object.__setattr__(self, "created", _aware(self.created, "created"))
        object.__setattr__(
            self, "metadata_updated", _aware(self.metadata_updated, "metadata_updated")
        )
        object.__setattr__(
            self,
            "essence_parameters",
            MappingProxyType(dict(self.essence_parameters)),
        )
        if self.segment_duration is not None:
            object.__setattr__(
                self,
                "segment_duration",
                MappingProxyType(dict(self.segment_duration)),
            )
        object.__setattr__(
            self,
            "flow_collection",
            _collection_members(self.flow_collection, "flow_collection"),
        )
        if not self.format:
            raise ValueError("format cannot be empty")
        if self.generation is not None and self.generation < 0:
            raise ValueError("generation cannot be negative")
        for value in (self.avg_bit_rate, self.max_bit_rate):
            if value is not None and value < 0:
                raise ValueError("Flow bit rates cannot be negative")

    @property
    def collected_flow_ids(self) -> tuple[str, ...]:
        """The child Flow ids this Flow declares it collects, in declared order."""
        return tuple(member["id"] for member in self.flow_collection)


@dataclass(frozen=True, slots=True)
class TamsSegment:
    """One Flow Segment with transport URL selection already resolved."""

    flow_id: str
    object_id: str
    timerange: TamsTimeRange
    media_url: str = field(repr=False)
    init_media_url: str | None = field(default=None, repr=False)
    ts_offset: TamsTimestamp = field(default_factory=lambda: TamsTimestamp(0))
    object_timerange: TamsTimeRange | None = None
    last_duration: TamsTimestamp | None = None
    key_frame_count: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "flow_id", _resource_id(self.flow_id))
        self.timerange.validate_segment()
        if self.object_timerange is not None:
            self.object_timerange.validate_segment("object_timerange")
        if not self.object_id:
            raise ValueError("object_id cannot be empty")
        if not self.media_url:
            raise ValueError("media_url cannot be empty")
        if self.init_media_url == "":
            raise ValueError("init_media_url cannot be empty")
        if self.last_duration is not None and self.last_duration.total_nanoseconds < 0:
            raise ValueError("last_duration cannot be negative")
        if self.key_frame_count is not None and self.key_frame_count < 0:
            raise ValueError("key_frame_count cannot be negative")


@dataclass(frozen=True, slots=True)
class TamsSourcePage:
    """One page of ``GET /sources``; ``next_page`` is the store's opaque paging key."""

    items: tuple[TamsSource, ...]
    next_page: str | None = None


@dataclass(frozen=True, slots=True)
class TamsServiceInfo:
    """What ``GET /service`` says about the store: its API version and service type."""

    api_version: str
    type: str | None = None


@dataclass(frozen=True, slots=True)
class TamsSegmentRef:
    """One Flow Segment as a by-reference copy reads and posts it: ids and timing only.

    Read with ``accept_get_urls=`` (empty), so it never carries a URL, and posted
    without ``get_urls`` or ``object_timerange``: a store that reuses an existing
    object refuses both (the object is already stored, and its stored timerange is
    the store's to fill).
    """

    object_id: str
    timerange: TamsTimeRange
    ts_offset: TamsTimestamp | None = None
    last_duration: TamsTimestamp | None = None
    key_frame_count: int | None = None
    sample_offset: int | None = None
    sample_count: int | None = None

    def __post_init__(self) -> None:
        if not self.object_id:
            raise ValueError("object_id cannot be empty")
        self.timerange.validate_segment()
        for name in ("key_frame_count", "sample_offset", "sample_count"):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} cannot be negative")

    def to_json(self) -> dict[str, object]:
        """The segment's POST body: never ``get_urls`` and never ``object_timerange``."""
        body: dict[str, object] = {"object_id": self.object_id, "timerange": str(self.timerange)}
        if self.ts_offset is not None:
            body["ts_offset"] = str(self.ts_offset)
        if self.last_duration is not None:
            body["last_duration"] = str(self.last_duration)
        for name in ("key_frame_count", "sample_offset", "sample_count"):
            value = getattr(self, name)
            if value is not None:
                body[name] = value
        return body


@dataclass(frozen=True, slots=True)
class TamsSegmentRefPage:
    """One page of by-reference segment reads and the store's key for the next page."""

    items: tuple[TamsSegmentRef, ...]
    next_page: str | None = None


@dataclass(frozen=True, slots=True)
class TamsSegmentPostFailure:
    """One segment a bulk ``POST /flows/{id}/segments`` did not add, and the store's reason."""

    object_id: str
    timerange: str
    summary: str


class TamsDeleteRequestStatus(StrEnum):
    """The states of a TAMS flow delete request."""

    CREATED = "created"
    STARTED = "started"
    DONE = "done"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class TamsDeleteRequest:
    """A flow delete the store runs asynchronously (``DELETE /flows/{id}`` answered 202)."""

    id: str
    flow_id: str
    status: TamsDeleteRequestStatus
    error_summary: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _resource_id(self.id))
        object.__setattr__(self, "flow_id", _resource_id(self.flow_id))
        object.__setattr__(self, "status", TamsDeleteRequestStatus(self.status))


class TamsWebhookEvent(StrEnum):
    """Webhook events used by the connector."""

    FLOWS_CREATED = "flows/created"
    FLOWS_UPDATED = "flows/updated"
    FLOWS_DELETED = "flows/deleted"
    SEGMENTS_ADDED = "flows/segments_added"
    SEGMENTS_DELETED = "flows/segments_deleted"
    SOURCES_CREATED = "sources/created"
    SOURCES_UPDATED = "sources/updated"
    SOURCES_DELETED = "sources/deleted"


class TamsWebhookStatus(StrEnum):
    """Normalized TAMS webhook lifecycle."""

    CREATED = "created"
    STARTED = "started"
    DISABLED = "disabled"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class TamsWebhookConfig:
    """Webhook registration fields; the API key value is deliberately absent."""

    url: str
    events: tuple[TamsWebhookEvent, ...]
    source_ids: tuple[str, ...] | None = None
    flow_ids: tuple[str, ...] | None = None
    source_collected_by_ids: tuple[str, ...] | None = None
    flow_collected_by_ids: tuple[str, ...] | None = None
    accept_get_urls: tuple[str, ...] | None = None
    accept_storage_ids: tuple[str, ...] | None = None
    presigned: bool | None = None
    verbose_storage: bool | None = None
    include_object_timerange: bool | None = None
    api_key_name: str | None = None
    status: TamsWebhookStatus = TamsWebhookStatus.CREATED
    tags: Mapping[str, TamsTagValue] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        parsed_url = urlsplit(self.url)
        if (
            parsed_url.scheme != "https"
            or not parsed_url.hostname
            or parsed_url.username is not None
            or parsed_url.password is not None
        ):
            raise ValueError("webhook url must be an https URL without embedded credentials")
        object.__setattr__(
            self,
            "events",
            tuple(TamsWebhookEvent(value) for value in self.events),
        )
        object.__setattr__(
            self,
            "source_ids",
            _resource_ids(self.source_ids),
        )
        object.__setattr__(
            self,
            "flow_ids",
            _resource_ids(self.flow_ids),
        )
        object.__setattr__(
            self,
            "source_collected_by_ids",
            _resource_ids(self.source_collected_by_ids),
        )
        object.__setattr__(
            self,
            "flow_collected_by_ids",
            _resource_ids(self.flow_collected_by_ids),
        )
        if self.accept_get_urls is not None:
            object.__setattr__(self, "accept_get_urls", tuple(self.accept_get_urls))
        if self.accept_storage_ids is not None:
            object.__setattr__(
                self,
                "accept_storage_ids",
                tuple(_resource_id(value) for value in self.accept_storage_ids),
            )
        if self.api_key_name == "":
            raise ValueError("api_key_name cannot be empty")
        object.__setattr__(
            self,
            "api_key_name",
            self.api_key_name,
        )
        object.__setattr__(self, "status", TamsWebhookStatus(self.status))
        object.__setattr__(self, "tags", _tags(self.tags))
        if self.status not in {TamsWebhookStatus.CREATED, TamsWebhookStatus.DISABLED}:
            raise ValueError("webhook configuration status must be created or disabled")


@dataclass(frozen=True, slots=True)
class TamsWebhookError:
    """Structured webhook delivery error returned by TAMS."""

    type: str
    summary: str
    time: datetime
    traceback: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.type:
            raise ValueError("webhook error type cannot be empty")
        if not self.summary:
            raise ValueError("webhook error summary cannot be empty")
        normalized_time = _aware(self.time, "time")
        if normalized_time is None:
            raise ValueError("webhook error time is required")
        object.__setattr__(self, "time", normalized_time)
        object.__setattr__(self, "traceback", tuple(self.traceback))


@dataclass(frozen=True, slots=True)
class TamsWebhook:
    """Registered webhook returned by the service."""

    id: str
    config: TamsWebhookConfig
    status: TamsWebhookStatus
    error: TamsWebhookError | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _resource_id(self.id))
        object.__setattr__(self, "status", TamsWebhookStatus(self.status))


def webhook_update_config(
    config: TamsWebhookConfig,
    *,
    api_key_value: str,
    tags: Mapping[str, str | list[str] | tuple[str, ...]],
) -> TamsWebhookConfig:
    """The configuration a webhook ``PUT`` sends, after the checks it cannot skip.

    The store's ``PUT`` replaces the whole webhook: an omitted ``api_key_value`` drops
    the key and an omitted tag is set to null. So both are required and non-empty, and
    ``tags`` is what is sent; a ``config`` that carries different tags is refused rather
    than silently overridden.
    """
    if not isinstance(api_key_value, str) or not api_key_value:
        raise ValueError("a webhook update needs its api_key_value")
    normalized = _tags(tags)
    if not normalized:
        raise ValueError("a webhook update needs its tags")
    if config.tags and dict(config.tags) != dict(normalized):
        raise ValueError("a webhook update's config tags differ from its tags")
    return replace(config, tags=normalized)


# ---------------------------------------------------------------------------
# Topology models (TAMS topology limits)
# ---------------------------------------------------------------------------


class TopologyType(StrEnum):
    """Whether the resolved graph is muxed or split-essence."""

    MUXED = "muxed"
    SPLIT = "split"


class FlowRole(StrEnum):
    """Semantic role of a Flow within a resolved topology."""

    PRIMARY_VIDEO = "primary_video"
    DEFAULT_AUDIO = "default_audio"
    COLLECTOR = "collector"
    OPTIONAL_VIDEO = "optional_video"
    OPTIONAL_AUDIO = "optional_audio"
    OPTIONAL_IMAGE = "optional_image"
    OPTIONAL_DATA = "optional_data"


@dataclass(frozen=True, slots=True)
class ResolvedFlow:
    """One Flow in a resolved topology, with its classified role."""

    flow_id: str
    source_id: str
    role: FlowRole
    format: str
    codec: str | None = None
    container: str | None = None
    essence_parameters: Mapping[str, object] = field(default_factory=dict, hash=False)
    segments_updated: datetime | None = None
    collected_by: str | None = None
    has_media: bool = False
    tags: Mapping[str, TamsTagValue] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "flow_id", _resource_id(self.flow_id))
        object.__setattr__(self, "source_id", _resource_id(self.source_id))
        object.__setattr__(self, "role", FlowRole(self.role))
        if self.segments_updated is not None:
            object.__setattr__(
                self,
                "segments_updated",
                _aware(self.segments_updated, "segments_updated"),
            )
        object.__setattr__(
            self,
            "essence_parameters",
            MappingProxyType(dict(self.essence_parameters)),
        )
        object.__setattr__(self, "tags", _tags(self.tags))


@dataclass(frozen=True, slots=True)
class ResolvedTopology:
    """A complete resolved topology graph for one top-level Source.

    Invariants:
    - Exactly one PRIMARY_VIDEO and one DEFAULT_AUDIO for split.
    - Exactly one COLLECTOR or media-bearing Flow for muxed.
    - ``revision`` is a deterministic hash of the graph structure.
    - ``required_flows`` contains only the Flows that define readiness.
    """

    topology_type: TopologyType
    revision: str
    top_level_source_id: str
    flows: tuple[ResolvedFlow, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "topology_type", TopologyType(self.topology_type))
        object.__setattr__(self, "top_level_source_id", _resource_id(self.top_level_source_id))

    @property
    def required_flows(self) -> tuple[ResolvedFlow, ...]:
        """Return the Flows that define readiness for this topology."""
        if self.topology_type == TopologyType.MUXED:
            return tuple(f for f in self.flows if f.role == FlowRole.COLLECTOR and f.has_media)
        return tuple(
            f for f in self.flows if f.role in (FlowRole.PRIMARY_VIDEO, FlowRole.DEFAULT_AUDIO)
        )

    @property
    def optional_flows(self) -> tuple[ResolvedFlow, ...]:
        """Flows that are represented but never block readiness."""
        required_ids = {f.flow_id for f in self.required_flows}
        return tuple(
            flow
            for flow in self.flows
            if flow.flow_id not in required_ids and flow.role != FlowRole.COLLECTOR
        )

    @property
    def collector_flow(self) -> ResolvedFlow | None:
        """The top-level multi Flow that collects children (split topology only)."""
        collectors = [f for f in self.flows if f.role == FlowRole.COLLECTOR]
        return collectors[0] if collectors else None


class TopologyErrorKind(StrEnum):
    """Controlled topology error types surfaced in connector status."""

    AMBIGUOUS = "AMBIGUOUS_TAMS_TOPOLOGY"
    UNSUPPORTED = "UNSUPPORTED_TAMS_TOPOLOGY"
    LIMIT_EXCEEDED = "TAMS_TOPOLOGY_LIMIT_EXCEEDED"
    WAITING_FOR_MEDIA = "WAITING_FOR_TAMS_MEDIA"
    STALE_MEDIA = "STALE_TAMS_MEDIA"


@dataclass(frozen=True, slots=True)
class TopologyError:
    """A controlled topology error with safe diagnostics (no URLs or credentials)."""

    kind: TopologyErrorKind
    message: str
    detected_topology_type: str | None = None
    missing_role: str | None = None
    candidate_count: int | None = None
    limit_name: str | None = None
    limit_value: int | None = None
    actual_value: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", TopologyErrorKind(self.kind))


# Topology limits
TOPOLOGY_MAX_SOURCES = 32
TOPOLOGY_MAX_FLOWS = 32
TOPOLOGY_MAX_COLLECTION_MEMBERS = 24
TOPOLOGY_MAX_COLLECTION_DEPTH = 4
