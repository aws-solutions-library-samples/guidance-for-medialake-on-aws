"""Search members and facet fields from each representation's technical shape.

Pure: no AWS imports. The asset indexer used to write the cleaned representation dicts into
the nested ``representations`` field unchanged, so the mapped track fields were never
filled. It now writes one member per active representation, built from its technical
shape (``domain/technical.py``): ``video`` flat inside the member because a representation
has one picture, ``audio`` and ``text`` nested because it has several and "French and 5.1"
must match one entry. Provider facts are never copied.

Each member keeps the keys a search card reads today (``purposes``, ``size_bytes`` and an
unmapped ``technical`` map of width, height, duration and file size), so the segment hit's
owning-asset facts (``content_search._card_facts``) and the result card read the same values.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal

from domain.source_renditions import SOURCE_ORIGINAL, STATE_STOPPED, is_rendition

__all__ = [
    "active_representations",
    "facet_fields",
    "representation_member",
    "representation_members",
]

_REMOVED = "removed"
_DIALOGUE = "dialogue"

_VIDEO_KEYWORDS = (
    "codec",
    "format",
    "scan_type",
    "color_space",
    "hdr_format",
    "language",
    "component_id",
)
_VIDEO_INTEGERS = ("width", "height", "bit_depth")
_AUDIO_KEYWORDS = ("codec", "format", "channel_layout", "language", "component_id")
_AUDIO_INTEGERS = ("channels", "sampling_rate", "bit_depth")
_TEXT_KEYWORDS = ("codec", "format", "language", "component_id")


def active_representations(reps: Iterable[Mapping]) -> list[dict]:
    """``reps`` without the renditions a snapshot removed.

    Applied before any extractor runs, so ``purposes``, the members and every facet carry
    active renditions only. A removed rendition stays in the table through its trash hold.
    """
    return [
        dict(rep)
        for rep in reps or ()
        if isinstance(rep, Mapping) and not (is_rendition(rep) and rep.get("status") == _REMOVED)
    ]


def _number(value: object) -> bool:
    # The indexer reads the representation rows straight from DynamoDB, whose numbers
    # arrive as ``Decimal``: without it every width, height, frame rate, channel count
    # and bit rate was dropped from the members and the facets.
    if isinstance(value, Decimal):
        return value.is_finite()
    return isinstance(value, int | float) and not isinstance(value, bool)


def _int(value: object) -> int | None:
    return int(value) if _number(value) else None


def _float(value: object) -> float | None:
    return float(value) if _number(value) else None


def _put(out: dict, key: str, value: object) -> None:
    if value is not None and value != "" and value != [] and value != {}:
        out[key] = value


def _video(technical: Mapping) -> Mapping:
    """The representation's picture. A list is an older writer's shape: its first is the picture."""
    video = technical.get("video")
    if isinstance(video, list):
        video = next((v for v in video if isinstance(v, Mapping)), None)
    return video if isinstance(video, Mapping) else {}


def _entries(technical: Mapping, name: str) -> list[Mapping]:
    value = technical.get(name)
    return [e for e in value if isinstance(e, Mapping)] if isinstance(value, list) else []


def _general(technical: Mapping) -> Mapping:
    general = technical.get("general")
    return general if isinstance(general, Mapping) else {}


def _avg_bit_rate(general: Mapping) -> int | None:
    value = _int(general.get("avg_bit_rate"))
    return value if value is not None else _int(general.get("overall_bit_rate"))


def _video_member(video: Mapping) -> dict:
    out: dict = {}
    for key in _VIDEO_KEYWORDS:
        if isinstance(video.get(key), str):
            _put(out, key, video[key])
    for key in _VIDEO_INTEGERS:
        _put(out, key, _int(video.get(key)))
    _put(out, "frame_rate", _float(video.get("frame_rate")))
    _put(out, "bit_rate", _int(video.get("bit_rate")))
    return out


def _channel_details(entry: Mapping) -> list[Mapping]:
    detail = entry.get("channels_detail")
    return [d for d in detail if isinstance(d, Mapping)] if isinstance(detail, list) else []


def _declares_dialogue(entry: Mapping) -> bool:
    return any(d.get("content") == _DIALOGUE for d in _channel_details(entry))


def _audio_member(entry: Mapping) -> dict:
    out: dict = {}
    for key in _AUDIO_KEYWORDS:
        if isinstance(entry.get(key), str):
            _put(out, key, entry[key])
    for key in _AUDIO_INTEGERS:
        _put(out, key, _int(entry.get(key)))
    _put(out, "bit_rate", _int(entry.get("bit_rate")))
    details = _channel_details(entry)
    _put(out, "channel_positions", [str(d["position"]) for d in details if d.get("position")])
    _put(out, "channel_contents", sorted({str(d["content"]) for d in details if d.get("content")}))
    if isinstance(entry.get("default"), bool):
        out["default"] = entry["default"]
    out["dialogue"] = _declares_dialogue(entry)
    return out


def _text_member(entry: Mapping) -> dict:
    out: dict = {}
    for key in _TEXT_KEYWORDS:
        if isinstance(entry.get(key), str):
            _put(out, key, entry[key])
    return out


def _nested_rendition(rep: Mapping) -> Mapping:
    nested = rep.get("source_rendition")
    return nested if isinstance(nested, Mapping) else {}


def _keeps_duration(rep: Mapping) -> bool:
    """A growing rendition's length is not a fact yet: only a stopped one has a duration."""
    return not is_rendition(rep) or _nested_rendition(rep).get("state") == STATE_STOPPED


