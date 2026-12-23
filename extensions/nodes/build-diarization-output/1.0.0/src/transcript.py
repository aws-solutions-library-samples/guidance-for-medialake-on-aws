"""Build the m2cv6-compatible diarization transcript document.

THIS IS THE COMPATIBILITY SEAM. The existing news-persona pipeline consumes
diarization through `load-output` (preset `diarization-json`), which fetches a JSON
document from S3 and parses it with a fixed field mapping, and through
`update-asset-metadata` (namespace `speech.diarization-output`), which stores the pointers to it.
Emitting exactly that document is what lets the native subgraph replace the external
state machine with **no change to any downstream node**.

The contract was read off a real SUCCEEDED external execution and its artefact, not
from documentation:

    output.data.final_transcript_key      -> S3 key of the JSON below
    output.data.final_transcript_vtt      -> S3 key of the WebVTT rendering
    output.data.output_bucket             -> bucket holding both
    output.data.num_global_speakers       -> speaker count
    output.data.num_sentences             -> sentence count
    output.data.global_speakers.global_speakers_key
    output.output.s3uri                   -> the run's output prefix

and the document itself:

    {"audio_duration_sec", "language", "language_confidence", "model_variant",
     "num_global_speakers", "num_sentences",
     "sentences": [{"id","text","start","end","confidence","speaker_id",
                    "word_id_range"}],
     "words":     [{"id","word","start","end","probability"}]}

`load-output` reads `sentences` with `start`/`end`/`text`/`speaker_id`/`confidence`
in SECONDS with unit-scale confidence. Every row retains the field for compatibility, but
`confidence: null` means no ASR word measurement aligned honestly; it must never be read as zero.

`words` is produced by forced alignment and, verified against the shipped pipeline
body, is consumed by NOTHING today — zero references. It is emitted anyway for
parity while alignment is in scope; dropping it later is a one-line change here and
changes no consumer.

Pure functions. No boto3, no I/O: the caller writes the bytes, this decides what
they are.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

__all__ = [
    "Sentence",
    "Word",
    "build_pointers",
    "build_transcript",
    "to_segment_items",
    "to_speaker_turn_items",
    "to_webvtt",
    "with_measured_sentence_confidence",
]


@dataclass
class Word:
    """One aligned word with optional measured Whisper probability."""

    id: int
    word: str
    start: float
    end: float
    probability: float | None


@dataclass
class Sentence:
    """One sentence-level cue with its global speaker.

    ``speaker_id`` is the GLOBAL label from clustering (``SPEAKER_00``…), not a
    chunk-local one — downstream keys participants on ``{assetId}:{speaker_id}``, so
    a local label here would create a separate persona per chunk.

    ``word_id_range`` is an inclusive-start/exclusive-end pair into ``words``.

    It does **not** match the reference artefact, which this docstring claimed until it was
    checked. m2cv6's ranges are INCLUSIVE ``[first, last]`` — five words come back as ``[0, 4]``
    and the next sentence starts at 5, where ours emits ``[0, 5]`` and the next starts at 5, so
    consecutive ranges share an index. Half-open is kept on purpose: m2cv6's own field pulls in
    the next sentence's first word on 2 of 12 and 4 of 21 checked sentences, where ours
    reconstructs its text 22 of 22, so adopting its convention would import that inconsistency.
    See ``split-sentences/1.0.0/src/sentences.py`` for the measurement.
    """

    id: int
    text: str
    start: float
    end: float
    confidence: float | None
    speaker_id: str
    word_id_range: tuple[int, int] | None = None


@dataclass
class TranscriptMeta:
    """Asset-level facts the document header carries."""

    audio_duration_sec: float
    language: str = "en"
    #: How sure the model was about ``language``, or None if it did not say.
    #:
    #: Optional, and defaulting to None rather than 0.0. m2cv6 reports 0.9999 and this
    #: document reported 0.0 for the whole port — not because a model disagreed but because
    #: nothing filled the field in. 0.0 is a CLAIM, that the language is almost certainly
    #: wrong, and it was published as fact in a document diffed against m2cv6. Absent has to
    #: stay distinguishable from certain-of-nothing.
    language_confidence: float | None = None
    model_variant: str = "turbo"
    num_global_speakers: int = 0
    clustering_method: str = ""
    outliers_removed: int = 0
    extra: dict[str, object] = field(default_factory=dict)


def build_transcript(
    sentences: list[Sentence],
    words: list[Word],
    meta: TranscriptMeta,
    *,
    include_words: bool = True,
) -> dict[str, object]:
    """Assemble the transcript document `load-output` will parse.

    ``num_sentences`` and ``num_global_speakers`` are DERIVED, never passed through:
    the reference artefact carries both, and a header that disagrees with its own
    body is the kind of inconsistency that surfaces much later as a wrong participant
    count. ``num_global_speakers`` counts distinct labels actually present, so a
    speaker whose only turns were trimmed as outliers is not counted.

    ``include_words=False`` drops the alignment payload. Nothing reads it today; the
    switch exists so removing it after parity testing is a config change.
    """
    doc: dict[str, object] = {
        "audio_duration_sec": round(meta.audio_duration_sec, 3),
        "language": meta.language,
        "language_confidence": (
            None if meta.language_confidence is None else round(meta.language_confidence, 4)
        ),
        "model_variant": meta.model_variant,
        "num_global_speakers": len({s.speaker_id for s in sentences if s.speaker_id}),
        "num_sentences": len(sentences),
        "sentences": [
            {
                "id": s.id,
                "text": s.text,
                "start": round(s.start, 3),
                "end": round(s.end, 3),
                "confidence": None if s.confidence is None else round(s.confidence, 3),
                "speaker_id": s.speaker_id,
                **({"word_id_range": list(s.word_id_range)} if s.word_id_range is not None else {}),
            }
            for s in sentences
        ],
    }
    if include_words:
        doc["words"] = [
            {
                "id": w.id,
                "word": w.word,
                "start": round(w.start, 3),
                "end": round(w.end, 3),
                "probability": None if w.probability is None else round(w.probability, 3),
            }
            for w in words
        ]
    return doc


def build_pointers(
    *,
    output_bucket: str,
    output_prefix: str,
    transcript_key: str,
    vtt_key: str,
    speakers_key: str,
    num_global_speakers: int,
    num_sentences: int,
    clustering_method: str = "",
    outliers_removed: int = 0,
) -> dict[str, object]:
    """Build the ``data`` block whose fields the pipeline's metadata step reads.

    Field names are the external workflow's, exactly. They are the reason a native
    run is a drop-in: `update-asset-metadata` (namespace ``speech.diarization-output``) maps
    ``external_result.data.final_transcript_key`` and friends onto asset metadata,
    and `load-output` then fetches
    ``s3://{diarizationOutputBucket}/{diarizationTranscriptKey}``. Rename any of
    these and the existing pipeline stops finding the transcript.

    ``global_speakers`` is a nested object in the reference, not a flat key, and
    carries the clustering provenance — so a native run is diffable against an
    external one during parity testing.
    """
    if not output_bucket or not transcript_key:
        raise ValueError("output_bucket and transcript_key are required pointers")
    return {
        "final_transcript_key": transcript_key,
        "final_transcript_vtt": vtt_key,
        "output_bucket": output_bucket,
        "output_prefix": output_prefix,
        "num_global_speakers": num_global_speakers,
        "num_sentences": num_sentences,
        "global_speakers": {
            "num_global_speakers": num_global_speakers,
            "clustering_method": clustering_method,
            "num_sentences_total": num_sentences,
            "n_outliers_removed": outliers_removed,
            "global_speakers_key": speakers_key,
        },
    }


def _hms(seconds: float) -> str:
    """WebVTT timestamp. Always HH:MM:SS.mmm — the spec allows MM:SS.mmm, but a
    single shape means a downstream parser never has to branch."""
    if seconds < 0:
        seconds = 0.0
    ms = int(round(seconds * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, milli = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{milli:03d}"


def to_webvtt(sentences: list[Sentence]) -> str:
    """Render the sentences as WebVTT, speaker-tagged.

    The external workflow publishes a VTT beside the JSON and the pipeline stores
    its key, so a native run produces one too. Speakers use the ``<v>`` voice span,
    which is the standard way to carry attribution in VTT rather than baking
    ``SPEAKER_00:`` into the caption text where a player would display it.
    """
    lines = ["WEBVTT", ""]
    for n, s in enumerate(sentences, start=1):
        lines.append(str(n))
        lines.append(f"{_hms(s.start)} --> {_hms(s.end)}")
        text = s.text.strip()
        lines.append(f"<v {s.speaker_id}>{text}</v>" if s.speaker_id else text)
        lines.append("")
    return "\n".join(lines)


def to_segment_items(
    sentences: list[Sentence],
    *,
    media_duration_s: float | None,
) -> tuple[list[dict[str, object]], int, int]:
    """Project the sentences into write-ready segment-plane items (1.1.0).

    Returns ``(items, clamped_count, dropped_count)``; each item is the OTIO shape
    ``update-asset-metadata`` (grain ``segments``) writes verbatim:
    ``{"timeRange": {"start_time": {value, rate: 1}, "duration": {value, rate: 1}},
    "payload": {"label", "speaker", "confidence"}}``. The payload field names are
    the seeded ``audio.speaker-turns`` schema's — ``label`` for the spoken text,
    ``speaker`` for the cluster tag verbatim, ``confidence`` on 0..1 — the same
    projection ``load-output`` produces from the JSON document, so a lane fed from
    here and a lane fed through ``load-output`` are byte-identical.

    Why this exists: 1.0.0 returned pointers only, so the native producer had to
    write ``final_transcript.json``, then read it back with ``load-output``, then
    write the lane — two extra hops and a metadata namespace to carry the pointer
    across them. The sentences are in hand here.

    Clamping, not rejecting, for the same reason ``load-output`` clamps: the segment
    write validates a batch all-or-nothing, so one cue ending a few hundredths past
    the media would otherwise throw away the whole lane. A cue starting at or after
    the end is dropped — there is no honest range to trim it to.
    """
    items: list[dict[str, object]] = []
    clamped = 0
    dropped = 0
    for s in sentences:
        start_s = float(s.start)
        end_s = float(s.end)
        if start_s < 0:
            dropped += 1
            continue
        if media_duration_s is not None:
            if start_s >= media_duration_s:
                dropped += 1
                continue
            if end_s > media_duration_s:
                end_s = media_duration_s
                clamped += 1
        duration_s = end_s - start_s
        if duration_s <= 0:
            dropped += 1
            continue
        payload: dict[str, object] = {}
        text = s.text.strip()
        if text:
            payload["label"] = text
        if s.speaker_id:
            payload["speaker"] = str(s.speaker_id)
        if s.confidence is not None:
            payload["confidence"] = float(s.confidence)
        items.append(
            {
                "timeRange": {
                    "start_time": {"value": start_s, "rate": 1},
                    "duration": {"value": duration_s, "rate": 1},
                },
                "payload": payload,
            }
        )
    return items, clamped, dropped


def _measured_turn_confidence(sentences: list[Sentence], words: list[Word]) -> float | None:
    """Mean of unique measured ASR words covered by ``sentences``."""
    by_id = {word.id: word for word in words}
    covered_ids: set[int] = set()
    for sentence in sentences:
        if sentence.word_id_range is None:
            continue
        start, end = sentence.word_id_range
        covered_ids.update(range(start, end))
    measured = [
        by_id[word_id].probability
        for word_id in sorted(covered_ids)
        if word_id in by_id and by_id[word_id].probability is not None
    ]
    if not measured:
        return None
    return round(sum(measured) / len(measured), 3)


def with_measured_sentence_confidence(
    sentences: list[Sentence], words: list[Word]
) -> list[Sentence]:
    """Replace inherited defaults with measured ASR confidence or ``None``."""
    return [
        replace(sentence, confidence=_measured_turn_confidence([sentence], words))
        for sentence in sentences
    ]


def to_speaker_turn_items(
    sentences: list[Sentence],
    words: list[Word],
    *,
    media_duration_s: float | None,
    max_gap_seconds: float = 1.0,
) -> tuple[list[dict[str, object]], int, int]:
    """Project sentence truth into actual consecutive-speaker timeline turns.

    JSON and WebVTT remain sentence-level. Only the segment lane merges adjacent
    sentences when both carry the same non-empty global speaker and the gap is no
    larger than the pipeline's existing speech-gap boundary. Unlabelled rows never
    bridge into a labelled turn.
    """
    if max_gap_seconds < 0:
        raise ValueError("max_gap_seconds must be non-negative")

    groups: list[list[Sentence]] = []
    for sentence in sentences:
        previous = groups[-1][-1] if groups else None
        if (
            previous is not None
            and sentence.speaker_id
            and sentence.speaker_id == previous.speaker_id
            and sentence.start - previous.end <= max_gap_seconds
        ):
            groups[-1].append(sentence)
        else:
            groups.append([sentence])

    turns: list[Sentence] = []
    for group in groups:
        first, last = group[0], group[-1]
        ranges = [sentence.word_id_range for sentence in group if sentence.word_id_range]
        turns.append(
            Sentence(
                id=first.id,
                text=" ".join(sentence.text.strip() for sentence in group if sentence.text.strip()),
                start=first.start,
                end=last.end,
                confidence=_measured_turn_confidence(group, words),
                speaker_id=first.speaker_id,
                word_id_range=(ranges[0][0], ranges[-1][1]) if ranges else None,
            )
        )

    items: list[dict[str, object]] = []
    clamped = 0
    dropped = 0
    for group, turn in zip(groups, turns, strict=True):
        turn_items, turn_clamped, turn_dropped = to_segment_items(
            [turn], media_duration_s=media_duration_s
        )
        clamped += turn_clamped
        dropped += turn_dropped
        if not turn_items:
            continue
        item = turn_items[0]
        payload = item["payload"]
        assert isinstance(payload, dict)
        payload["sourceSentenceCount"] = len(group)
        payload["sourceSentenceIds"] = [sentence.id for sentence in group]
        items.append(item)
    return items, clamped, dropped
