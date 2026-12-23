"""The technical shape every representation carries: ``general``, ``video``, ``audio``, ``text``.

One shape for a probed file and a live rendition, so a stream is described the same way
whatever produced it. It is the shape ``source-media-info`` writes, with these rules:

* ``video`` is ONE object, the representation's picture. A file with several video
  streams counts them in ``general.video_track_count`` and holds the first in ``video``.
* ``audio`` and ``text`` are lists (each at most 32 entries).
* Every entry may name ``component_id`` (the component of the same representation that
  carries it) and ``provider_facts`` (validated by the provider-facts registry).
* Bit rates are bit/s everywhere.
* An audio entry's ``channels_detail`` holds only DECLARED facts (or, in future work,
  detected ones). A position alone never sets ``content``.

Every other key a tool writes (``format_profile``, ``codec_id``, ``overall_bit_rate``,
``source_uri``, ``analyzed_at``, ...) is kept as written: the models allow extra keys and
:func:`validate_technical` returns the block with every key it does not normalise untouched.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Literal

from domain.provider_facts import REGISTRY, FactsLevel, ProviderFacts, ProviderFactsInvalid
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from shared_utilities.models import BaseRequest

MAX_AUDIO_ENTRIES = 32
MAX_TEXT_ENTRIES = 32

VIDEO_LIST_MESSAGE = "video is one object; count extra streams in general.video_track_count"


class TechnicalInvalid(ValueError):
    """A technical block the shape refuses (400 ``VALIDATION_ERROR``, naming the field)."""

    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


class Rational(BaseRequest):
    numerator: int = Field(ge=1, le=10**9)
    denominator: int = Field(default=1, ge=1, le=10**9)


CONTENT = Literal["dialogue", "music", "effects", "mix", "commentary", "description", "other"]


class ChannelDetail(BaseRequest):
    index: int = Field(ge=0, le=63)
    position: str | None = Field(default=None, pattern=r"^[A-Za-z0-9]{1,8}$")
    label: str | None = Field(default=None, max_length=64)
    content: CONTENT | None = None
    content_source: Literal["declared", "detected"]


class _Entry(BaseModel):
    # extra="allow": the tool's other keys stay as written.
    model_config = ConfigDict(extra="allow")

    codec: str | None = Field(default=None, pattern=r"^[a-z0-9.+-]+/[a-z0-9.+-]{1,64}$")
    format: str | None = Field(default=None, max_length=128)
    language: str | None = Field(default=None, pattern=r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8}){0,4}$")
    track_id: str | None = Field(default=None, min_length=1, max_length=256)
    stream_order: int | None = Field(default=None, ge=0, le=4096)
    label: str | None = Field(default=None, max_length=256)
    bit_rate: int | None = Field(default=None, ge=0, le=10**12)
    max_bit_rate: int | None = Field(default=None, ge=0, le=10**12)
    duration_seconds: float | None = Field(default=None, ge=0)
    component_id: str | None = Field(default=None, pattern=r"^comp-[0-9a-f]{8}$")
    provider_facts: ProviderFacts | None = None


class VideoEntry(_Entry):
    width: int | None = Field(default=None, ge=1, le=16384)
    height: int | None = Field(default=None, ge=1, le=16384)
    frame_rate: float | None = Field(default=None, gt=0, le=1000)
    frame_rate_rational: Rational | None = None
    scan_type: str | None = Field(default=None, max_length=32)
    bit_depth: int | None = Field(default=None, ge=1, le=64)
    color_space: str | None = Field(default=None, max_length=32)
    transfer_characteristics: str | None = Field(default=None, max_length=32)


class AudioEntry(_Entry):
    channels: int | None = Field(default=None, ge=1, le=64)
    channel_layout: str | None = Field(default=None, max_length=128)
    sampling_rate: int | None = Field(default=None, ge=1, le=768_000)
    bit_depth: int | None = Field(default=None, ge=1, le=64)
    default: bool | None = None
    channels_detail: list[ChannelDetail] | None = Field(default=None, max_length=64)


class TextEntry(_Entry):
    pass


class General(BaseModel):
    model_config = ConfigDict(extra="allow")

    format: str | None = Field(default=None, max_length=128)
    duration_seconds: float | None = Field(default=None, ge=0)
    avg_bit_rate: int | None = Field(default=None, ge=0, le=10**12)
    max_bit_rate: int | None = Field(default=None, ge=0, le=10**12)
    segment_duration_seconds: float | None = Field(default=None, gt=0, le=3600)
    video_track_count: int | None = Field(default=None, ge=0, le=64)
    audio_track_count: int | None = Field(default=None, ge=0, le=64)
    text_track_count: int | None = Field(default=None, ge=0, le=64)


class Technical(BaseModel):
    # source_uri, analyzed_at, ...: as today.
    model_config = ConfigDict(extra="allow")

    format: str | None = Field(default=None, max_length=64)
    container: str | None = Field(default=None, max_length=128)
    general: General | None = None
    video: VideoEntry | None = None
    audio: list[AudioEntry] = Field(default_factory=list, max_length=MAX_AUDIO_ENTRIES)
    text: list[TextEntry] = Field(default_factory=list, max_length=MAX_TEXT_ENTRIES)


ComponentIds = Iterable[str] | Callable[[], Iterable[str]]

#: The quantities a producer puts on a representation's top-level ``technical`` map, with the
#: declared ``{type, unit}`` of each. The map's keys are free: every producing node picks its own
#: (``size_bytes`` from one node, ``file_size_bytes`` from another), so a screen cannot know that a
#: number is a byte count from its value, and it must not guess from the name. The representation
#: read returns :func:`technical_formats` beside the map, built from this table, so the screen
#: formats by the declared unit.
#:
#: Keys are the stored (snake_case) spelling; a camelCase stored key is matched after the same
#: case conversion the API applies, so one entry covers both. ``unit`` is a member of the closed
#: ``FieldUnit`` set in ``docs/api/schema.yaml`` (a test holds the two together); ``None`` is a
#: count or a ratio with no unit. A key not listed here has no declared format and a screen shows
#: it by its runtime type only. Adding a quantity a node writes is one line here.
TECHNICAL_KEY_FORMATS: dict[str, tuple[str, str | None]] = {
    # sizes
    "size_bytes": ("integer", "bytes"),
    "file_size_bytes": ("integer", "bytes"),
    "bytes_read": ("integer", "bytes"),
    # durations and intervals
    "duration_seconds": ("number", "seconds"),
    "interval_seconds": ("number", "seconds"),
    # bit rates (``bit_rate`` is bit/s, as everywhere in this module)
    "bit_rate": ("integer", "bps"),
    "avg_bit_rate": ("integer", "bps"),
    "max_bit_rate": ("integer", "bps"),
    "bit_rate_kbps": ("number", "kbps"),
    "bitrate_kbps": ("number", "kbps"),
    # picture and sound
    "width": ("integer", "px"),
    "height": ("integer", "px"),
    "frame_rate": ("number", "fps"),
    "sample_rate": ("integer", "Hz"),
    "sampling_rate": ("integer", "Hz"),
    # counters: digits as written
    "channels": ("integer", "plain"),
    "cue_count": ("integer", "plain"),
    "frame_count": ("integer", "plain"),
    "sentence_count": ("integer", "plain"),
    "speaker_count": ("integer", "plain"),
    "word_count": ("integer", "plain"),
    "components_probed": ("integer", "plain"),
    "s3_range_requests": ("integer", "plain"),
    # ratios in [0, 1]: a number with no unit
    "confidence_coverage": ("number", None),
}


def _snake(key: str) -> str:
    """``fileSizeBytes`` -> ``file_size_bytes``; a snake_case key is returned as it is."""
    if "_" in key and key.lower() == key:
        return key
    out: list[str] = []
    for i, ch in enumerate(key):
        if ch.isupper() and i > 0 and not key[i - 1].isupper():
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


def technical_formats(technical: object) -> dict[str, dict[str, str | None]]:
    """``{key: {type, unit}}`` for each top-level key of ``technical`` that has a declared format.

    Keyed by the key as stored, so it sits beside the map and the API's case conversion treats
    both alike. Nested values (``general``, ``video``, ``audio``, ``text``) are the shared shape
    above and are not listed. A key with no entry is absent: unknown, not guessed.
    """
    if not isinstance(technical, dict):
        return {}
    formats: dict[str, dict[str, str | None]] = {}
    for key, value in technical.items():
        declared = TECHNICAL_KEY_FORMATS.get(_snake(str(key)))
        if declared is None or isinstance(value, (dict, list)):
            continue
        formats[str(key)] = {"type": declared[0], "unit": declared[1]}
    return formats


def _path(prefix: str, exc: ValidationError) -> tuple[str, str]:
    first = exc.errors()[0] if exc.errors() else {}
    loc = ".".join(str(part) for part in first.get("loc", ()))
    field = f"{prefix}.{loc}" if loc else prefix
    return field, f"{field}: {first.get('msg', 'invalid')}"


def _check_channels(entry: AudioEntry, field: str) -> None:
    detail = entry.channels_detail
    if not detail:
        return
    if entry.channels is not None and len(detail) > entry.channels:
        raise TechnicalInvalid(
            f"{field}.channels_detail has {len(detail)} items for {entry.channels} channels",
            field=f"{field}.channels_detail",
        )
    indexes = [item.index for item in detail]
    if len(set(indexes)) != len(indexes):
        raise TechnicalInvalid(
            f"{field}.channels_detail indexes must be unique", field=f"{field}.channels_detail"
        )
    if entry.channels is not None and any(i >= entry.channels for i in indexes):
        raise TechnicalInvalid(
            f"{field}.channels_detail index must be below channels ({entry.channels})",
            field=f"{field}.channels_detail",
        )


def _check_unique(entries: list[_Entry], name: str) -> None:
    track_ids = [e.track_id for e in entries if e.track_id is not None]
    if len(set(track_ids)) != len(track_ids):
        raise TechnicalInvalid(
            f"technical.{name}[].track_id must be unique", field=f"technical.{name}"
        )
    orders = [
        (e.component_id, e.stream_order)
        for e in entries
        if e.component_id is not None and e.stream_order is not None
    ]
    if len(set(orders)) != len(orders):
        raise TechnicalInvalid(
            f"technical.{name}[]: (component_id, stream_order) must be unique",
            field=f"technical.{name}",
        )


def _validate_entry(model: type[_Entry], raw: object, field: str) -> tuple[_Entry, dict]:
    if not isinstance(raw, dict):
        raise TechnicalInvalid(f"{field} must be an object", field=field)
    try:
        entry = model.model_validate(raw)
    except ValidationError as exc:
        path, message = _path(field, exc)
        raise TechnicalInvalid(message, field=path) from exc
    out = dict(raw)
    if entry.provider_facts is not None:
        try:
            out["provider_facts"] = REGISTRY.validate(entry.provider_facts, FactsLevel.TRACK)
        except ProviderFactsInvalid as exc:
            raise ProviderFactsInvalid(f"{field}.{exc}", field=f"{field}.provider_facts") from exc
    if isinstance(entry, AudioEntry):
        _check_channels(entry, field)
    return entry, out


def validate_technical(technical: dict | None, component_ids: ComponentIds = ()) -> dict:
    """Validate ``general``, ``video``, ``audio`` and ``text``; return the block.

    Every key other than those four is returned untouched, and the four are returned as
    written except that each entry's ``provider_facts`` is replaced by the registry's
    normalised form.

    ``component_ids`` names the components of the same representation an entry may name;
    it may be a callable, evaluated only when an entry names a ``component_id`` (so a
    caller that must read them pays the read only then).

    Raises:
        TechnicalInvalid: the shape is refused (400 ``VALIDATION_ERROR``).
        ProviderFactsInvalid: an entry's provider facts are refused (400 ``PROVIDER_FACTS_INVALID``).
    """
    if technical is None:
        return {}
    if not isinstance(technical, dict):
        raise TechnicalInvalid("technical must be an object", field="technical")
    if isinstance(technical.get("video"), list):
        raise TechnicalInvalid(VIDEO_LIST_MESSAGE, field="technical.video")
    for name in ("audio", "text"):
        if (
            name in technical
            and technical[name] is not None
            and not isinstance(technical[name], list)
        ):
            raise TechnicalInvalid(f"technical.{name} must be a list", field=f"technical.{name}")

    out = dict(technical)
    if technical.get("general") is not None:
        try:
            General.model_validate(technical["general"])
        except ValidationError as exc:
            path, message = _path("technical.general", exc)
            raise TechnicalInvalid(message, field=path) from exc

    named: list[tuple[str, str]] = []
    if technical.get("video") is not None:
        entry, out["video"] = _validate_entry(VideoEntry, technical["video"], "technical.video")
        if entry.component_id:
            named.append(("technical.video", entry.component_id))

    for name, model, cap in (
        ("audio", AudioEntry, MAX_AUDIO_ENTRIES),
        ("text", TextEntry, MAX_TEXT_ENTRIES),
    ):
        raw_list = technical.get(name)
        if raw_list is None:
            continue
        if len(raw_list) > cap:
            raise TechnicalInvalid(
                f"technical.{name} holds at most {cap} entries", field=f"technical.{name}"
            )
        entries: list[_Entry] = []
        written: list[dict] = []
        for i, raw in enumerate(raw_list):
            entry, item = _validate_entry(model, raw, f"technical.{name}[{i}]")
            entries.append(entry)
            written.append(item)
            if entry.component_id:
                named.append((f"technical.{name}[{i}]", entry.component_id))
        _check_unique(entries, name)
        out[name] = written

    if named:
        known = frozenset(component_ids() if callable(component_ids) else component_ids)
        for field, component_id in named:
            if component_id not in known:
                raise TechnicalInvalid(
                    f"{field}.component_id {component_id!r} is not a component of this representation",
                    field=f"{field}.component_id",
                )
    return out
