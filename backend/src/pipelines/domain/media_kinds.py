"""Classify a pipeline artifact into a renderable *kind*.

The UI picks a viewer from the ``kind`` this module returns, so the goal is an
honest answer rather than a confident guess. Two rules follow from that:

1. **Content type first.** The middleware types every artifact it writes at
   write time, so the recorded ``content_type`` is authoritative. The filename
   is only consulted when no content type was recorded (a by-reference artifact
   whose bytes were written elsewhere).
2. **Unknown means ``other``, not a wrong viewer.** An ``other`` artifact gets
   an honest "open in a new tab" handoff with its size and type. Rendering an
   image inside a ``<video>`` element (which is what a hardcoded kind does) is
   strictly worse than admitting we don't know.

Kinds are deliberately few — ``image``, ``video``, ``audio``, ``text``,
``structured``, ``other``. Each one maps to exactly one renderer, so adding a
format is a table entry here rather than a new branch in the UI.
"""

from __future__ import annotations

from typing import Literal

MediaKind = Literal["image", "video", "audio", "text", "structured", "other"]

#: The kinds that render inline as first-class media.
MEDIA_KINDS: frozenset[str] = frozenset({"image", "video", "audio"})

#: Every kind the classifier can return.
ALL_KINDS: frozenset[str] = frozenset({"image", "video", "audio", "text", "structured", "other"})

# ---------------------------------------------------------------------------
# Content-type prefixes / exact types
# ---------------------------------------------------------------------------

#: Structured payloads — rendered as a collapsible, secret-masked tree.
_STRUCTURED_TYPES: frozenset[str] = frozenset(
    {
        "application/json",
        "application/x-ndjson",
        "application/ld+json",
        "text/json",
    }
)

#: Text payloads that are NOT structured (rendered as wrapped monospace).
_TEXT_TYPES: frozenset[str] = frozenset(
    {
        "text/plain",
        "text/csv",
        "text/tab-separated-values",
        "text/markdown",
        "text/vtt",
        "application/x-subrip",
    }
)

# ---------------------------------------------------------------------------
# Extension fallbacks — used only when no content type was recorded
# ---------------------------------------------------------------------------

_IMAGE_EXTENSIONS: tuple[str, ...] = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
    ".avif",
    ".heic",
    ".heif",
    ".svg",
    ".exr",
    ".dpx",
)

_VIDEO_EXTENSIONS: tuple[str, ...] = (
    ".mp4",
    ".mov",
    ".webm",
    ".mkv",
    ".m4v",
    ".mpg",
    ".mpeg",
    ".mxf",
    ".avi",
    # RED camera RAW (REDCODE). Video for preview-kind purposes even though the
    # browser cannot play it — the red-raw-video-pipeline derives the playable
    # proxy from it.
    ".r3d",
)

#: Audio was previously absent everywhere: no extension list, no preview type,
#: and no handle-type mapping — so an audio-producing node showed nothing at all.
_AUDIO_EXTENSIONS: tuple[str, ...] = (
    ".mp3",
    ".wav",
    ".m4a",
    ".flac",
    ".aac",
    ".ogg",
    ".oga",
    ".opus",
    ".aiff",
    ".aif",
)

_STRUCTURED_EXTENSIONS: tuple[str, ...] = (".json", ".jsonl", ".ndjson")

_TEXT_EXTENSIONS: tuple[str, ...] = (
    ".txt",
    ".log",
    ".md",
    ".csv",
    ".tsv",
    ".vtt",
    ".srt",
    ".xml",
    ".yaml",
    ".yml",
)


def classify(content_type: str | None = None, key: str | None = None) -> MediaKind:
    """Return the renderable kind for an artifact.

    Args:
        content_type: The recorded content type, if any (authoritative).
        key: The object key or filename, used only as a fallback.

    Returns:
        One of ``image``/``video``/``audio``/``text``/``structured``/``other``.
    """
    from_type = _classify_content_type(content_type)
    if from_type is not None:
        return from_type
    return _classify_extension(key)


def _classify_content_type(content_type: str | None) -> MediaKind | None:
    """Classify from a content type, or ``None`` when it is uninformative.

    ``application/octet-stream`` is treated as uninformative rather than
    ``other``: it is the middleware's honest "unknown binary" default, so the
    filename still deserves a look.
    """
    if not content_type:
        return None
    normalized = content_type.split(";", 1)[0].strip().lower()
    if not normalized or normalized == "application/octet-stream":
        return None
    if normalized.startswith("image/"):
        return "image"
    if normalized.startswith("video/"):
        return "video"
    if normalized.startswith("audio/"):
        return "audio"
    if normalized in _STRUCTURED_TYPES or normalized.endswith("+json"):
        return "structured"
    if normalized in _TEXT_TYPES:
        return "text"
    if normalized.startswith("text/"):
        return "text"
    return "other"


def _classify_extension(key: str | None) -> MediaKind:
    """Classify from a filename/key extension; ``other`` when unrecognised."""
    if not key:
        return "other"
    lowered = key.rsplit("/", 1)[-1].lower()
    if lowered.endswith(_IMAGE_EXTENSIONS):
        return "image"
    if lowered.endswith(_VIDEO_EXTENSIONS):
        return "video"
    if lowered.endswith(_AUDIO_EXTENSIONS):
        return "audio"
    if lowered.endswith(_STRUCTURED_EXTENSIONS):
        return "structured"
    if lowered.endswith(_TEXT_EXTENSIONS):
        return "text"
    return "other"


def is_media(kind: str) -> bool:
    """True when the kind renders inline as first-class media."""
    return kind in MEDIA_KINDS


__all__ = [
    "ALL_KINDS",
    "MEDIA_KINDS",
    "MediaKind",
    "classify",
    "is_media",
]
