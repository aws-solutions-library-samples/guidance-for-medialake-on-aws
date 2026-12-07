"""Padded audio stems for transcription, cut from the encode's continuous ADTS audio.

The encode writes its AAC audio once more, as a raw ADTS stream (``audio.aac``), through
the same ``tee``. ADTS is self-framing: every frame starts with a header that carries its
own length, and an AAC-LC frame is exactly 1024 samples at the forced sample rate. So the
stream can be indexed by frame number as it grows, and frame ``n`` starts at
``(n - 1) * 1024 / rate`` seconds of source time (frame 0 is the encoder's priming frame,
1024 samples of lead-in before the source's first sample).

A stem for transcript chunk ``k`` covers the chunk's own slice ``[k*C, (k+1)*C)`` plus
``lead`` seconds before and ``tail`` seconds after, cut on frame boundaries by byte range
(no decode, no re-encode) and remuxed into an ``.m4a`` that Amazon Transcribe accepts.
It is ready as soon as the encode has written the frames past its tail, about ``tail``
seconds of media after the slice ends, not when the next analysis clip closes.

The consumer keeps only the cues that START inside the slice, so a line spoken across a
boundary is published once, by the chunk it starts in; the tail is what lets that chunk
hear the end of it.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

SAMPLES_PER_FRAME = 1024


@dataclass(frozen=True)
class Stem:
    index: int
    path: Path
    #: Where the stem's first sample sits on the source timeline (ms).
    offset_ms: int
    #: The slice this stem's transcript is published as (ms, end exclusive).
    slice_start_ms: int
    slice_end_ms: int
    final: bool


class AdtsIndex:
    """Byte offsets of every complete ADTS frame in a growing file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.offsets: list[int] = []  # byte offset of frame n
        self.blocks: list[int] = []  # raw data blocks in frame n (1 for ffmpeg's encoder)
        self._end = 0  # byte offset after the last complete frame

    def refresh(self) -> None:
        if not self.path.exists():
            return
        with self.path.open("rb") as f:
            f.seek(self._end)
            data = f.read()
        pos = 0
        while pos + 7 <= len(data):
            b = data[pos : pos + 7]
            if b[0] != 0xFF or (b[1] & 0xF0) != 0xF0:
                raise ValueError(f"ADTS sync lost at byte {self._end + pos}")
            length = ((b[3] & 0x03) << 11) | (b[4] << 3) | (b[5] >> 5)
            if length < 7:
                raise ValueError(f"ADTS frame of length {length} at byte {self._end + pos}")
            if pos + length > len(data):
                break  # the frame is still being written
            self.offsets.append(self._end + pos)
            self.blocks.append((b[6] & 0x03) + 1)
            pos += length
        self._end += pos

    @property
    def frames(self) -> int:
        return len(self.offsets)

    @property
    def end_offset(self) -> int:
        return self._end

    def frame_at_ms(self, ms: float, rate: int) -> int:
        """The first frame whose start is at or after ``ms`` of source time."""
        # frame n starts at (n - 1) * 1024 / rate s; blocks are 1 per frame here.
        n = int(-(-(ms * rate) // (1000 * SAMPLES_PER_FRAME))) + 1  # ceil
        return max(0, n)

    def frame_start_ms(self, n: int, rate: int) -> int:
        return max(0, round((n - 1) * SAMPLES_PER_FRAME * 1000 / rate))

    def duration_ms(self, rate: int) -> int:
        return self.frame_start_ms(self.frames, rate)


def remux_to_m4a(ffmpeg: str, aac: Path, out: Path) -> None:
    subprocess.run(  # noqa: S603 - argv list
        [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "aac",
            "-i",
            str(aac),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(out),
        ],
        check=True,
        capture_output=True,
    )


class StemCutter:
    """Cut each chunk's padded stem as soon as the audio past its tail is written."""

    def __init__(
        self,
        workdir: Path,
        *,
        chunk_seconds: int,
        lead_seconds: float,
        tail_seconds: float,
        rate: int,
        ffmpeg: str,
    ) -> None:
        self.workdir = workdir
        self.index = AdtsIndex(workdir / "audio.aac")
        self.chunk_ms = chunk_seconds * 1000
        self.lead_ms = int(lead_seconds * 1000)
        self.tail_ms = int(tail_seconds * 1000)
        self.rate = rate
        self.ffmpeg = ffmpeg
        self.next_index = 0

    def ready(self, *, final: bool = False) -> list[Stem]:
        """Every stem that can be cut now; with ``final`` the rest, the last one short."""
        self.index.refresh()
        written = self.index.duration_ms(self.rate)
        out: list[Stem] = []
        while True:
            k = self.next_index
            start, end = k * self.chunk_ms, (k + 1) * self.chunk_ms
            last = False
            if final:
                if start >= written:
                    break
                if end >= written:
                    end, last = written, True
            elif written < end + self.tail_ms:
                break
            first = self.index.frame_at_ms(max(0, start - self.lead_ms), self.rate)
            stop = (
                self.index.frames
                if last
                else min(self.index.frames, self.index.frame_at_ms(end + self.tail_ms, self.rate))
            )
            if stop <= first:
                break
            out.append(self._cut(k, first, stop, start, end, last))
            self.next_index += 1
            if last:
                break
        return out

    def _cut(self, k: int, first: int, stop: int, s_start: int, s_end: int, final: bool) -> Stem:
        begin = self.index.offsets[first]
        end = self.index.offsets[stop] if stop < self.index.frames else self.index.end_offset
        with self.index.path.open("rb") as f:
            f.seek(begin)
            data = f.read(end - begin)
        raw = self.workdir / f"stem_{k:05d}.aac"
        raw.write_bytes(data)
        m4a = self.workdir / f"stem_{k:05d}.m4a"
        remux_to_m4a(self.ffmpeg, raw, m4a)
        raw.unlink(missing_ok=True)
        return Stem(
            index=k,
            path=m4a,
            offset_ms=self.index.frame_start_ms(first, self.rate),
            slice_start_ms=s_start,
            slice_end_ms=s_end,
            final=final,
        )
