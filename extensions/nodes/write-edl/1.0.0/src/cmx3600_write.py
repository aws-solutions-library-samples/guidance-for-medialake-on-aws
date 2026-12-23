"""CMX3600 edit decision lists: written, with nothing guessed.

The peer of ``edl-parse``'s ``cmx3600.py``, which reads them. A list is one event per
clip, each a line of ``event reel track edit src-in src-out rec-in rec-out`` with the
clip's name on a comment line after it::

    TITLE: SELECTS
    FCM: NON-DROP FRAME

    001  A001     V     C        01:00:10:00 01:00:15:00 01:00:00:00 01:00:05:00
    * FROM CLIP NAME: A001C003
    * SOURCE FILE: A001C003.MOV

Times come in as milliseconds and go out as timecode at the list's rate. A clip's length
is counted in whole frames once, and the record side is laid end to end from those
counts, so the cut has no gap and no overlap whatever the rounding of each clip's ends.

Timecode counts whole frames a second (24 for 23.976), and drop frame exists only at
29.97 and 59.94, where it skips frame numbers so the clock keeps up with real time.

Pure: clips in, text out. Finding what an item's name and range are is ``build-clip-list``'s
job, and writing the file is the handler's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

__all__ = [
    "AUX_REEL",
    "FRAME_RATES",
    "MAX_EVENTS",
    "TRACKS",
    "EdlClip",
    "EdlWriteError",
    "frames_to_timecode",
    "ms_to_frames",
    "reel_name",
    "render_edl",
    "timecode_to_frames",
]

#: Frame rate name → (timecode frames per second, true rate). The same table
#: ``edl-parse`` reads with; a test holds the two equal.
FRAME_RATES: dict[str, tuple[int, Fraction]] = {
    "23.976": (24, Fraction(24000, 1001)),
    "24": (24, Fraction(24)),
    "25": (25, Fraction(25)),
    "29.97": (30, Fraction(30000, 1001)),
    "30": (30, Fraction(30)),
    "48": (48, Fraction(48)),
    "50": (50, Fraction(50)),
    "59.94": (60, Fraction(60000, 1001)),
    "60": (60, Fraction(60)),
}

#: Frame numbers dropped each minute (except every tenth), by timecode rate.
_DROPPED_PER_MINUTE = {30: 2, 60: 4}

#: The rates drop-frame timecode exists for.
DROP_FRAME_RATES = ("29.97", "59.94")

#: CMX3600 numbers events with three digits.
MAX_EVENTS = 999

#: The reel of a source known only by its clip name.
AUX_REEL = "AX"

#: Reel names that mean "no source"; a real source must never be written as one.
_BLACK_REELS = frozenset({"BL", "BLK", "BLACK"})

#: The track fields CMX3600 defines: video, audio 1, audio 2, both audio, audio 1 with
#: video, both audio with video.
TRACKS = ("V", "A", "A2", "AA", "B", "AA/V")

_TIMECODE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})([:;.])(\d{2})$")
_REEL = re.compile(r"^[A-Z0-9_]{1,8}$")
_LINE_END = "\r\n"


class EdlWriteError(ValueError):
    """The clips cannot be written as a CMX3600 list without guessing."""


@dataclass(frozen=True)
class EdlClip:
    """One clip of the cut, in milliseconds on its source."""

    name: str
    source_start_ms: int
    source_end_ms: int
    #: The source's own timecode at its first frame, or ``None`` for 00:00:00:00.
    source_timecode: str | None = None
    reel: str | None = None
    source_file: str | None = None


def ms_to_frames(ms: int, rate: Fraction) -> int:
    """The frame count nearest ``ms`` at the true rate."""
    return round(Fraction(ms) * rate / 1000)


def timecode_to_frames(timecode: str, fps: int, *, drop_frame: bool) -> int:
    """Frames since 00:00:00:00 for ``HH:MM:SS:FF`` (``;`` marks drop frame)."""
    match = _TIMECODE.match(str(timecode).strip())
    if match is None:
        raise EdlWriteError(f"{timecode!r} is not a HH:MM:SS:FF timecode")
    hours, minutes, seconds, separator, frames = match.groups()
    hh, mm, ss, ff = int(hours), int(minutes), int(seconds), int(frames)
    if mm > 59 or ss > 59 or ff >= fps:
        raise EdlWriteError(f"{timecode!r} is out of range at {fps} frames per second")
    total = ((hh * 60 + mm) * 60 + ss) * fps + ff
    dropped = _DROPPED_PER_MINUTE.get(fps)
    if (drop_frame or separator == ";") and dropped:
        total_minutes = hh * 60 + mm
        total -= dropped * (total_minutes - total_minutes // 10)
    return total


def frames_to_timecode(frames: int, fps: int, *, drop_frame: bool) -> str:
    """``HH:MM:SS:FF`` for a frame count; drop frame is written ``HH:MM:SS;FF``.

    Raises:
        EdlWriteError: the count is negative or runs past 23:59:59 of timecode.
    """
    if frames < 0:
        raise EdlWriteError("a timecode cannot be before 00:00:00:00")
    dropped = _DROPPED_PER_MINUTE.get(fps) if drop_frame else None
    number = frames
    if dropped:
        # Put back the frame numbers the count skipped: `dropped` at the start of every
        # minute except each tenth.
        per_minute = fps * 60 - dropped
        per_ten_minutes = fps * 600 - dropped * 9
        tens, rest = divmod(frames, per_ten_minutes)
        number += dropped * 9 * tens
        if rest >= fps * 60:
            number += dropped * ((rest - fps * 60) // per_minute + 1)
    seconds, ff = divmod(number, fps)
    minutes, ss = divmod(seconds, 60)
    hh, mm = divmod(minutes, 60)
    if hh > 23:
        raise EdlWriteError("the list runs past 23:59:59 of timecode; split it or start earlier")
    return f"{hh:02d}:{mm:02d}:{ss:02d}{';' if dropped else ':'}{ff:02d}"


def reel_name(value: str | None) -> str:
    """The reel field for a source: its reel when CMX3600 can carry it, else ``AX``.

    A reel is at most eight letters, digits or underscores. Anything else (a long roll
    name, a name with spaces) cannot be written without changing it, and a changed reel
    names a different roll, so the source is written as auxiliary and found by its clip
    name. A reel that spells black is never written: it would read as no source.
    """
    reel = str(value or "").strip().upper()
    if not _REEL.match(reel) or reel in _BLACK_REELS or reel in ("AX", "AUX"):
        return AUX_REEL
    return reel


def _one_line(value: str | None) -> str:
    """A name as one comment line: no line breaks, no control characters."""
    return " ".join("".join(c if c.isprintable() else " " for c in str(value or "")).split())


def render_edl(
    clips: list[EdlClip],
    *,
    title: str,
    frame_rate: str,
    drop_frame: bool = False,
    record_start: str = "01:00:00:00",
    track: str = "V",
) -> tuple[str, dict[str, object]]:
    """The list's text, and what was written: events, frames, and the cut's first and
    last timecode.

    Raises:
        EdlWriteError: no clips, too many, an empty or reversed range, a timecode that is
            not one at this rate, drop frame at a rate that has none, or an unknown track.
    """
    if frame_rate not in FRAME_RATES:
        raise EdlWriteError(f"frame rate {frame_rate!r} is not one of {', '.join(FRAME_RATES)}")
    if drop_frame and frame_rate not in DROP_FRAME_RATES:
        raise EdlWriteError(
            f"drop frame exists only at {' and '.join(DROP_FRAME_RATES)}, not {frame_rate}"
        )
    if track not in TRACKS:
        raise EdlWriteError(f"track {track!r} is not one of {', '.join(TRACKS)}")
    if not clips:
        raise EdlWriteError("there are no clips to write")
    if len(clips) > MAX_EVENTS:
        raise EdlWriteError(
            f"{len(clips)} clips; a CMX3600 list numbers at most {MAX_EVENTS} events. "
            "Split it (one list per reel)."
        )
    fps, rate = FRAME_RATES[frame_rate]
    cursor = timecode_to_frames(record_start, fps, drop_frame=drop_frame)
    first = cursor

    def tc(frames: int) -> str:
        return frames_to_timecode(frames, fps, drop_frame=drop_frame)

    lines = [
        f"TITLE: {_one_line(title) or 'UNTITLED'}",
        f"FCM: {'DROP FRAME' if drop_frame else 'NON-DROP FRAME'}",
        "",
    ]
    for number, clip in enumerate(clips, start=1):
        name = _one_line(clip.name)
        if not name:
            raise EdlWriteError(f"clip {number} has no name")
        if clip.source_start_ms < 0 or clip.source_end_ms <= clip.source_start_ms:
            raise EdlWriteError(
                f"clip {number} ({name}) needs 0 <= start < end, got "
                f"{clip.source_start_ms} to {clip.source_end_ms} ms"
            )
        try:
            origin = (
                timecode_to_frames(clip.source_timecode, fps, drop_frame=drop_frame)
                if clip.source_timecode
                else 0
            )
        except EdlWriteError as exc:
            raise EdlWriteError(
                f"clip {number} ({name}): its source timecode {exc}. Write the list at "
                "the sources' frame rate."
            ) from exc
        start = ms_to_frames(clip.source_start_ms, rate)
        # At least one frame: a range shorter than a frame still places its source.
        length = max(1, ms_to_frames(clip.source_end_ms, rate) - start)
        source_in = origin + start
        lines.append(
            f"{number:03d}  {reel_name(clip.reel):<8} {track:<5} C        "
            f"{tc(source_in)} {tc(source_in + length)} {tc(cursor)} {tc(cursor + length)}"
        )
        lines.append(f"* FROM CLIP NAME: {name}")
        source_file = _one_line(clip.source_file)
        if source_file:
            lines.append(f"* SOURCE FILE: {source_file}")
        cursor += length
    facts: dict[str, object] = {
        "events": len(clips),
        "frames": cursor - first,
        "duration_ms": round(Fraction(cursor - first) * 1000 / rate),
        "record_start": tc(first),
        "record_end": tc(cursor),
    }
    return _LINE_END.join(lines) + _LINE_END, facts
