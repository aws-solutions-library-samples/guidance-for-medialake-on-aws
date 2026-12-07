"""Track durations from an MP4/MOV index (``moov``), read through byte ranges.

The proxy pads a video track that ends before its audio with black frames, as the
MediaConvert proxy does (``PadVideo: BLACK``). FFmpeg's ``tpad`` filter needs to know how
much to add before the encode starts, and the encode starts while the upload is still
arriving, so the durations come from the index rather than from probing the whole file.
A streamed source has its ``moov`` first, so this reads only the first few hundred KB.

Durations are the track header's (``tkhd``), in the movie timescale (``mvhd``): by the
ISO BMFF rules that is the track's presentation length, edit lists included.
"""

from __future__ import annotations

import struct
from collections.abc import Callable
from dataclasses import dataclass

# (offset, size) -> bytes. May block until the bytes exist; may return fewer at the end.
ReadFn = Callable[[int, int], bytes]

_CONTAINERS = {b"trak", b"mdia"}
_MAX_MOOV_BYTES = 64 * 1024 * 1024
_MAX_TOP_LEVEL_BOXES = 64


@dataclass(frozen=True)
class TrackDurations:
    video_seconds: float | None
    audio_seconds: float | None

    def video_shortfall(self) -> float:
        """Seconds of black video needed for the video to last as long as the audio."""
        if self.video_seconds is None or self.audio_seconds is None:
            return 0.0
        return max(0.0, self.audio_seconds - self.video_seconds)


def _box_header(data: bytes, pos: int) -> tuple[int, bytes, int] | None:
    """(size, type, header length) of the box at ``pos``, or None if it is truncated."""
    if pos + 8 > len(data):
        return None
    size, kind = struct.unpack(">I4s", data[pos : pos + 8])
    if size == 1:
        if pos + 16 > len(data):
            return None
        return struct.unpack(">Q", data[pos + 8 : pos + 16])[0], kind, 16
    if size == 0:
        return len(data) - pos, kind, 8
    return size, kind, 8


def _children(data: bytes, start: int, end: int):
    pos = start
    while pos < end:
        header = _box_header(data, pos)
        if header is None or header[0] < header[2]:
            return
        size, kind, hlen = header
        yield kind, pos + hlen, min(pos + size, end)
        pos += size


def _full_box_time(data: bytes, start: int, *, timescale_first: bool) -> tuple[int, int]:
    """(timescale, duration) of mvhd (timescale_first) or tkhd (duration only, ts=0)."""
    version = data[start]
    body = start + 4
    if timescale_first:  # mvhd: created, modified, timescale, duration
        if version == 1:
            return struct.unpack(">IQ", data[body + 16 : body + 28])
        return struct.unpack(">II", data[body + 8 : body + 16])
    # tkhd: created, modified, track_ID, reserved, duration
    if version == 1:
        return 0, struct.unpack(">Q", data[body + 24 : body + 32])[0]
    return 0, struct.unpack(">I", data[body + 16 : body + 20])[0]


def _handler_type(data: bytes, start: int, end: int) -> bytes | None:
    for kind, s, e in _children(data, start, end):
        if kind == b"hdlr" and e - s >= 12:
            return data[s + 8 : s + 12]
    return None


def parse_moov(moov: bytes) -> TrackDurations:
    """Durations of the first video and first audio track in a ``moov`` box body."""
    timescale = 0
    video = audio = None
    for kind, s, e in _children(moov, 0, len(moov)):
        if kind == b"mvhd":
            timescale, _ = _full_box_time(moov, s, timescale_first=True)
        elif kind == b"trak":
            duration = None
            handler = None
            for child, cs, ce in _children(moov, s, e):
                if child == b"tkhd":
                    _, duration = _full_box_time(moov, cs, timescale_first=False)
                elif child == b"mdia":
                    handler = _handler_type(moov, cs, ce)
            if duration is None or handler is None or not timescale:
                continue
            # A fragmented source's moov carries no sample durations (0 or all-ones).
            if duration in (0, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
                continue
            seconds = duration / timescale
            if handler == b"vide" and video is None:
                video = seconds
            elif handler == b"soun" and audio is None:
                audio = seconds
    return TrackDurations(video, audio)


def read_durations(read: ReadFn) -> TrackDurations:
    """Find the top-level ``moov`` with ranged reads and parse its track durations."""
    pos = 0
    for _ in range(_MAX_TOP_LEVEL_BOXES):
        head = read(pos, 16)
        if len(head) < 8:
            break
        size, kind = struct.unpack(">I4s", head[:8])
        hlen = 8
        if size == 1:
            if len(head) < 16:
                break
            size, hlen = struct.unpack(">Q", head[8:16])[0], 16
        # Stop at the media data: walking past it would wait for the end of the upload,
        # and a source streamed here has its index first anyway. Size 0 means "to the
        # end of the file", so nothing follows it either.
        if kind == b"mdat" or size == 0 or size < hlen:
            break
        if kind == b"moov":
            if size > _MAX_MOOV_BYTES:
                break
            return parse_moov(read(pos + hlen, size - hlen))
        pos += size
    return TrackDurations(None, None)