def _card_technical(
    technical: Mapping, video: Mapping, general: Mapping, *, duration: bool
) -> dict:
    """The unmapped ``technical`` keys the card reads: flat first, else the shaped block."""
    out: dict = {}
    for key in ("width", "height"):
        _put(out, key, _first(_int(technical.get(key)), _int(video.get(key))))
    if isinstance(technical.get("resolution"), Mapping | str):
        out["resolution"] = technical["resolution"]
    if duration:
        flat = _first(
            _float(technical.get("duration_seconds")), _float(technical.get("durationSeconds"))
        )
        _put(out, "duration_seconds", _first(flat, _float(general.get("duration_seconds"))))
    flat = _first(_int(technical.get("file_size_bytes")), _int(technical.get("fileSizeBytes")))
    _put(out, "file_size_bytes", _first(flat, _int(general.get("file_size_bytes"))))
    return out


def _first(*values: object) -> object:
    return next((v for v in values if v is not None), None)


def representation_member(rep: Mapping) -> dict:
    """One ``representations`` member. Ids and purposes when there is no shape."""
    technical = rep.get("technical") if isinstance(rep.get("technical"), Mapping) else {}
    general, video = _general(technical), _video(technical)
    rendition = is_rendition(rep)
    nested = _nested_rendition(rep)
    duration = _keeps_duration(rep)
    member: dict = {
        "representation_id": rep.get("representation_id"),
        "purposes": sorted(str(p) for p in rep.get("purposes") or ()),
        "rendition": rendition,
        "playing": bool(nested.get("playing")),
    }
    _put(member, "size_bytes", _int(rep.get("size_bytes")))
    _put(member, "technical", _card_technical(technical, video, general, duration=duration))
    _put(member, "rendition_state", nested.get("state") if rendition else None)
    for key in ("format", "container"):
        if isinstance(technical.get(key), str):
            _put(member, key, technical[key])
    if duration:
        _put(member, "duration_seconds", _float(general.get("duration_seconds")))
    _put(member, "segment_duration_seconds", _float(general.get("segment_duration_seconds")))
    _put(member, "avg_bit_rate", _avg_bit_rate(general))
    _put(member, "max_bit_rate", _int(general.get("max_bit_rate")))
    _put(member, "video", _video_member(video) or None)
    _put(member, "audio", [_audio_member(e) for e in _entries(technical, "audio")])
    _put(member, "text", [_text_member(e) for e in _entries(technical, "text")])
    return member


def representation_members(reps: Iterable[Mapping]) -> list[dict]:
    """A member per representation in ``reps`` (already :func:`active_representations`)."""
    return [representation_member(rep) for rep in reps or ()]


def _frame_rate_key(value: float) -> str:
    """Three decimals without trailing zeros: ``29.97``, ``25``, ``59.94``."""
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _channels_of(audio: Iterable[Mapping]) -> set[int]:
    return {int(e["channels"]) for e in audio if _int(e.get("channels"))}


def facet_fields(reps: Iterable[Mapping]) -> dict:
    """The flat asset-level facet fields of (renditions only, except ``audio_dialogue``
    and ``rendition_channels``).

    ``rendition_channels`` is the audio-channels track filter for files and live sources
    alike: a file's ``source/original`` audio entries feed it too (proxies are left out, a
    downmixed proxy is not what the asset holds).

    ``audio_dialogue`` is ``True`` or ``None``, like ``live_state``: the facet then has one
    bucket, and filtering on it finds the assets with declared dialogue.
    """
    formats: set[str] = set()
    codecs: set[str] = set()
    resolutions: set[str] = set()
    frame_rates: set[str] = set()
    channels: set[int] = set()
    bit_rates: set[int] = set()
    count = 0
    dialogue = False
    for rep in reps or ():
        technical = rep.get("technical") if isinstance(rep.get("technical"), Mapping) else {}
        audio = _entries(technical, "audio")
        dialogue = dialogue or any(_declares_dialogue(e) for e in audio)
        if not is_rendition(rep):
            if SOURCE_ORIGINAL in (rep.get("purposes") or ()):
                channels.update(_channels_of(audio))
            continue
        count += 1
        video, general = _video(technical), _general(technical)
        if isinstance(technical.get("format"), str) and technical["format"]:
            formats.add(technical["format"])
        if isinstance(video.get("codec"), str) and video["codec"]:
            codecs.add(video["codec"])
        width, height = _int(video.get("width")), _int(video.get("height"))
        if width and height:
            resolutions.add(f"{width}x{height}")
        frame_rate = _float(video.get("frame_rate"))
        if frame_rate:
            frame_rates.add(_frame_rate_key(frame_rate))
        for entry in audio:
            if isinstance(entry.get("codec"), str) and entry["codec"]:
                codecs.add(entry["codec"])
        channels.update(_channels_of(audio))
        bit_rate = _int(general.get("avg_bit_rate"))
        if bit_rate is None:
            bit_rate = _int(general.get("max_bit_rate"))
        if bit_rate is not None:
            bit_rates.add(bit_rate)
    return {
        "rendition_formats": sorted(formats),
        "rendition_codecs": sorted(codecs),
        "rendition_resolutions": sorted(resolutions),
        "rendition_frame_rates": sorted(frame_rates),
        "rendition_channels": sorted(channels),
        "rendition_bit_rates": sorted(bit_rates),
        "rendition_count": count,
        "audio_dialogue": True if dialogue else None,
    }
