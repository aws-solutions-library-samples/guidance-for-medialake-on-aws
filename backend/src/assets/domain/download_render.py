"""Segment downloads: turn an asset segment into a file — pure.

Four kinds of segment download, by extent:

* ``time_range`` of video or audio: a **clip**, cut by MediaConvert (below);
* ``time_point`` of a video: a **still**, the frame shown at that time (PNG);
* ``region``: a **crop** of an image, or of the frame at ``frameTime`` of a video (PNG);
* ``page_range`` of a PDF: the **pages**, as a PDF.

Stills, crops and pages are cut by the download cutter (ffmpeg, pypdf); see
:func:`ffmpeg_args`. A still is the frame DISPLAYED at the time: frame
``floor(t*rate)``. ffmpeg's accurate input seek drops every frame whose timestamp is before
the seek point, so it seeks a quarter frame before that frame's start, which keeps it
and drops the one before (verified on 29.97 and 25 fps fixtures).

The rest of this docstring is about clips.

A time-range segment in a download is cut from its source by MediaConvert and the clip
goes into the zip (or is downloaded on its own). This module holds everything about
that cut that can be decided without AWS: which window, as which timecodes, rendered how,
named what, written where. The worker submits what :func:`build_job_settings` returns.

Timing is exact. The extent arrives as OTIO rationals and stays a :class:`Fraction`
until the frame index is chosen, because a boundary that falls exactly on a frame must
not move by one through microsecond rounding. Frame indices use the ACTUAL rate
(30000/1001 for 29.97), the timecode label the nominal integer base (30): treating
29.97 footage as 30 fps would drift 3.6 seconds an hour. Verified frame-exact at 29.97 and
25 fps against MediaConvert.

For an audio-only input MediaConvert reads the last timecode field as hundredths of a
second, so audio is cut to 10 ms.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction


class RenderQuality(StrEnum):
    #: What the player shows (DEC-1): H.264/AAC MP4, AAC M4A for audio.
    VIEWING = "viewing"
    #: Highest-quality H.264 MP4 from the original, WAV for audio.
    ORIGINAL = "original"


class RenderMedia(StrEnum):
    VIDEO = "video"
    AUDIO = "audio"
    IMAGE = "image"
    DOCUMENT = "document"


class RenderKind(StrEnum):
    CLIP = "clip"
    STILL = "still"
    CROP = "crop"
    PAGES = "pages"


def spec_kind(spec: dict) -> RenderKind:
    """Specs written before kinds existed are clips."""
    return RenderKind(spec.get("kind") or RenderKind.CLIP.value)


def uses_mediaconvert(spec: dict) -> bool:
    return spec_kind(spec) is RenderKind.CLIP


class RenderState(StrEnum):
    NONE = ""
    PENDING = "pending"
    SUBMITTED = "submitted"
    DONE = "done"
    FAILED = "failed"


#: NTSC-family rates are stored as rounded decimals (23.976, 29.97, 59.94); the real
#: rate is n*1000/1001. Snapping is what keeps a 1-hour clip on the right frame.
_NTSC_BASES = (24, 30, 48, 60, 120)
_NTSC_TOLERANCE = Fraction(1, 100)


def snap_frame_rate(value: object) -> Fraction | None:
    """The exact frame rate a stored technical value means, or ``None`` if unusable."""
    if value is None or isinstance(value, bool):
        return None
    try:
        rate = Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        return None
    if rate <= 0 or rate > 1000:
        return None
    for base in _NTSC_BASES:
        ntsc = Fraction(base * 1000, 1001)
        if abs(rate - ntsc) < _NTSC_TOLERANCE and rate != base:
            return ntsc
    if rate.denominator == 1:
        return rate
    return rate.limit_denominator(1001)


def rate_text(rate: Fraction | None) -> str:
    """``"30000/1001"`` or ``"25"`` — how a rate is stored (DynamoDB has no Fraction)."""
    if rate is None:
        return ""
    return str(rate.numerator) if rate.denominator == 1 else f"{rate.numerator}/{rate.denominator}"


def parse_rate(text: str | None) -> Fraction | None:
    return Fraction(text) if text else None


def _nominal(rate: Fraction) -> int:
    return max(1, -(-rate.numerator // rate.denominator))


def _tc(total: int, base: int) -> str:
    seconds, frames = divmod(total, base)
    minutes, secs = divmod(seconds, 60)
    hours, mins = divmod(minutes, 60)
    return f"{hours:02d}:{mins:02d}:{secs:02d}:{frames:02d}"


@dataclass(frozen=True)
class ClipWindow:
    """The cut, as MediaConvert takes it (``EndTimecode`` is inclusive)."""

    start_timecode: str
    end_timecode: str
    #: First and last included unit: frames for video, hundredths for audio.
    first: int
    last: int
    #: The window actually rendered, in seconds (frame- or 10 ms-aligned).
    start_seconds: Fraction
    end_seconds: Fraction

    @property
    def duration_seconds(self) -> Fraction:
        return self.end_seconds - self.start_seconds


def video_window(start: Fraction, end: Fraction, rate: Fraction) -> ClipWindow:
    """Frames ``floor(start*rate)`` to ``ceil(end*rate) - 1``: all of ``[start, end)``.

    The frame at an exact end boundary is not included; a window shorter than one frame
    still renders that one frame.
    """
    if end <= start:
        raise ValueError("a clip must end after it starts")
    if rate <= 0:
        raise ValueError("frame rate must be positive")
    first = (start * rate).numerator // (start * rate).denominator
    scaled = end * rate
    end_exclusive = -((-scaled.numerator) // scaled.denominator)
    last = max(first, end_exclusive - 1)
    base = _nominal(rate)
    return ClipWindow(
        start_timecode=_tc(first, base),
        end_timecode=_tc(last, base),
        first=first,
        last=last,
        start_seconds=Fraction(first) / rate,
        end_seconds=Fraction(last + 1) / rate,
    )


def audio_window(start: Fraction, end: Fraction) -> ClipWindow:
    """Hundredths ``floor(start*100)`` to ``ceil(end*100)``.

    Audio-only input clipping counts hundredths and renders exactly ``end - start``
    (the spike: 9.80 to 10.50 gave 0.700 s), so the end is the first excluded hundredth.
    """
    if end <= start:
        raise ValueError("a clip must end after it starts")
    first = (start * 100).numerator // (start * 100).denominator
    scaled = end * 100
    last = max(first + 1, -((-scaled.numerator) // scaled.denominator))
    return ClipWindow(
        start_timecode=_tc(first, 100),
        end_timecode=_tc(last, 100),
        first=first,
        last=last,
        start_seconds=Fraction(first, 100),
        end_seconds=Fraction(last, 100),
    )


def clip_label(window: ClipWindow) -> str:
    """``00-01-20-04 to 00-01-45-12``: the window in a file name (``:`` is not portable).

    Video labels name the first and the last included frame, as an editor reads them;
    audio labels count hundredths of a second.
    """
    start = window.start_timecode.replace(":", "-")
    end = window.end_timecode.replace(":", "-")
    return f"{start} to {end}"


def output_extension(
    media: RenderMedia, quality: RenderQuality, kind: RenderKind = RenderKind.CLIP
) -> str:
    if kind in (RenderKind.STILL, RenderKind.CROP):
        return ".png"
    if kind is RenderKind.PAGES:
        return ".pdf"
    if media is RenderMedia.VIDEO:
        return ".mp4"
    return ".wav" if quality is RenderQuality.ORIGINAL else ".m4a"


def output_content_type(
    media: RenderMedia, quality: RenderQuality, kind: RenderKind = RenderKind.CLIP
) -> str:
    if kind in (RenderKind.STILL, RenderKind.CROP):
        return "image/png"
    if kind is RenderKind.PAGES:
        return "application/pdf"
    if media is RenderMedia.VIDEO:
        return "video/mp4"
    return "audio/wav" if quality is RenderQuality.ORIGINAL else "audio/mp4"


def estimate_bytes(
    *,
    media: RenderMedia,
    quality: RenderQuality,
    seconds: Fraction,
    source_bytes: int,
    source_seconds: float | None,
) -> int:
    """A size for limits and the UI before the clip exists; the real size replaces it."""
    if media is RenderMedia.AUDIO and quality is RenderQuality.ORIGINAL:
        return int(seconds * 48_000 * 2 * 3) + 44  # 24-bit stereo 48 kHz WAV
    if source_seconds and source_seconds > 0 and source_bytes > 0:
        return max(1, int(Fraction(source_bytes) * seconds / Fraction(str(source_seconds))))
    rate = 8_000_000 if media is RenderMedia.VIDEO else 192_000
    return max(1, int(seconds * rate / 8))


def render_spec(
    *,
    media: RenderMedia,
    quality: RenderQuality,
    window: ClipWindow,
    rate: Fraction | None,
    has_audio: bool,
    ref_key: str,
    extent: dict,
    source_uri: str,
) -> dict:
    """What the job stores on the file so the worker can submit it later (JSON-safe)."""
    return {
        "media": media.value,
        "quality": quality.value,
        "start_timecode": window.start_timecode,
        "end_timecode": window.end_timecode,
        "start_seconds": str(window.start_seconds),
        "end_seconds": str(window.end_seconds),
        "frame_rate": rate_text(rate),
        "has_audio": bool(has_audio),
        "ref_key": ref_key,
        "extent": extent,
        "source_uri": source_uri,
    }


_SIGNATURE_FIELDS = {
    RenderKind.CLIP: (
        "media",
        "quality",
        "start_timecode",
        "end_timecode",
        "frame_rate",
        "has_audio",
    ),
    RenderKind.STILL: ("media", "quality", "frame", "frame_rate"),
    RenderKind.CROP: ("media", "quality", "frame", "frame_rate", "box"),
    RenderKind.PAGES: ("media", "quality", "page_start", "page_end"),
}


def spec_signature(spec: dict) -> str:
    """What makes two renders the same output (part of the selection hash)."""
    kind = spec_kind(spec)
    fields = _SIGNATURE_FIELDS[kind]
    head = [] if kind is RenderKind.CLIP else [kind.value]  # clip signatures predate kinds
    return "|".join(head + [str(spec.get(k, "")) for k in fields])


def render_seconds(spec: dict) -> Fraction:
    """Media duration a spec renders: only clips count against ``max_render_seconds``."""
    if spec_kind(spec) is not RenderKind.CLIP:
        return Fraction(0)
    return Fraction(spec["end_seconds"]) - Fraction(spec["start_seconds"])


# ---------------------------------------------------------------------------
# Stills, crops, pages (the download cutter)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FrameAt:
    """The frame shown at a time, and where ffmpeg must seek to get exactly it."""

    frame: int
    seek_seconds: Fraction
    timecode: str


def frame_at(t: Fraction, rate: Fraction) -> FrameAt:
    if t < 0:
        raise ValueError("a time must be >= 0")
    if rate <= 0:
        raise ValueError("frame rate must be positive")
    scaled = t * rate
    frame = scaled.numerator // scaled.denominator
    seek = max(Fraction(0), (Fraction(frame) - Fraction(1, 4)) / rate)
    return FrameAt(frame=frame, seek_seconds=seek, timecode=_tc(frame, _nominal(rate)))


def _decimal(value: object) -> str:
    """The exact decimal a JSON number was written as (``0.25`` stays ``0.25``)."""
    if isinstance(value, float):
        return repr(value)
    return str(value)


def box_spec(box: object) -> dict:
    """A RegionBox as decimal strings (JSON- and DynamoDB-safe, exact)."""
    return {k: _decimal(getattr(box, k)) for k in ("x", "y", "width", "height")}


def box_label(box: dict) -> str:
    """``x25 y10 w50 h40``: the region in percent of the frame, for a file name."""

    def pct(v: str) -> str:
        p = Fraction(v) * 100
        return str(int(p)) if p.denominator == 1 else f"{float(p):.4g}"

    return f"x{pct(box['x'])} y{pct(box['y'])} w{pct(box['width'])} h{pct(box['height'])}"


def cut_spec(
    *,
    kind: RenderKind,
    media: RenderMedia,
    quality: RenderQuality,
    ref_key: str,
    extent: dict,
    source_uri: str,
    frame: FrameAt | None = None,
    rate: Fraction | None = None,
    box: dict | None = None,
    pages: tuple[int, int] | None = None,
) -> dict:
    spec: dict = {
        "kind": kind.value,
        "media": media.value,
        "quality": quality.value,
        "ref_key": ref_key,
        "extent": extent,
        "source_uri": source_uri,
    }
    if frame is not None:
        spec.update(
            frame=frame.frame,
            seek_seconds=str(frame.seek_seconds),
            timecode=frame.timecode,
            frame_rate=rate_text(rate),
        )
    if box is not None:
        spec["box"] = box
    if pages is not None:
        spec["page_start"], spec["page_end"] = pages
    return spec


def _crop_filter(box: dict) -> str:
    """Pixel crop from the normalized box: origin floored, size floored but at least 1.

    Quoted values keep the commas of ``max()`` inside one option.
    """
    return (
        f"crop=w='max(1,trunc(iw*{box['width']}))':h='max(1,trunc(ih*{box['height']}))'"
        f":x='trunc(iw*{box['x']})':y='trunc(ih*{box['y']})'"
    )


def ffmpeg_args(spec: dict, input_url: str, output_path: str) -> list[str]:
    """The ffmpeg command (after the binary) for a still or a crop, written as PNG."""
    kind = spec_kind(spec)
    if kind not in (RenderKind.STILL, RenderKind.CROP):
        raise ValueError(f"ffmpeg does not cut {kind.value} segments")
    args = ["-hide_banner", "-nostdin", "-v", "error", "-y"]
    if spec.get("seek_seconds") is not None:
        # Before -i: an accurate input seek, which decodes from the keyframe before and
        # drops frames ahead of the seek point (see the module docstring).
        args += ["-ss", f"{float(Fraction(spec['seek_seconds'])):.6f}"]
    args += ["-i", input_url, "-frames:v", "1", "-an"]
    if kind is RenderKind.CROP:
        args += ["-vf", _crop_filter(spec["box"])]
    args += ["-f", "image2", "-c:v", "png", output_path]
    return args


# ---------------------------------------------------------------------------
# MediaConvert job settings
# ---------------------------------------------------------------------------


def _video_output(quality: RenderQuality, has_audio: bool, extension: str) -> dict:
    hi = quality is RenderQuality.ORIGINAL
    output: dict = {
        "Extension": extension.lstrip("."),
        "ContainerSettings": {"Container": "MP4", "Mp4Settings": {}},
        "VideoDescription": {
            "CodecSettings": {
                "Codec": "H_264",
                "H264Settings": {
                    "RateControlMode": "QVBR",
                    "QvbrSettings": {"QvbrQualityLevel": 9 if hi else 7},
                    "MaxBitrate": 50_000_000 if hi else 10_000_000,
                    "CodecProfile": "HIGH",
                    "CodecLevel": "AUTO",
                    "FramerateControl": "INITIALIZE_FROM_SOURCE",
                    "GopSizeUnits": "AUTO",
                    "SceneChangeDetect": "TRANSITION_DETECTION",
                    "QualityTuningLevel": "MULTI_PASS_HQ" if hi else "SINGLE_PASS_HQ",
                },
            },
        },
    }
    if has_audio:
        output["AudioDescriptions"] = [
            {
                "AudioSourceName": "Audio Selector 1",
                "CodecSettings": {
                    "Codec": "AAC",
                    "AacSettings": {
                        "Bitrate": 320_000 if hi else 160_000,
                        "CodingMode": "CODING_MODE_2_0",
                        "SampleRate": 48_000,
                    },
                },
            }
        ]
    return output


def _audio_output(quality: RenderQuality, extension: str) -> dict:
    if quality is RenderQuality.ORIGINAL:
        return {
            "Extension": extension.lstrip("."),
            "ContainerSettings": {"Container": "RAW"},
            "AudioDescriptions": [
                {
                    "AudioSourceName": "Audio Selector 1",
                    "CodecSettings": {
                        "Codec": "WAV",
                        "WavSettings": {"BitDepth": 24, "Channels": 2, "SampleRate": 48_000},
                    },
                }
            ],
        }
    return {
        "Extension": extension.lstrip("."),
        "ContainerSettings": {"Container": "MP4", "Mp4Settings": {}},
        "AudioDescriptions": [
            {
                "AudioSourceName": "Audio Selector 1",
                "CodecSettings": {
                    "Codec": "AAC",
                    "AacSettings": {
                        "Bitrate": 192_000,
                        "CodingMode": "CODING_MODE_2_0",
                        "SampleRate": 48_000,
                    },
                },
            }
        ],
    }


def destination_base(output_key: str, extension: str) -> str:
    """The FileGroup destination for ``output_key``: MediaConvert appends the extension."""
    return output_key[: -len(extension)] if output_key.endswith(extension) else output_key


def build_job_settings(spec: dict, *, output_bucket: str, output_key: str) -> dict:
    """MediaConvert ``Settings`` that cut ``spec`` from its source into ``output_key``.

    The destination names the file (``s3://bucket/path/name`` without the extension, no
    name modifier), so the output key is known before the job runs and the worker can
    HEAD exactly that object when it completes.
    """
    media = RenderMedia(spec["media"])
    quality = RenderQuality(spec["quality"])
    extension = output_extension(media, quality)
    has_audio = bool(spec.get("has_audio", True)) or media is RenderMedia.AUDIO
    source: dict = {
        "FileInput": spec["source_uri"],
        # Extents are media time from the start of the file, whatever timecode the
        # source carries.
        "TimecodeSource": "ZEROBASED",
        "InputClippings": [
            {"StartTimecode": spec["start_timecode"], "EndTimecode": spec["end_timecode"]}
        ],
    }
    if media is RenderMedia.VIDEO:
        source["VideoSelector"] = {}
    if has_audio:
        source["AudioSelectors"] = {"Audio Selector 1": {"DefaultSelection": "DEFAULT"}}
    output = (
        _video_output(quality, has_audio, extension)
        if media is RenderMedia.VIDEO
        else _audio_output(quality, extension)
    )
    return {
        "TimecodeConfig": {"Source": "ZEROBASED"},
        "Inputs": [source],
        "OutputGroups": [
            {
                "Name": "File Group",
                "OutputGroupSettings": {
                    "Type": "FILE_GROUP_SETTINGS",
                    "FileGroupSettings": {
                        "Destination": (
                            f"s3://{output_bucket}/{destination_base(output_key, extension)}"
                        )
                    },
                },
                "Outputs": [output],
            }
        ],
    }


__all__ = [
    "ClipWindow",
    "FrameAt",
    "RenderKind",
    "box_label",
    "box_spec",
    "cut_spec",
    "ffmpeg_args",
    "frame_at",
    "spec_kind",
    "uses_mediaconvert",
    "RenderMedia",
    "RenderQuality",
    "RenderState",
    "audio_window",
    "build_job_settings",
    "clip_label",
    "destination_base",
    "estimate_bytes",
    "output_content_type",
    "output_extension",
    "parse_rate",
    "rate_text",
    "render_seconds",
    "render_spec",
    "snap_frame_rate",
    "spec_signature",
    "video_window",
]
