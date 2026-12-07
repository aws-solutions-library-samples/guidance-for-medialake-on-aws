"""Per-speaker audio channels: the segment maths and the WAV rewrite.

Pure functions over plain types and file paths. No AWS, no middleware — this is the part
worth testing exhaustively, and it must stay runnable in a unit test against a WAV built
in a few lines.

WHAT A "SPEAKER CHANNEL" IS HERE, AND WHY IT IS NOT A CONCATENATION

One file per speaker, the SAME DURATION as the source, carrying that speaker's audio where
they speak and silence everywhere else. m2cv6 calls this ``channel_mode: "aligned"`` and it
is the only mode either side implements.

Concatenating a speaker's clips instead would produce a shorter file, and every timecode in
the transcript, the VTT and the speakers side-car would then be wrong for it — the whole
point of these files is that a player can sync them against the same timeline as the
original. Aligned output keeps one clock for everything.

WHY THE GAPS ARE MERGED BEFORE SILENCING

Adjacent sentences from one speaker are separated by breaths and short pauses. Silencing
those gaps chops a continuous utterance into fragments and makes the result sound gated
rather than isolated. m2cv6 merges at ``merge_gap_sec: 0.5``, and the manifest records the
sentence count and the merged segment count separately so the collapse is visible: on the
parity clip SPEAKER_00's 4 sentences became 2 segments and SPEAKER_01's 8 became 4.

WHY THERE IS A FADE

A hard cut from silence to full amplitude mid-waveform is a step discontinuity, which is
audible as a click on every segment edge — two per segment, so a 40-segment programme
clicks 80 times. A short ramp removes it. m2cv6 uses ``fade_ms: 10.0`` and the ramp is
applied INSIDE the segment, so it costs a few milliseconds of that speaker's own audio
rather than leaking audio from the silence either side.

"""

from __future__ import annotations

import array
import wave
from dataclasses import dataclass
from typing import Any, Final

__all__ = [
    "CHANNEL_MODE_ALIGNED",
    "CHANNEL_MODE_COMPACT",
    "CHANNEL_MODES",
    "DEFAULT_COMPACT_GAP_SEC",
    "DEFAULT_FADE_MS",
    "DEFAULT_MERGE_GAP_SEC",
    "Segment",
    "SpeakerChannelError",
    "SpeakerStats",
    "group_segments",
    "merge_segments",
    "write_speaker_channel",
    "write_speaker_channel_compact",
]

#: m2cv6's default. The channel keeps the asset's own timeline: the speaker's audio sits
#: where they spoke and everything else is silence, so the file lines up sample-for-sample
#: with the source and with every other speaker's channel.
CHANNEL_MODE_ALIGNED: Final = "aligned"

#: m2cv6's alternative. Only the speaker's speech, concatenated with a short gap, so the
#: file is as long as they actually spoke rather than as long as the programme. A
#: ``time_map`` is emitted alongside it because the compact timeline is otherwise
#: unrelatable to the transcript — that map is the ONLY way back to asset time.
CHANNEL_MODE_COMPACT: Final = "compact"

#: Both of m2cv6's modes, so an unsupported value is refused by name instead of silently
#: producing aligned output.
CHANNEL_MODES: Final = (CHANNEL_MODE_ALIGNED, CHANNEL_MODE_COMPACT)

#: m2cv6's ``compact_gap_sec``. Silence inserted between two non-adjacent segments in
#: compact mode, so concatenated speech does not run together into one breathless take.
DEFAULT_COMPACT_GAP_SEC: Final = 0.1

#: m2cv6's ``merge_gap_sec``. Two segments of one speaker closer than this become one.
DEFAULT_MERGE_GAP_SEC: Final = 0.5

#: m2cv6's ``fade_ms``. Ramp length at each segment edge.
DEFAULT_FADE_MS: Final = 10.0

