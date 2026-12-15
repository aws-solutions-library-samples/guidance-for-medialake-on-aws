"""CMX3600 edit decision lists — read, with nothing guessed.

An EDL is the editor's statement of which span of which source lands where in the cut:

    TITLE: EXAMPLE FEATURE REEL 1
    FCM: NON-DROP FRAME
    001  A001C003 V     C        01:00:10:00 01:00:15:00 01:00:00:00 01:00:05:00
    * FROM CLIP NAME: A001C003_220101_R1AB.MOV
    002  A001C003 V     C        01:00:15:00 01:00:15:00 01:00:05:00 01:00:05:00
    002  B002C001 V     D    024 01:02:20:00 01:02:23:00 01:00:05:00 01:00:08:00
    * FROM CLIP NAME: A001C003_220101_R1AB.MOV
    * TO CLIP NAME: B002C001.MOV
    M2   B002C001       048.0                01:02:20:00

Each event line is ``event reel track edit [transition] src-in src-out rec-in rec-out``. A
dissolve is TWO lines with one event number — the outgoing source's cut, then the incoming
source with the transition — so ``FROM CLIP NAME`` names the first and ``TO CLIP NAME`` the
second. ``M2`` changes an event's playback speed (in frames per second at the list's rate).
``BL`` is black and has no source; ``AX`` is an auxiliary source known only by clip name.

Timecode is converted to frames under the list's ``FCM`` (drop frame only at 29.97 and
59.94), and frames to milliseconds at the true rate (24000/1001 for 23.976). Record times
become offsets from the cut's first frame; source times stay in the source's own timecode.

Pure: text in, events out. Resolving reels and clip names to assets is the handler's job.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import PurePosixPath

__all__ = [
    "BLACK_REELS",
    "FRAME_RATES",
    "EdlEvent",
    "EdlList",
    "EdlParseError",
    "frames_to_ms",
    "parse_edl",
    "timecode_to_frames",
]

#: Frame rate name → (timecode frames per second, true rate). The timecode counts whole
#: frames per second; the media runs at the true rate.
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

#: Drop-frame timecode exists only for the NTSC rates: frames dropped per minute, except
#: every tenth minute.
_DROPPED_PER_MINUTE = {30: 2, 60: 4}

#: Reel names that mean "no source".
BLACK_REELS = frozenset({"BL", "BLK", "BLACK"})
_AUX_REELS = frozenset({"AX", "AUX"})

_TIMECODE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})([:;.])(\d{2})$")
_COMMENT = re.compile(
    r"^\*\s*(FROM CLIP NAME|TO CLIP NAME|SOURCE FILE|CLIP NAME)\s*:\s*(.*)$", re.I
)


class EdlParseError(ValueError):
    """The text is not a CMX3600 list this reader can trust."""


@dataclass
class EdlEvent:
    """One event line, with what the comments and speed lines after it said."""

    number: str
    reel: str
    track: str
    edit_type: str
    source_in: int
    source_out: int
    record_in: int
    record_out: int
    line: int
    transition_frames: int | None = None
    clip_name: str | None = None
    source_file: str | None = None
    #: Playback speed as a factor of normal (2.0 = twice as fast, negative = reverse).
    speed: float | None = None

    @property
    def is_black(self) -> bool:
        return self.reel.upper() in BLACK_REELS

    @property
    def is_aux(self) -> bool:
        return self.reel.upper() in _AUX_REELS

    @property
    def record_frames(self) -> int:
        return self.record_out - self.record_in

    def lookups(self) -> list[tuple[str, str]]:
        """``(identifier scope, value)`` to find this event's source by, best first: the
        clip name, then the file, then the reel (a reel names a roll, so it is the weakest)."""
        found: list[tuple[str, str]] = []
        if self.clip_name:
            found.append(("clip-name", self.clip_name))
            # "A001C003.MOV" names a file: registration's clip name for it is the stem.
            stem = PurePosixPath(self.clip_name).stem
            if stem and stem != self.clip_name:
                found.append(("clip-name", stem))
                found.append(("filename", self.clip_name))
        if self.source_file:
            basename = PurePosixPath(self.source_file.replace("\\", "/")).name
            found.append(("filename", basename))
            stem = PurePosixPath(basename).stem
            if stem:
                found.append(("clip-name", stem))
        if not self.is_black and not self.is_aux:
            found.append(("reel", self.reel))
        return [pair for i, pair in enumerate(found) if pair[1] and pair not in found[:i]]


@dataclass
class EdlList:
    """A parsed list."""

    title: str | None
    drop_frame: bool
    events: list[EdlEvent] = field(default_factory=list)
    #: Lines this reader did not understand — reported, never silently dropped.
    skipped_lines: list[tuple[int, str]] = field(default_factory=list)


def _drop_rate(fps: int) -> int | None:
    return _DROPPED_PER_MINUTE.get(fps)


def timecode_to_frames(timecode: str, fps: int, *, drop_frame: bool) -> int:
    """Frames since 00:00:00:00 for ``HH:MM:SS:FF`` (``;`` marks drop frame)."""
    match = _TIMECODE.match(timecode.strip())
    if match is None:
        raise EdlParseError(f"{timecode!r} is not a HH:MM:SS:FF timecode")
    hours, minutes, seconds, separator, frames = match.groups()
    hh, mm, ss, ff = int(hours), int(minutes), int(seconds), int(frames)
    if mm > 59 or ss > 59 or ff >= fps:
        raise EdlParseError(f"{timecode!r} is out of range at {fps} frames per second")
    total = ((hh * 60 + mm) * 60 + ss) * fps + ff
    dropped = _drop_rate(fps)
    if (drop_frame or separator == ";") and dropped:
        total_minutes = hh * 60 + mm
        total -= dropped * (total_minutes - total_minutes // 10)
    return total


def frames_to_ms(frames: int, rate: Fraction) -> int:
    """Milliseconds for a frame count at the true rate, rounded to the nearest."""
    return round(Fraction(frames) * 1000 / rate)


def parse_edl(text: str, *, frame_rate: str) -> EdlList:
    """Read a CMX3600 list. ``frame_rate`` is one of :data:`FRAME_RATES`' names."""
    if frame_rate not in FRAME_RATES:
        raise EdlParseError(f"frame rate {frame_rate!r} is not one of {', '.join(FRAME_RATES)}")
    fps, _rate = FRAME_RATES[frame_rate]
    parsed = EdlList(title=None, drop_frame=False)
    last_number: str | None = None
    for index, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("TITLE:"):
            parsed.title = line.split(":", 1)[1].strip() or None
            continue
        if upper.startswith("FCM:"):
            mode = upper.split(":", 1)[1].strip()
            parsed.drop_frame = mode.startswith("DROP")
            continue
        if line.startswith("*"):
            _comment(parsed, line, last_number)
            continue
        if upper.startswith("M2"):
            _speed(parsed, line, fps, last_number, index)
            continue
        event = _event(line, index, fps, parsed.drop_frame)
        if event is None:
            parsed.skipped_lines.append((index, line))
            continue
        parsed.events.append(event)
        last_number = event.number
    return parsed


