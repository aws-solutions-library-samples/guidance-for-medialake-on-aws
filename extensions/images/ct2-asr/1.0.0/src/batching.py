"""m2cv6's batch composition and word assignment, as pure functions.

This is the half of m2cv6's transcription that is NOT the decoder, lifted from its
``lib/transcribe.py`` (``build_batches`` and ``batch_worker``) and measured to matter:
faster-whisper fed native's own VAD regions through THIS composition scored docWER 0.2915
on three AMI meetings against 0.3176 through the ONNX image's packing, and against m2cv6's
own 0.3000. So the image reproduces it exactly rather than approximately:

* each speech group is followed by 0.5 s of digital silence — after EVERY group,
  including the last — and groups are packed until the next one would push the batch
  past 28 s of wall clock;
* a group longer than the target is its own batch, and faster-whisper's own long-form
  loop decodes it (seeking on timestamps and conditioning on the text so far);
* each WORD is owned by the group whose soft window contains its start: a group owns its
  audio from its own offset up to the next group's offset, so the pad after it is its
  own. The last group owns its pad too. A word outside every window goes to the nearest
  group — m2cv6's fallback — rather than being dropped.

Nothing here imports numpy or faster-whisper, so the arithmetic is testable without either.
"""

from __future__ import annotations

import zlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Final

#: Silence after every group in a batch. m2cv6's ``INTER_GROUP_PAD_SEC``.
PAD_SECONDS: Final = 0.5

#: Wall clock of a packed batch, pads included. m2cv6's ``BATCH_TARGET_SEC``: under
#: Whisper's 30 s window so a batch is normally one encoder pass.
BATCH_TARGET_SECONDS: Final = 28.0

#: openai/whisper's loop threshold, reported (not acted on) in the quality block.
COMPRESSION_RATIO_LOOP_THRESHOLD: Final = 2.4


@dataclass(frozen=True)
class Group:
    """One speech span in ASSET time, placed in a batch at ``offset`` (batch time)."""

    index: int
    start: float
    end: float
    offset: float = 0.0

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def local_end(self) -> float:
        return self.offset + self.duration


@dataclass(frozen=True)
class Word:
    """One decoded word in BATCH time, as faster-whisper reports it."""

    start: float
    end: float
    text: str
    #: The decoder's probability, or None when it was not measured (never 0.0 for that).
    probability: float | None
    segment: int
    #: Timing spread over the segment rather than aligned (an empty alignment).
    estimated: bool = False


def build_batches(
    spans: Iterable[tuple[float, float]],
    *,
    target_seconds: float = BATCH_TARGET_SECONDS,
    pad_seconds: float = PAD_SECONDS,
) -> list[list[Group]]:
    """Pack ``(start, end)`` spans into batches of groups, m2cv6's way.

    Order is preserved; a batch is flushed when adding the next group (plus its pad) would
    exceed the target, so a single over-long group always lands alone.
    """
    batches: list[list[Group]] = []
    current: list[Group] = []
    used = 0.0
    for index, (start, end) in enumerate(spans):
        duration = end - start
        if duration <= 0:
            continue
        slot = duration + pad_seconds
        if current and used + slot > target_seconds:
            batches.append(current)
            current, used = [], 0.0
        current.append(Group(index=index, start=start, end=end, offset=used))
        used += slot
    if current:
        batches.append(current)
    return batches


def soft_windows(
    batch: Sequence[Group], *, pad_seconds: float = PAD_SECONDS
) -> list[tuple[float, float]]:
    """Each group's ownership window in batch time: its offset up to the next group's."""
    windows = []
    for i, group in enumerate(batch):
        end = batch[i + 1].offset if i + 1 < len(batch) else group.local_end + pad_seconds
        windows.append((group.offset, end))
    return windows


def owner_of(
    t_local: float, batch: Sequence[Group], windows: Sequence[tuple[float, float]]
) -> Group:
    """The group owning a batch-time instant; the nearest group when none does."""
    for group, (lo, hi) in zip(batch, windows, strict=True):
        if lo <= t_local < hi:
            return group
    return min(batch, key=lambda g: min(abs(t_local - g.offset), abs(t_local - g.local_end)))


def to_asset_time(t_local: float, group: Group, *, pad_seconds: float = PAD_SECONDS) -> float:
    """Batch time → asset time through the owning group, bounded to the group's audio.

    Bounded to ``[start, end + pad]``: a word timestamped into the silence after its group
    maps into the real gap after that group (regions are merged at gaps of 1 s or more, so
    half a second stays inside the gap), and never before the group or into the next one.
    """
    mapped = group.start + (t_local - group.offset)
    return min(max(mapped, group.start), group.end + pad_seconds)


def words_to_cues(
    words: Sequence[Word], batch: Sequence[Group], *, pad_seconds: float = PAD_SECONDS
) -> list[dict[str, Any]]:
    """Assign each word to its group and cut cues at segment AND group changes.

    A faster-whisper segment that runs across the pad between two groups is two cues:
    its words belong to two different stretches of the asset, and a cue that spanned them
    would claim the silence between as speech. Segment boundaries are kept as they are the
    decoder's own sentence-ish breaks.
    """
    windows = soft_windows(batch, pad_seconds=pad_seconds)
    cues: list[dict[str, Any]] = []
    current_key: tuple[int, int] | None = None
    for word in words:
        text = word.text.strip()
        if not text:
            continue
        group = owner_of(word.start, batch, windows)
        start = to_asset_time(word.start, group, pad_seconds=pad_seconds)
        end = max(start, to_asset_time(word.end, group, pad_seconds=pad_seconds))
        key = (word.segment, group.index)
        entry: dict[str, Any] = {"word": text, "start": round(start, 3), "end": round(end, 3)}
        if word.probability is not None:
            entry["probability"] = round(float(word.probability), 3)
        if key != current_key or not cues:
            cues.append(
                {"start": start, "end": end, "words": [entry], "_raw": [word.text], "_w": [word]}
            )
            current_key = key
            continue
        cue = cues[-1]
        cue["_w"].append(word)
        cue["end"] = max(cue["end"], end)
        cue["words"].append(entry)
        cue["_raw"].append(word.text)
    for cue in cues:
        cue["text"] = "".join(cue.pop("_raw")).strip()
        members = cue.pop("_w")
        if any(w.estimated for w in members):
            cue["wordTimings"] = "estimated"
        if all(w.probability is None for w in members):
            # Every word of the cue lacks a decoder score: the words go out without one and
            # the cue says why, so a consumer shows "no confidence" rather than a number.
            cue["wordProbabilities"] = "unavailable"
    return cues


def compression_ratio(text: str) -> float:
    """Raw over zlib-compressed length — the repetition signal. 0.0 for empty text."""
    if not text:
        return 0.0
    encoded = text.encode("utf-8")
    return len(encoded) / len(zlib.compress(encoded, level=9))


def quality_signals(
    *, text: str, avg_logprob: float | None, no_speech_prob: float | None
) -> dict[str, Any]:
    """The same quality block the ONNX runner publishes, so consumers read both alike."""
    import math  # noqa: PLC0415

    ratio = compression_ratio(text)
    return {
        "score": None if avg_logprob is None else round(math.exp(avg_logprob), 6),
        "avgLogprob": None if avg_logprob is None else round(avg_logprob, 6),
        "noSpeechProb": None if no_speech_prob is None else round(no_speech_prob, 6),
        "compressionRatio": round(ratio, 6),
        "probableLoop": ratio > COMPRESSION_RATIO_LOOP_THRESHOLD,
    }