#: Frames per read/write block. Bounds memory independently of the file's length: a
#: two-hour 48 kHz stereo WAV is 1.4 GB and is never held whole.
_BLOCK_FRAMES: Final = 1 << 16

#: `array` typecodes by sample width, and the value that means silence for each.
#:
#: 8-bit WAV is UNSIGNED with a midpoint of 128 — writing zeros into it produces
#: full-scale negative DC, not silence, which is the kind of mistake that is inaudible in
#: a unit test on a synthetic tone and very audible on real audio.
_FORMATS: Final[dict[int, tuple[str, int]]] = {
    1: ("B", 128),
    2: ("h", 0),
    4: ("i", 0),
}


class SpeakerChannelError(ValueError):
    """The audio or the segments cannot produce a speaker channel."""


@dataclass(frozen=True)
class Segment:
    """One contiguous span of a single speaker, in seconds."""

    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass(frozen=True)
class TimeMapEntry:
    """One compact segment's place in both timelines.

    Field names are m2cv6's (``original_start`` / ``original_end`` / ``compact_start`` /
    ``compact_end``) because this map is published in the manifest and is what a consumer
    uses to relate a compact channel back to the transcript.
    """

    original_start: float
    original_end: float
    compact_start: float
    compact_end: float

    def to_payload(self) -> dict[str, float]:
        return {
            "original_start": round(self.original_start, 3),
            "original_end": round(self.original_end, 3),
            "compact_start": round(self.compact_start, 3),
            "compact_end": round(self.compact_end, 3),
        }


@dataclass(frozen=True)
class SpeakerStats:
    """What writing one channel established about it.

    ``num_sentences`` is deliberately absent: this function is handed already-merged
    segments, so the only sentence count it could report is the merged one, under a name
    that says otherwise. The caller holds the unmerged rows and reports that itself.

    ``sample_rate`` and ``source_duration_sec`` describe the written file, and are carried
    out so the manifest can state them without a reader having to open a WAV to find out.
    """

    num_segments: int
    total_speech_sec: float
    sample_rate: int
    source_duration_sec: float