def _event(line: str, index: int, fps: int, drop_frame: bool) -> EdlEvent | None:
    tokens = line.split()
    if len(tokens) < 8 or not tokens[0].isdigit():
        return None
    timecodes = tokens[-4:]
    if not all(_TIMECODE.match(tc) for tc in timecodes):
        return None
    middle = tokens[3:-4]
    if not middle:
        return None
    edit_type = middle[0].upper()
    transition = None
    if len(middle) > 1 and middle[-1].isdigit():
        transition = int(middle[-1])
        edit_type = " ".join(middle[:-1]).upper()
    elif len(middle) > 1:
        edit_type = " ".join(middle).upper()
    source_in, source_out, record_in, record_out = (
        timecode_to_frames(tc, fps, drop_frame=drop_frame) for tc in timecodes
    )
    return EdlEvent(
        number=tokens[0],
        reel=tokens[1],
        track=tokens[2].upper(),
        edit_type=edit_type,
        source_in=source_in,
        source_out=source_out,
        record_in=record_in,
        record_out=record_out,
        line=index,
        transition_frames=transition,
    )


def _comment(parsed: EdlList, line: str, number: str | None) -> None:
    match = _COMMENT.match(line)
    if match is None or number is None:
        return
    key, value = match.group(1).upper(), match.group(2).strip()
    if not value:
        return
    same = [e for e in parsed.events if e.number == number]
    if key in ("FROM CLIP NAME", "CLIP NAME"):
        # The first line of the event — the outgoing source of a dissolve pair.
        target = next((e for e in same if e.clip_name is None), same[0])
        target.clip_name = target.clip_name or value
    elif key == "TO CLIP NAME":
        same[-1].clip_name = value
    elif key == "SOURCE FILE":
        target = next((e for e in reversed(same) if e.source_file is None), same[-1])
        target.source_file = value


def _speed(parsed: EdlList, line: str, fps: int, number: str | None, index: int) -> None:
    tokens = line.split()
    if len(tokens) < 3 or number is None:
        parsed.skipped_lines.append((index, line))
        return
    reel = tokens[1]
    try:
        fps_played = float(tokens[2])
    except ValueError:
        parsed.skipped_lines.append((index, line))
        return
    factor = round(fps_played / fps, 4)
    targets = [e for e in parsed.events if e.number == number and e.reel == reel]
    if not targets:
        parsed.skipped_lines.append((index, line))
        return
    for event in targets:
        event.speed = None if factor == 1.0 else factor