def group_segments(utterances: Any) -> dict[str, list[Segment]]:
    """Labelled utterances → per-speaker segments, in time order.

    Reads ``cluster-speakers``' output rows: ``{id, start, end, speaker_id}``.

    An utterance with an EMPTY ``speaker_id`` is skipped rather than assigned anywhere. It
    is a sentence whose cluster was dissolved for being too small, so its speaker is
    genuinely unknown — putting it in one speaker's channel would attribute someone's voice
    to a person who may not have said it, and putting it in every channel would do so
    repeatedly. It stays in the transcript, which is where an unattributed sentence belongs.

    Raises:
        SpeakerChannelError: If the rows are not a list, or a labelled row carries no
            usable start/end. A missing time cannot be defaulted: 0.0 would silence the
            speaker's real audio and place a segment at the head of the file.
    """
    if not isinstance(utterances, list):
        raise SpeakerChannelError(
            f"utterances must be a list of labelled rows, got {type(utterances).__name__}"
        )
    by_speaker: dict[str, list[Segment]] = {}
    for index, row in enumerate(utterances):
        if not isinstance(row, dict):
            raise SpeakerChannelError(f"utterances[{index}] is not an object")
        speaker = str(row.get("speaker_id") or "")
        if not speaker:
            continue
        try:
            start = float(row["start"])
            end = float(row["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise SpeakerChannelError(
                f"utterances[{index}] (speaker {speaker!r}) has no usable start/end: "
                f"{exc}. A segment with no time cannot be placed in the output."
            ) from exc
        if end <= start:
            continue
        by_speaker.setdefault(speaker, []).append(Segment(start=start, end=end))
    for segments in by_speaker.values():
        segments.sort(key=lambda s: (s.start, s.end))
    return by_speaker


def merge_segments(segments: list[Segment], *, merge_gap_sec: float) -> list[Segment]:
    """Join segments separated by at most ``merge_gap_sec``, and absorb overlaps.

    Overlaps are absorbed rather than treated as an error: two sentences of the same
    speaker can overlap by a few milliseconds after independent boundary rounding, and that
    is not a fault worth failing a whole asset over.
    """
    if not segments:
        return []
    ordered = sorted(segments, key=lambda s: (s.start, s.end))
    merged = [ordered[0]]
    for segment in ordered[1:]:
        last = merged[-1]
        if segment.start - last.end <= merge_gap_sec:
            if segment.end > last.end:
                merged[-1] = Segment(start=last.start, end=segment.end)
            continue
        merged.append(segment)
    return merged


def _frame_spans(
    segments: list[Segment], *, frame_rate: int, total_frames: int
) -> list[tuple[int, int]]:
    """Segments in seconds → DISJOINT half-open frame ranges, clamped to the file.

    Clamped rather than refused: a segment can end a hair past the last frame after the
    segmenter's own rounding, and failing an entire asset over a sub-millisecond overhang
    at the tail would be worse than trimming it.

    Overlaps are coalesced here rather than assumed absent. The handler always merges
    first, so in the pipeline they cannot overlap — but this function is also the one that
    decides the reported speech total, and summing overlapping spans DOUBLE-COUNTS: two
    segments of 0–3 s and 1–2 s reported 4.0 seconds of speech in a 3-second file. Making
    the ranges disjoint here means the gain lookup, the block fast-paths and the statistic
    all read the same geometry, instead of three places each having to remember to merge.
    """
    raw: list[tuple[int, int]] = []
    for segment in segments:
        start = max(0, int(segment.start * frame_rate))
        end = min(total_frames, int(round(segment.end * frame_rate)))
        if end > start:
            raw.append((start, end))
    if not raw:
        return []
    raw.sort()
    spans = [raw[0]]
    for start, end in raw[1:]:
        last_start, last_end = spans[-1]
        if start <= last_end:
            spans[-1] = (last_start, max(last_end, end))
            continue
        spans.append((start, end))
    return spans


def _gain_at(frame: int, spans: list[tuple[int, int]], fade_frames: int) -> float:
    """Gain for one frame: 0 outside every span, ramped near a span's edges, else 1.

    Linear rather than raised-cosine. Over 10 ms either is inaudible, and a linear ramp is
    the one a reader can verify by hand against the test's expectations.
    """
    for start, end in spans:
        if not (start <= frame < end):
            continue
        if fade_frames <= 0:
            return 1.0
        into = frame - start
        remaining = end - 1 - frame
        edge = min(into, remaining)
        if edge >= fade_frames:
            return 1.0
        # +1 so the first frame of a segment is not silent: a ramp that starts at 0 wastes
        # a frame and, on a one-frame segment, silences it entirely.
        return (edge + 1) / (fade_frames + 1)
    return 0.0


def write_speaker_channel(
    source_path: str,
    dest_path: str,
    segments: list[Segment],
    *,
    fade_ms: float = DEFAULT_FADE_MS,
) -> SpeakerStats:
    """Write one speaker's aligned channel, streaming the source in blocks.

    The output has the source's OWN format — sample rate, width and channel count are
    preserved, not normalised. Silencing is a per-sample operation and is indifferent to
    how many channels there are, so preserving them is both simpler and lossless.
    (m2cv6 emits mono because its source is mono; downmixing here would be a second,
    unrelated transformation applied silently.)

    Memory is bounded by ``_BLOCK_FRAMES`` regardless of the file's length. Three cases per
    block, and the fast two carry almost every block of a real programme:

    * wholly outside every segment → a precomputed silence buffer, no per-sample work;
    * wholly inside one segment and clear of its fades → the source bytes verbatim;
    * otherwise → per-sample scaling, which only boundary and fade blocks reach.

    Raises:
        SpeakerChannelError: On a sample width this cannot represent (24-bit has no
            `array` typecode) or an unreadable WAV. Refused rather than approximated: a
            silently mis-scaled channel is audible and untraceable.
    """
    with wave.open(source_path, "rb") as source:
        channels = source.getnchannels()
        width = source.getsampwidth()
        frame_rate = source.getframerate()
        total_frames = source.getnframes()

        if width not in _FORMATS:
            raise SpeakerChannelError(
                f"{width * 8}-bit PCM is not supported (widths: "
                f"{sorted(w * 8 for w in _FORMATS)}). 24-bit has no array typecode, and "
                "approximating it would rescale every sample."
            )
        if frame_rate <= 0 or channels <= 0:
            raise SpeakerChannelError(
                f"unusable WAV geometry: {channels} channel(s) at {frame_rate} Hz"
            )

        typecode, silence_value = _FORMATS[width]
        spans = _frame_spans(segments, frame_rate=frame_rate, total_frames=total_frames)
        fade_frames = max(0, int(fade_ms / 1000.0 * frame_rate))

        with wave.open(dest_path, "wb") as dest:
            dest.setnchannels(channels)
            dest.setsampwidth(width)
            dest.setframerate(frame_rate)

            silence_block = array.array(
                typecode, [silence_value] * (_BLOCK_FRAMES * channels)
            ).tobytes()

            position = 0
            while position < total_frames:
                count = min(_BLOCK_FRAMES, total_frames - position)
                raw = source.readframes(count)
                if not raw:
                    break
                block_end = position + count

                if not _overlaps(position, block_end, spans):
                    dest.writeframes(silence_block[: count * channels * width])
                    position = block_end
                    continue

                if _fully_inside_clear_of_fades(position, block_end, spans, fade_frames):
                    dest.writeframes(raw)
                    position = block_end
                    continue

                samples = array.array(typecode)
                samples.frombytes(raw)
                for offset in range(count):
                    gain = _gain_at(position + offset, spans, fade_frames)
                    if gain >= 1.0:
                        continue
                    base = offset * channels
                    if gain <= 0.0:
                        for channel in range(channels):
                            samples[base + channel] = silence_value
                        continue
                    for channel in range(channels):
                        value = samples[base + channel] - silence_value
                        samples[base + channel] = int(value * gain) + silence_value
                dest.writeframes(samples.tobytes())
                position = block_end

    return SpeakerStats(
        num_segments=len(spans),
        total_speech_sec=round(sum((e - s) / frame_rate for s, e in spans), 3),
        sample_rate=frame_rate,
        source_duration_sec=round(total_frames / frame_rate, 3),
    )


def _overlaps(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(span_start < end and span_end > start for span_start, span_end in spans)


def _fully_inside_clear_of_fades(
    start: int, end: int, spans: list[tuple[int, int]], fade_frames: int
) -> bool:
    """Is this whole block at unity gain? Then its bytes can be copied untouched."""
    return any(
        span_start + fade_frames <= start and end <= span_end - fade_frames
        for span_start, span_end in spans
    )


def write_speaker_channel_compact(
    source_path: str,
    dest_path: str,
    segments: list[Segment],
    *,
    fade_ms: float = DEFAULT_FADE_MS,
    gap_sec: float = DEFAULT_COMPACT_GAP_SEC,
) -> tuple[SpeakerStats, list[TimeMapEntry]]:
    """Write one speaker's COMPACT channel: only their speech, concatenated.

    m2cv6's ``_build_compact``. The output is as long as the speaker actually spoke rather
    than as long as the programme — on a two-hander that is roughly half the bytes, and on
    a panel where one person says three things it is a few seconds instead of an hour.

    THE TIME MAP IS NOT OPTIONAL OUTPUT. A compact channel has its own timeline, so every
    timestamp in the transcript is wrong about it. The returned entries are the only way
    back: each carries the segment's span in BOTH timelines. A compact file published
    without its map is audio nobody can align to anything, which is why this returns the
    map rather than offering it.

    Reads only the segments, seeking between them, so cost follows SPEECH rather than
    duration — the opposite of the aligned writer, which must stream every block because
    it has to emit silence for them.

    Fades are applied at each segment's own edges, as in aligned mode: a hard cut into
    speech clicks, and here the cuts are guaranteed because the silence between segments
    is discarded.

    Returns:
        ``(stats, time_map)``. ``stats.source_duration_sec`` remains the SOURCE's duration,
        not the compact file's — it describes the asset the segments came from, and a
        consumer comparing the two is exactly how compaction is detected.

    Raises:
        SpeakerChannelError: On an unsupported sample width or unusable WAV geometry, and
            on a negative gap. Same contract as the aligned writer.
    """
    if gap_sec < 0:
        raise SpeakerChannelError(
            f"compact gap {gap_sec}s is negative — a gap is inserted silence, and a "
            "negative one would have to overlap two segments"
        )

    with wave.open(source_path, "rb") as source:
        channels = source.getnchannels()
        width = source.getsampwidth()
        frame_rate = source.getframerate()
        total_frames = source.getnframes()

        if width not in _FORMATS:
            raise SpeakerChannelError(
                f"{width * 8}-bit PCM is not supported (widths: "
                f"{sorted(w * 8 for w in _FORMATS)}). 24-bit has no array typecode, and "
                "approximating it would rescale every sample."
            )
        if frame_rate <= 0 or channels <= 0:
            raise SpeakerChannelError(
                f"unusable WAV geometry: {channels} channel(s) at {frame_rate} Hz"
            )

        typecode, silence_value = _FORMATS[width]
        spans = _frame_spans(segments, frame_rate=frame_rate, total_frames=total_frames)
        fade_frames = max(0, int(fade_ms / 1000.0 * frame_rate))
        gap_frames = max(0, int(round(gap_sec * frame_rate)))

        time_map: list[TimeMapEntry] = []
        speech_frames = 0

        with wave.open(dest_path, "wb") as dest:
            dest.setnchannels(channels)
            dest.setsampwidth(width)
            dest.setframerate(frame_rate)

            gap_block = array.array(typecode, [silence_value] * (gap_frames * channels)).tobytes()

            compact_frames = 0
            for index, (span_start, span_end) in enumerate(spans):
                if index > 0 and gap_frames:
                    dest.writeframes(gap_block)
                    compact_frames += gap_frames

                source.setpos(span_start)
                remaining = span_end - span_start
                segment_start_compact = compact_frames

                # Blocked for the same reason the aligned writer is: one segment of a
                # long monologue can be minutes of audio on its own.
                position = span_start
                while remaining > 0:
                    count = min(_BLOCK_FRAMES, remaining)
                    raw = source.readframes(count)
                    if not raw:
                        break
                    samples = array.array(typecode)
                    samples.frombytes(raw)
                    frames_read = len(samples) // channels

                    for frame in range(frames_read):
                        gain = _gain_at(position + frame, spans, fade_frames)
                        if gain >= 1.0:
                            continue
                        base = frame * channels
                        for channel in range(channels):
                            offset = base + channel
                            centred = samples[offset] - silence_value
                            samples[offset] = int(round(centred * gain)) + silence_value

                    dest.writeframes(samples.tobytes())
                    position += frames_read
                    compact_frames += frames_read
                    remaining -= frames_read

                written = compact_frames - segment_start_compact
                speech_frames += written
                time_map.append(
                    TimeMapEntry(
                        original_start=span_start / frame_rate,
                        original_end=span_end / frame_rate,
                        compact_start=segment_start_compact / frame_rate,
                        compact_end=compact_frames / frame_rate,
                    )
                )

    return (
        SpeakerStats(
            num_segments=len(spans),
            total_speech_sec=round(speech_frames / frame_rate, 6),
            sample_rate=frame_rate,
            source_duration_sec=round(total_frames / frame_rate, 6),
        ),
        time_map,
    )
