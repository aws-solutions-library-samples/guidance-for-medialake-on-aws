"""build-diarization-output node handler (1.2.0).

The terminal step of the native diarization subgraph. It assembles the
m2cv6-compatible ``final_transcript.json`` plus its WebVTT rendering, writes both
under the run's execution prefix, and returns the **pointer block** the rest of
the pipeline already knows how to read.

Why the pointer names are not ours to choose
--------------------------------------------
Two shipped presets sit on either side of this node and neither is being changed:

* ``update-asset-metadata``'s ``diarization-to-metadata`` copies
  ``external_result.data.final_transcript_key`` (and five siblings, one of them
  nested) onto the asset's ``diarization`` namespace.
* ``load-output``'s ``diarization-json`` then fetches
  ``s3://{diarizationOutputBucket}/{diarizationTranscriptKey}`` and parses
  ``sentences[]``.

So the whole point of this node is that a native run is a **drop-in** for the
external state machine: same ``data.*`` keys out, same document shape on S3, and
every downstream node — metadata write, segment lane, entity collection — is left
untouched. :mod:`transcript` owns those two shapes and its tests assert them
against the real presets on disk rather than against this module.

Where the objects land
----------------------
Under the execution prefix, not an arbitrary bucket. ``S3Helpers`` enforces that
for writes, and it is the right answer regardless: the external workflow wrote
into a bucket in *another AWS account*, which is why reading its output ever
needed a cross-account grant. ``output_bucket`` / ``output_prefix`` in the
returned block report wherever the objects actually went, so the indirection the
presets already use keeps working unchanged.

Changes from 1.0.0 (news-persona decomposition, story B-6)
-----------------------------------------------------------
* ``segments`` — the speaker turns as write-ready OTIO items, the exact shape
  ``update-asset-metadata`` (grain ``segments``, ``itemsSourcePath: segments``)
  writes. 1.0.0 returned pointers only, so the producer wrote the JSON, read it back
  with ``load-output``, and only then fed the lane. The sentences are
  in hand here; the projection is :func:`transcript.to_segment_items`.
* ``emitVtt`` / ``emitSpeakerSidecar`` (both default ``true`` = 1.0.0 behaviour).
  Off, the corresponding object is not written and its pointer is ``null``. A
  consumer that only reads the lane has no use for either.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import replace
from typing import Any

# Sibling module imports (`transcript`) resolve from this directory once packaged.
sys.path.insert(0, os.path.dirname(__file__))

# Local runs (tests, `python -m`) need the layer on the path; Lambda already has it.
_layer_path = os.path.join(
    os.path.dirname(__file__),
    *([".."] * 5),
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from medialake_node_core import rep_identity  # noqa: E402
from medialake_node_core.locations import derived_location  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)
from node_middleware.artifact_io import read_artifact  # noqa: E402
from transcript import (  # noqa: E402
    Sentence,
    TranscriptMeta,
    Word,
    build_pointers,
    build_transcript,
    to_speaker_turn_items,
    to_webvtt,
    with_measured_sentence_confidence,
)

__all__ = ["handler"]

#: Object names inside the run's artifact folder. These mirror the external
#: workflow's own layout (``transcripts/final_transcript.json``) so an operator
#: comparing a native run against an m2cv6 run for parity is looking at the same
#: filenames, not translating between two conventions.
TRANSCRIPT_NAME = "transcripts/final_transcript.json"
VTT_NAME = "transcripts/final_transcript.vtt"
SPEAKERS_NAME = "speakers/global_speakers.json"

#: Stable role tokens are deliberately independent of the governed purpose strings.
#: Changing a display/purpose vocabulary must not mint duplicate representations.
ROLE_TEXT_CAPTION = "text:caption"
ROLE_TEXT_TRANSCRIPT = "text:transcript"
TRANSCRIPTION_SUMMARY_SCHEMA = "medialake.transcription.summary/v1"
TRANSCRIPT_DOCUMENT_SCHEMA = "medialake.transcription/v1"

#: Longest unlabelled sentence that may take a neighbour's speaker, in seconds.
#:
#: The bound is the whole safety argument, not a tuning knob — see
#: :func:`_fill_short_unlabelled`. Measured on a real broadcast programme: the fillable
#: backchannels ran 0.06–0.80 s, while the one sentence that must NOT be filled (a
#: continuity announcer whose cluster was dissolved for having a single turn) was 4.98 s.
#: 2.0 s sits well clear of both.
DEFAULT_FILL_SHORT_SECONDS: float = 2.0

#: How far a labelled neighbour may be and still own the fragment, in seconds. The measured
#: backchannels abutted their turn within 0.34 s; this allows an order of magnitude more
#: while still refusing a fragment stranded in the middle of silence, which has no turn to
#: belong to.
DEFAULT_FILL_SHORT_GAP_SECONDS: float = 2.0

#: Longest distance a turn edge may move to reach its VAD speech region, in seconds.
#:
#: WHY THIS EXISTS. A turn is tight around the words the ASR chose to emit, and Whisper
#: deliberately omits backchannel and filler — it is trained on cleaned transcripts. So audio
#: the segmenter correctly identified as speech ends up inside no turn, and a diarization
#: error rate charges every one of those seconds as a MISS. Measured against AMI human
#: ground truth over 10 meetings and 11,134 s of scored reference speech: the VAD covered
#: 97.2% of reference speech and its total duration was nearly exact (663.96 s against
#: 671.1 s on ES2003a), while the final turns covered only 606 s of it. The gap was 8.81% of
#: all reference words, and the lost tokens are exactly what that predicts — ``um``, ``uh``,
#: ``mm-hmm``, ``yeah``, ``okay``, and whole turns consisting of nothing else.
#:
#: WHY IT IS NOT JUST "WIDEN THE TURNS". m2cv6 already emits more hypothesis speech than this
#: pipeline on 8 of those 10 meetings, and buys a lower miss with a higher false alarm
#: (7.47% against 4.62%). Widening without evidence trades one component for the other and
#: settles nothing. The evidence here is the segmenter's own region: extending only INTO a
#: region converts miss into hits at almost no false-alarm cost, because the region boundary
#: tracks real speech. Swept on the same 10 meetings:
#:
#:     bound    DER      missed     FA      confusion
#:     off      25.13%   13.73%     4.62%   6.78%
#:     0.5 s    20.11%    7.94%     5.00%   7.16%
#:     1.0 s    19.04%    6.53%     5.18%   7.34%
#:     2.0 s    18.67%    5.92%     5.23%   7.52%
#:     3.0 s    18.62%    5.80%     5.24%   7.58%
#:     5.0 s    18.61%    5.69%     5.24%   7.68%
#:
#: Miss falls by 7.81 points for 0.61 points of false alarm, and the curve is flat past 2.0 s
#: — past it only confusion keeps creeping up. 2.0 s is where the return stops, not an
#: argmin fitted to this corpus.
DEFAULT_SNAP_MAX_EXTEND_SECONDS: float = 2.0

#: Shortest silence between two words of one sentence that the sentence may NOT bridge when
#: no speech region covers it, in seconds.
#:
#: WHY THIS EXISTS. A sentence is cut by SaT from TEXT, and the text of two stretches of
#: speech can read as one sentence even when they are a minute apart in the asset. That
#: happens by construction whenever the decoder packs VAD groups into one batch with a
#: short silence between them — m2cv6's composition, which the CTranslate2 decoder
#: reproduces — because Whisper then decodes "Hardly" at the end of one group and "what
#: I'd call the best drawing in the world" at the start of the next as one utterance.
#: Measured on AMI ES2003a with that decoder: two sentences spanning 61.0 s and 55.8 s,
#: 109 s of it silence the segmenter had NOT called speech, which is 109 s of false alarm
#: and the whole reason that meeting's DER rose from 0.15 to 0.32. m2cv6 carries the same
#: defect (172.7 s of false alarm on that meeting).
#:
#: The rule uses the segmenter's own evidence, like the snap: a sentence is split where
#: two consecutive words are at least this far apart AND no single speech region spans the
#: gap. A pause inside a region is left alone — people pause mid-sentence — and so is any
#: gap shorter than this, which is below the 1.0 s at which the segmenter itself separates
#: speech groups.
DEFAULT_SPEECH_GAP_SPLIT_SECONDS: float = 1.0


def _as_float(value: object, default: float) -> float:
    """A float from config, falling back rather than failing the node on a bad value."""
    if value is None or value == "":
        return default
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _first_present(*values: object) -> object | None:
    """The first value that is neither None nor empty string.

    Distinct from ``a or b``: it keeps a real ``0`` or ``0.0``, which is the whole point
    where the value being resolved is a confidence.
    """
    for value in values:
        if value is not None and value != "":
            return value
    return None


def _optional_confidence(value: object) -> float | None:
    """A language confidence in [0, 1], or None when there is not one.

    Out-of-range and unreadable values become None rather than being clamped: a provider
    reporting 42 has not told us anything about the language, and clamping it to 1.0 would
    manufacture certainty.
    """
    if value is None or value == "":
        return None
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return None
    return confidence if 0.0 <= confidence <= 1.0 else None


def _resolve(data: dict[str, Any], path: str) -> Any:
    """Dot-path walk, returning ``None`` for anything that does not resolve.

    Callers decide whether absence is fatal — for ``sentences`` it is, for
    ``words`` it is not.
    """
    cursor: Any = data
    for part in path.split("."):
        if not isinstance(cursor, dict) or part not in cursor:
            return None
        cursor = cursor[part]
    return cursor


def _as_sentences(rows: Any, *, origin: str, allow_empty: bool = False) -> list[Sentence]:
    """Coerce upstream rows into :class:`Sentence`.

    Accepts a missing ``speaker_id`` — a turn whose cluster was dissolved for
    being too small legitimately has no global label, and dropping the sentence
    would silently lose transcript text. It becomes an unlabelled row instead,
    which :func:`build_transcript` already excludes from the speaker count.
    """
    # An EMPTY list is a real answer from a producer that found no speech (MOSS on a tone or
    # a music bed) and, with allowEmpty, publishes an empty transcript. A missing/non-list
    # value is still a wiring fault in either mode.
    if isinstance(rows, list) and not rows and allow_empty:
        return []
    if not isinstance(rows, list) or not rows:
        raise NodeContractError(
            f"{origin} resolved to no sentence rows — this node runs downstream of "
            "split-sentences and cluster-speakers and needs their merged output"
        )
    out: list[Sentence] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise NodeContractError(f"{origin}[{index}] is not an object")
        try:
            start = float(row["start"])
            end = float(row["end"])
            text = str(row["text"])
        except (KeyError, TypeError, ValueError) as exc:
            raise NodeContractError(
                f"{origin}[{index}] needs numeric start/end and text: {exc}"
            ) from exc
        word_range = row.get("word_id_range")
        if isinstance(word_range, (list, tuple)) and len(word_range) == 2:
            resolved_range: tuple[int, int] | None = (
                int(word_range[0]),
                int(word_range[1]),
            )
        else:
            resolved_range = None
        out.append(
            Sentence(
                id=int(row.get("id", index)),
                text=text,
                start=start,
                end=end,
                confidence=_optional_confidence(row.get("confidence")),
                speaker_id=str(row.get("speaker_id") or ""),
                word_id_range=resolved_range,
            )
        )
    return out


def _apply_speaker_labels(sentences: list[Sentence], labels: Any) -> list[Sentence]:
    """Join `cluster-speakers`' labels onto the sentences, by id.

    By id and not by position. A positional join would look right on every run where
    nothing was skipped and silently mis-attribute every sentence after the first gap — and
    gaps are normal: a sentence too overlapped to voiceprint has no label, and clustering
    drops a sentence whose cluster was dissolved for being too small.

    A sentence with no matching label keeps whatever it arrived with, which for the
    split-sentences output is nothing. That is the correct outcome, not a hole to fill: the
    transcript keeps the words and simply does not claim who said them.

    ``labels`` being absent leaves every sentence untouched, so a pipeline that has not
    wired clustering still produces a valid unlabelled transcript.
    """
    if not isinstance(labels, list) or not labels:
        return sentences

    by_id: dict[str, str] = {}
    for row in labels:
        if not isinstance(row, dict):
            continue
        speaker = row.get("speaker_id")
        key = row.get("id", row.get("turn_id"))
        if key is not None and isinstance(speaker, str) and speaker:
            by_id[str(key)] = speaker

    if not by_id:
        return sentences
    return [
        replace(sentence, speaker_id=by_id.get(str(sentence.id), sentence.speaker_id))
        for sentence in sentences
    ]


def _snap_to_speech_regions(
    sentences: list[Sentence],
    regions: list[tuple[float, float]],
    *,
    max_extend_seconds: float,
    claim_foreign_gaps: bool = False,
) -> tuple[list[Sentence], int, float]:
    """Grow turn edges outward to the VAD speech region the turn sits in.

    The segmenter's region says "someone is talking from here to here". A turn says "these
    words were transcribed from here to here". Those are not the same claim, and the
    difference is systematically one-sided: Whisper omits backchannel and filler, so the
    region is routinely wider than the turns inside it, and every second of the difference
    is speech attributed to nobody. See :data:`DEFAULT_SNAP_MAX_EXTEND_SECONDS` for the
    measurement that motivates this and the sweep that sets the bound.

    Three moves, in increasing order of how much they assume:

    1. **Region edges.** The first turn in a region reaches back towards the region start,
       the last reaches forward to its end. Nothing else can own that audio — it is inside
       one region, and no other turn is in it.
    2. **Same-speaker interior gaps.** Where the turns either side of a gap carry the SAME
       speaker, the gap is that speaker's own pause. Filling it cannot create a confusion
       error; it can only convert a miss into a hit. This needs no evidence beyond the two
       labels already agreeing.
    3. **Foreign gaps** (``claim_foreign_gaps``, OFF by default). A gap between two
       DIFFERENT speakers is a turn transition at an unknown instant. Splitting it at the
       midpoint scores better — measured, 17.40% DER against 18.67% — but it buys that by
       asserting an identity for audio no evidence attributes, and the gain shows up partly
       as confusion (8.46% against 7.52%) rather than as recovered miss. That is the same
       trade ``_fill_short_unlabelled`` refuses for dissolved clusters: a confident wrong
       answer where blank was merely incomplete. Available, measured, and not the default.

    A turn is assigned to the region containing its MIDPOINT, so a turn spanning two regions
    (possible: ``transcribe-window`` merges regions within 2.0 s before decoding) is never
    counted in both and cannot be stretched twice.

    Edges only ever move OUTWARD and only ever as far as the region boundary, so this cannot
    shorten a turn, cannot make one overlap a neighbour it did not already overlap, and
    cannot place speech outside a region the segmenter found.

    Returns ``(sentences, edges_moved, seconds_added)`` — both reported by the caller,
    because a silent change to every timestamp in the transcript is not acceptable.
    """
    if max_extend_seconds <= 0 or not sentences or not regions:
        return sentences, 0, 0.0

    regions = sorted(regions)
    order = sorted(range(len(sentences)), key=lambda i: (sentences[i].start, sentences[i].end))

    grouped: dict[int, list[int]] = {}
    for i in order:
        midpoint = (sentences[i].start + sentences[i].end) / 2
        low, high = 0, len(regions)
        while low < high:
            mid = (low + high) // 2
            start, end = regions[mid]
            if midpoint < start:
                high = mid
            elif midpoint > end:
                low = mid + 1
            else:
                grouped.setdefault(mid, []).append(i)
                break

    starts = {i: sentences[i].start for i in range(len(sentences))}
    ends = {i: sentences[i].end for i in range(len(sentences))}
    moved = 0

    for region_index, members in grouped.items():
        region_start, region_end = regions[region_index]

        first = members[0]
        if starts[first] > region_start:
            starts[first] = max(region_start, starts[first] - max_extend_seconds)
            moved += 1

        last = members[-1]
        if ends[last] < region_end:
            ends[last] = min(region_end, ends[last] + max_extend_seconds)
            moved += 1

        for current, following in zip(members, members[1:], strict=False):
            gap = starts[following] - ends[current]
            if gap <= 0:
                continue
            same_speaker = bool(sentences[current].speaker_id) and (
                sentences[current].speaker_id == sentences[following].speaker_id
            )
            if not (same_speaker or claim_foreign_gaps):
                continue
            # Split the gap between the two turns rather than giving it to one of them: with
            # the same speaker either side the division is immaterial, and for a foreign gap
            # the midpoint is the only defensible guess about where the handover happened.
            grow = min(gap, max_extend_seconds * 2) / 2
            ends[current] += grow
            starts[following] -= grow
            moved += 2

    added = 0.0
    out = list(sentences)
    for i, sentence in enumerate(sentences):
        start, end = starts[i], ends[i]
        if end <= start:
            continue
        if start != sentence.start or end != sentence.end:
            added += (end - start) - (sentence.end - sentence.start)
            out[i] = replace(sentence, start=start, end=end)
    return out, moved, added


def _split_at_speech_gaps(
    sentences: list[Sentence],
    words: list[Word],
    regions: list[tuple[float, float]],
    *,
    min_gap_seconds: float,
) -> tuple[list[Sentence], int]:
    """Cut a sentence wherever it bridges a silence the segmenter did not call speech.

    See :data:`DEFAULT_SPEECH_GAP_SPLIT_SECONDS` for the measurement. A cut happens between
    two consecutive words of the sentence when the gap between them is at least
    ``min_gap_seconds`` and no single speech region contains both the end of the earlier
    word and the start of the later one.

    Each piece keeps the sentence's speaker and confidence — both were decided for the
    sentence as a whole and nothing here re-measures them — and gets its own text (its
    words, space-joined: ``split-sentences`` builds sentence text from exactly that join,
    so a piece reads the way a sentence of those words always has), its own span and its
    own half-open ``word_id_range``. Ids are renumbered afterwards by the caller.

    A sentence is left untouched when its ``word_id_range`` is missing or names words this
    node did not receive: splitting without the words would mean guessing where the text
    divides. No regions, or a non-positive bound, disables the rule entirely.

    Returns ``(sentences, cuts)``.
    """
    if min_gap_seconds <= 0 or not regions or not words:
        return sentences, 0
    by_id = {word.id: word for word in words}
    regions = sorted(regions)

    def bridged(gap_start: float, gap_end: float) -> bool:
        return any(start <= gap_start and gap_end <= end for start, end in regions)

    out: list[Sentence] = []
    cuts = 0
    for sentence in sentences:
        span = sentence.word_id_range
        if span is None or span[1] - span[0] < 2:
            out.append(sentence)
            continue
        members = [by_id.get(i) for i in range(span[0], span[1])]
        if any(word is None for word in members):
            out.append(sentence)
            continue
        pieces: list[list[Word]] = [[members[0]]]
        for previous, current in zip(members, members[1:], strict=False):
            if current.start - previous.end >= min_gap_seconds and not bridged(
                previous.end, current.start
            ):
                pieces.append([current])
                cuts += 1
            else:
                pieces[-1].append(current)
        if len(pieces) == 1:
            out.append(sentence)
            continue
        for piece in pieces:
            out.append(
                replace(
                    sentence,
                    text=" ".join(word.word.strip() for word in piece if word.word.strip()),
                    start=piece[0].start,
                    end=piece[-1].end,
                    word_id_range=(piece[0].id, piece[-1].id + 1),
                )
            )
    return out, cuts


def _speech_regions_from(value: object) -> list[tuple[float, float]]:
    """Coerce a segmenter region list into ``(start, end)`` pairs, tolerating its absence.

    A missing or malformed region list disables the snap rather than failing the node: the
    transcript without it is the previous, correct-but-tighter output, and losing a whole run
    over an optional refinement is the wrong trade.
    """
    if not isinstance(value, list):
        return []
    regions: list[tuple[float, float]] = []
    for row in value:
        if not isinstance(row, dict):
            continue
        try:
            start = float(row["start"])
            end = float(row["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if end > start:
            regions.append((start, end))
    return regions


def _fill_short_unlabelled(
    sentences: list[Sentence],
    *,
    max_seconds: float,
    max_gap_seconds: float,
    dissolved_ids: frozenset[str] = frozenset(),
) -> tuple[list[Sentence], int]:
    """Attribute a SHORT unlabelled sentence to its nearest labelled neighbour in time.

    Two different things leave a sentence unlabelled, and only one of them is safe to fill.

    **Safe: the backchannel.** A voiceprint needs audio, and an interjection does not have
    enough of it — so ``voice-embed`` skips it and clustering never sees it. Measured on a
    real broadcast programme: 17 of 18 unlabelled sentences were "Yeah.", "Okay.", "Thank
    you.", "Sorry.", "And", "Chad" — 0.06 s to 0.80 s each — and every one abutted a
    labelled sentence within 0.34 s. Those are not a mystery speaker; they are a fragment
    of a turn the diarizer already identified on both sides, and leaving them blank is what
    put this path at a 3.5% median unattributed rate where the reference implementation
    attributes 100% of sentences on every programme.

    **Not safe: the dissolved cluster.** ``cluster-speakers`` drops a speaker with fewer
    than ``min_turns_per_speaker`` turns, and on that same programme it dissolved the
    opening continuity announcer — one 4.98 s line, a genuinely different person, whom the
    reference implementation labelled as its own speaker. Filling that from the neighbour
    would attribute his voice-over to the presenter: a confident wrong answer where blank
    was merely incomplete. So the fill is bounded by DURATION, which is exactly the signal
    that separates the two cases (0.80 s versus 4.98 s), and a long unlabelled sentence is
    left alone.

    **Duration alone was not enough.** It separates those two *measured* cases, but it is a
    proxy: a dissolved speaker whose turns happen to be short is indistinguishable from a
    backchannel by length, and a minor speaker's interjections are short by definition — which
    is the shape of the asset where we report one speaker against the reference's two. So
    ``dissolved_ids`` now carries the direct signal instead of inferring it.
    ``cluster-speakers`` publishes the turn ids whose cluster was dissolved, and those are
    excluded from the fill however short they are: a dissolved turn HAS a voiceprint and
    clustered away from every surviving speaker, so time adjacency is precisely the wrong
    evidence for it. A backchannel, by contrast, has no vector at all.

    Absent ``dissolved_ids`` the behaviour is unchanged, so an older ``cluster-speakers``
    payload keeps working.

    Nearest by the time gap, because a backchannel belongs to whichever turn it sits inside;
    ties go to the preceding sentence, which is the continuation reading. ``max_gap_seconds``
    refuses a neighbour that is not adjacent at all — a fragment stranded in the middle of
    silence has no turn to belong to.

    Returns ``(sentences, filled_count)``. The count is reported by the caller: the reference
    sentence shape is fixed at seven fields (see ``test_every_sentence_row_carries_the
    _reference_fields``), so an inferred label cannot be marked on the row itself, and a
    silent fill is not acceptable.
    """
    if max_seconds <= 0 or not sentences:
        return sentences, 0

    order = sorted(range(len(sentences)), key=lambda i: (sentences[i].start, sentences[i].end))
    labelled_at = [i for i in order if sentences[i].speaker_id]
    if not labelled_at:
        return sentences, 0

    position = {i: pos for pos, i in enumerate(order)}
    out = list(sentences)
    filled = 0
    for i in order:
        sentence = out[i]
        if sentence.speaker_id:
            continue
        if (sentence.end - sentence.start) > max_seconds:
            continue
        if str(sentence.id) in dissolved_ids:
            # Clustered away from every surviving speaker. Blank is the honest answer.
            continue

        previous = next_ = None
        for j in reversed(order[: position[i]]):
            if out[j].speaker_id:
                previous = out[j]
                break
        for j in order[position[i] + 1 :]:
            if out[j].speaker_id:
                next_ = out[j]
                break

        gap_previous = (sentence.start - previous.end) if previous else None
        gap_next = (next_.start - sentence.end) if next_ else None
        candidates = [
            (abs(gap), other)
            for gap, other in ((gap_previous, previous), (gap_next, next_))
            if gap is not None and abs(gap) <= max_gap_seconds
        ]
        if not candidates:
            continue
        # min() is stable, and `previous` was appended first, so a tie takes it.
        out[i] = replace(sentence, speaker_id=min(candidates, key=lambda c: c[0])[1].speaker_id)
        filled += 1

    return out, filled


def _as_words(rows: Any) -> list[Word]:
    """Coerce upstream word rows, tolerating their absence entirely.

    ``words[]`` has no consumer in the pipeline body today — it is carried for
    parity with the reference artefact while the two are being diffed. A run with
    no aligner wired therefore produces a valid document, not an error.
    """
    if not isinstance(rows, list):
        return []
    out: list[Word] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        try:
            out.append(
                Word(
                    id=int(row.get("id", index)),
                    word=str(row["word"]),
                    start=float(row["start"]),
                    end=float(row["end"]),
                    probability=_optional_confidence(row.get("probability")),
                )
            )
        except (KeyError, TypeError, ValueError):
            # One unparseable word must not cost the whole transcript. The
            # sentence rows — the part anything actually reads — are unaffected.
            continue
    return out


def _speaker_document(sentences: list[Sentence], data: dict[str, Any]) -> dict[str, Any]:
    """The ``global_speakers.json`` side-car, derived from the labelled rows.

    Ordering follows first utterance, matching the label assignment in
    `cluster-speakers`: ``collect-entities`` keys personas on
    ``{assetId}:{speaker_id}``, so a label that moved between runs would mint a
    duplicate persona for the same voice.
    """
    seen: dict[str, dict[str, Any]] = {}
    for sentence in sentences:
        if not sentence.speaker_id:
            continue
        entry = seen.get(sentence.speaker_id)
        if entry is None:
            seen[sentence.speaker_id] = {
                "speaker_id": sentence.speaker_id,
                "first_seen": sentence.start,
                "last_seen": sentence.end,
                "sentence_count": 1,
                "total_speech_sec": round(max(0.0, sentence.end - sentence.start), 3),
            }
            continue
        entry["last_seen"] = sentence.end
        entry["sentence_count"] = int(entry["sentence_count"]) + 1
        entry["total_speech_sec"] = round(
            float(entry["total_speech_sec"]) + max(0.0, sentence.end - sentence.start),
            3,
        )
    return {
        "num_global_speakers": len(seen),
        "clustering_method": str(_resolve(data, "clustering.method") or ""),
        "k_selected": int(_resolve(data, "clustering.k_selected") or 0),
        "n_outliers_removed": int(_resolve(data, "clustering.outliers_removed") or 0),
        "speakers": list(seen.values()),
    }


def _clean_config_id(value: object) -> str:
    """Return a resolved identifier, never an unresolved template literal."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    return "" if not value or "{{" in value else value


def _derived_key(
    tenant_id: str,
    asset_id: str,
    representation_id: str,
    filename: str,
    content_hash: str,
) -> str:
    """Content-addressed managed key for one representation version."""
    return (
        f"tenant/{tenant_id}/assets/{asset_id}/representations/{representation_id}/"
        f"{rep_identity.content_segment(content_hash)}/{filename}"
    )


def _managed_descriptor(
    *,
    representation_id: str,
    uri: str,
    kind: str,
    format_: str,
    body: bytes,
    technical: dict[str, object],
    embedded_metadata: dict[str, object],
) -> dict[str, object]:
    content_hash = hashlib.sha256(body).hexdigest()
    return {
        "representation_id": representation_id,
        "uri": uri,
        "size_bytes": len(body),
        "components": [
            {
                "kind": kind,
                "format": format_,
                "contentHash": content_hash,
                "checksumAlgorithm": "SHA256",
                "sizeBytes": len(body),
                "locations": [derived_location(uri)],
            }
        ],
        "technical": {
            **technical,
            "size_bytes": len(body),
            "sha256": content_hash,
        },
        "embedded_metadata": {**embedded_metadata, "sha256": content_hash},
    }


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    data = dict(inputs.data)

    # The sentences and their speaker labels come from two different upstreams, and
    # neither carries the other: `split-sentences` has the text and times but no identity,
    # and `cluster-speakers` has identity but no text — the text was dropped at the
    # voiceprint step, which only ever needed audio spans.
    #
    # So the sentences normally arrive as a whole-value reference
    # (`{{nodes.<split_alias>.output.sentences}}`), which the resolver returns as a real
    # list, and the labels come from this node's primary input. `sentencesPath` remains for
    # the case where one upstream already carries both.
    sentences_path = str(config.get("sentencesPath") or "sentences")
    if isinstance(config.get("sentencesRef"), list):
        rows: Any = config["sentencesRef"]
        origin = "sentencesRef"
    else:
        rows = _resolve(data, sentences_path)
        origin = sentences_path
    sentences = _as_sentences(
        rows, origin=origin, allow_empty=bool(config.get("allowEmpty", False))
    )
    sentences = _apply_speaker_labels(
        sentences, _resolve(data, str(config.get("labelsPath") or "utterances"))
    )
    # A voiceprint needs audio; an interjection does not have enough of it, so clustering
    # never sees it and the sentence arrives here blank. Bounded by duration so a genuinely
    # different speaker whose cluster was dissolved is NOT given someone else's identity —
    # see `_fill_short_unlabelled` for the measurement that sets the bound — and additionally
    # by `dissolved_ids`, which is the direct signal duration was only ever a proxy for.
    fill_seconds = (
        _as_float(config.get("fillShortUnlabelledSeconds"), DEFAULT_FILL_SHORT_SECONDS)
        if config.get("fillShortUnlabelled", True)
        else 0.0
    )
    dissolved_raw = _resolve(data, str(config.get("dissolvedPath") or "dissolved_ids"))
    dissolved_ids = (
        frozenset(str(turn_id) for turn_id in dissolved_raw if turn_id is not None)
        if isinstance(dissolved_raw, list)
        else frozenset()
    )
    sentences, speaker_labels_filled = _fill_short_unlabelled(
        sentences,
        max_seconds=fill_seconds,
        max_gap_seconds=_as_float(
            config.get("fillShortUnlabelledGapSeconds"), DEFAULT_FILL_SHORT_GAP_SECONDS
        ),
        dissolved_ids=dissolved_ids,
    )

    # Snap AFTER the fill, so a backchannel that just acquired its neighbour's speaker takes
    # part in the same-speaker gap rule instead of being treated as a foreign boundary.
    #
    # `speechRegionsPath` resolves against this node's payload for the same reason
    # `durationPath` does: the segmenter runs several async waits upstream. Where it cannot be
    # reached, the snap turns itself off and the transcript is the previous tighter output.
    snap_extend = (
        _as_float(config.get("snapMaxExtendSeconds"), DEFAULT_SNAP_MAX_EXTEND_SECONDS)
        if config.get("snapToSpeechRegions", True)
        else 0.0
    )
    # `speechRegions` first, for exactly the reason `durationSeconds` comes before
    # `durationPath`: a whole-value reference is the only thing that reaches a node on the far
    # side of an async pause, and the segmenter is several waits upstream of here. The path is
    # the fallback for a graph that happens to carry the regions in its own payload.
    configured_regions = config.get("speechRegions")
    if isinstance(configured_regions, str) and "{{" in configured_regions:
        # Unlike `wordsRef` this does NOT raise. An unresolved words reference silently
        # produces an empty transcript body, which is indistinguishable from "no aligner
        # wired"; an unresolved region list only costs the refinement, and the transcript
        # without it is the previous, correct output. Failing the run would be the worse trade.
        ctx.logger.warning(
            "SNAP_SPEECH_REGIONS_REFERENCE_UNRESOLVED",
            extra={
                "reference": configured_regions,
                "reason": (
                    "the 'speechRegions' reference did not resolve, so turn edges stay tight "
                    "around the ASR words and the diarization miss term will be higher. This "
                    "does not fail the run: the transcript is still correct, only tighter."
                ),
            },
        )
        configured_regions = None
    speech_regions = _speech_regions_from(
        configured_regions
        if isinstance(configured_regions, list)
        else _resolve(data, str(config.get("speechRegionsPath") or "speech_regions"))
    )
    if snap_extend > 0 and not speech_regions:
        ctx.logger.warning(
            "SNAP_SKIPPED_NO_SPEECH_REGIONS",
            extra={
                "reason": (
                    "snapToSpeechRegions is on but no speech region list was reachable via "
                    "speechRegions or speechRegionsPath, so turn edges were left tight around "
                    "the ASR words. The transcript is valid; its diarization miss term will be "
                    "higher."
                ),
                "speech_regions_path": str(config.get("speechRegionsPath") or "speech_regions"),
            },
        )
    # The snap itself runs below, once the words are loaded: a sentence that bridges silence
    # the segmenter did not call speech has to be cut BEFORE its edges are grown, or the
    # snap would treat the bridged silence as part of one turn.

    include_words = bool(config.get("includeWords", True))
    # `wordsRef` is a whole-value reference, for the same reason `durationSeconds` is:
    # the aligner runs several async waits upstream, and `wordsPath` resolves against
    # THIS node's payload — which in the diarization pipeline is the clustering step's
    # output (labels and provenance, no words). `split-sentences` reports `word_count`
    # but does not re-emit the array, and `cluster-speakers` does not either, so there
    # is no path from here that can reach them.
    #
    # Found live: the aligner produced 129 words, the run succeeded, and
    # `final_transcript.json` carried `words: []` — indistinguishable from a pipeline
    # with no aligner wired at all, which is exactly what `_as_words` tolerates by
    # design. Hence a reference, and hence the refusal below.
    configured_words = config.get("wordsRef")
    words_artifact = config.get("wordsArtifact")
    if isinstance(words_artifact, str) and "{{" in words_artifact:
        raise NodeContractError(
            f"the 'wordsArtifact' reference {words_artifact!r} did not resolve — the "
            "referenced upstream output was not present. Falling back to the path "
            "lookup would emit an empty words[] and a successful run, which reads as "
            "'no aligner wired' rather than 'the wiring is broken'."
        )
    if isinstance(configured_words, str) and "{{" in configured_words:
        raise NodeContractError(
            f"the 'wordsRef' reference {configured_words!r} did not resolve — the "
            "referenced upstream output was not present. Falling back to the path "
            "lookup would emit an empty words[] and a successful run, which reads as "
            "'no aligner wired' rather than 'the wiring is broken'."
        )
    if isinstance(words_artifact, dict):
        # From S3: `align-words` writes the rows there because the count follows the
        # content. See its module docstring for the measured sizes.
        words = _as_words(list(read_artifact(ctx.s3.client, words_artifact)))
    elif isinstance(configured_words, list):
        words = _as_words(configured_words)
    else:
        words = _as_words(_resolve(data, str(config.get("wordsPath") or "words")))

    # Cut sentences at silences no speech region covers, then renumber — ids must stay the
    # document's 0..n-1 sequence. After the fill (its `dissolved_ids` name ORIGINAL ids) and
    # before the snap (see above).
    split_seconds = (
        _as_float(config.get("splitAtSpeechGapsSeconds"), DEFAULT_SPEECH_GAP_SPLIT_SECONDS)
        if config.get("splitAtSpeechGaps", True)
        else 0.0
    )
    sentences, speech_gap_cuts = _split_at_speech_gaps(
        sentences, words, speech_regions, min_gap_seconds=split_seconds
    )
    if speech_gap_cuts:
        sentences = [replace(sentence, id=index) for index, sentence in enumerate(sentences)]
    sentences, snap_edges_moved, snap_seconds_added = _snap_to_speech_regions(
        sentences,
        speech_regions,
        max_extend_seconds=snap_extend,
        claim_foreign_gaps=bool(config.get("snapClaimForeignGaps", False)),
    )
    # Split-sentences historically used 0.0 for "no measured words". Recompute
    # from the aligned artifact so absent ASR evidence remains None rather than
    # becoming a confidently bad transcription.
    sentences = with_measured_sentence_confidence(sentences, words)

    # `durationSeconds` first: it is a whole-value reference, which is the only thing
    # that reaches a node on the far side of an async pause. `durationPath` resolves
    # against THIS node's payload, which in the diarization pipeline is the clustering
    # step's output — labels and provenance, no duration. The duration is a property of
    # the audio and is reported by the segmenter, several waits upstream.
    #
    # Same idiom as `voice-embed-submit`'s `overlapRegions`; see that node for why the
    # resolver returns a typed value for a single reference.
    configured_duration = config.get("durationSeconds")
    if isinstance(configured_duration, str) and "{{" in configured_duration:
        # An unresolved reference would otherwise fall through to the path lookup and be
        # reported as a missing duration, pointing at the wrong input entirely.
        raise NodeContractError(
            f"the 'durationSeconds' reference {configured_duration!r} did not resolve — "
            "the referenced upstream output was not present. The duration is reported as "
            "fact in the transcript document, so it is not guessed."
        )
    duration = configured_duration
    if duration is None or duration == "":
        duration = _resolve(data, str(config.get("durationPath") or "audio_duration_sec"))
    if duration is None:
        # Falling back to the last sentence end would understate the duration by
        # however much trailing silence the asset has, and that number is reported
        # as fact in the document. Name the missing input instead.
        raise NodeContractError(
            "audio_duration_sec is required — set 'durationSeconds' to a reference such "
            "as '{{nodes.<segmenter>.output.audio_duration_sec}}' (a resume payload "
            "carries only the job handle, so a path cannot reach across a wait), or wire "
            "it from the audio representation's technical metadata via durationPath"
        )

    meta = TranscriptMeta(
        audio_duration_sec=float(duration),
        language=str(_resolve(data, "language") or config.get("language") or "en"),
        # `or 0.0` would turn "the model did not say" into "the model is sure it is wrong",
        # which is what published 0.0 against m2cv6's 0.9999 for the whole port. A real 0.0
        # from the model is also preserved, which `or` would have collapsed anyway.
        #
        # Config is checked as well as the payload, because this node sits downstream of
        # sentence splitting and clustering and the TRANSCRIBE output never reaches its
        # payload — the same reason `durationSeconds` has to be a reference. Reading only the
        # payload is why a correctly detected 0.9998 still published as absent.
        language_confidence=_optional_confidence(
            _first_present(_resolve(data, "language_confidence"), config.get("languageConfidence"))
        ),
        model_variant=str(_resolve(data, "model_variant") or config.get("modelVariant") or "turbo"),
        clustering_method=str(_resolve(data, "clustering.method") or ""),
        outliers_removed=int(_resolve(data, "clustering.outliers_removed") or 0),
    )

    raw_confidence_coverage = config.get("asrProbabilityCoverage")
    if isinstance(raw_confidence_coverage, str) and "{{" in raw_confidence_coverage:
        raise NodeContractError(
            "the 'asrProbabilityCoverage' reference did not resolve; durable confidence "
            "cannot be described honestly"
        )
    confidence_coverage = _optional_confidence(raw_confidence_coverage)
    confidence_method = "mean_measured_asr_word_probability"

    document = build_transcript(sentences, words, meta, include_words=include_words)
    document["confidence_coverage"] = confidence_coverage
    document["confidence_method"] = confidence_method
    emit_vtt = bool(config.get("emitVtt", True))
    emit_sidecar = bool(config.get("emitSpeakerSidecar", True))
    publish_managed = bool(config.get("publishManagedOutputs", False))
    if publish_managed and not emit_vtt:
        raise NodeContractError(
            "publishManagedOutputs requires emitVtt=true because the managed caption "
            "representation is part of the durable output contract"
        )

    # Match S3Helpers.put_json byte-for-byte so the SHA-256 describes the object copied
    # to Derived, not a second serialization that merely represents the same document.
    transcript_body = json.dumps(document, default=str).encode("utf-8")
    vtt_body = to_webvtt(sentences).encode("utf-8") if emit_vtt else None

    transcript_uri = ctx.s3.node_artifact_uri(ctx.instance_id, TRANSCRIPT_NAME)
    ctx.s3.put_json(transcript_uri, document)
    bucket, transcript_key = _split(transcript_uri)

    vtt_uri: str | None = None
    vtt_key: str | None = None
    if vtt_body is not None:
        vtt_uri = ctx.s3.node_artifact_uri(ctx.instance_id, VTT_NAME)
        # WebVTT is text/vtt, not JSON — a player served application/json ignores it.
        ctx.s3.put_bytes(vtt_uri, vtt_body, "text/vtt")
        _, vtt_key = _split(vtt_uri)

    caption_output: dict[str, object] | None = None
    transcript_output: dict[str, object] | None = None
    if publish_managed:
        asset_id = _clean_config_id(config.get("assetId"))
        if not asset_id:
            raise NodeContractError(
                "publishManagedOutputs requires a resolved assetId so deterministic "
                "representation ids and tenant-scoped managed keys can be derived"
            )
        derived_bucket = getattr(ctx, "derived_bucket", "") or os.environ.get("DERIVED_BUCKET", "")
        if not derived_bucket:
            raise NodeContractError("DERIVED_BUCKET not configured (ctx.derived_bucket empty)")

        caption_representation_id = rep_identity.role_representation_id(
            ctx.tenant_id, asset_id, ROLE_TEXT_CAPTION
        )
        transcript_representation_id = rep_identity.role_representation_id(
            ctx.tenant_id, asset_id, ROLE_TEXT_TRANSCRIPT
        )
        transcript_hash = hashlib.sha256(transcript_body).hexdigest()
        vtt_hash = hashlib.sha256(vtt_body or b"").hexdigest()
        transcript_managed_uri = (
            f"s3://{derived_bucket}/"
            f"{_derived_key(ctx.tenant_id, asset_id, transcript_representation_id, 'transcript.json', transcript_hash)}"
        )
        caption_managed_uri = (
            f"s3://{derived_bucket}/"
            f"{_derived_key(ctx.tenant_id, asset_id, caption_representation_id, 'captions.vtt', vtt_hash)}"
        )
        assert vtt_uri is not None  # publish_managed requires emitVtt above
        ctx.s3.copy_to_managed(
            staged_uri=transcript_uri,
            destination_uri=transcript_managed_uri,
            content_type="application/json",
        )
        ctx.s3.copy_to_managed(
            staged_uri=vtt_uri,
            destination_uri=caption_managed_uri,
            content_type="text/vtt",
        )

        source_representation_id = _clean_config_id(config.get("sourceRepresentationId"))
        speech_representation_id = _clean_config_id(config.get("speechRepresentationId"))
        common_summary: dict[str, object] = {
            "schema": TRANSCRIPTION_SUMMARY_SCHEMA,
            "language": meta.language,
            "language_confidence": meta.language_confidence,
            "duration_seconds": round(meta.audio_duration_sec, 3),
            "cue_count": len(sentences),
            "sentence_count": int(document["num_sentences"]),
            "word_count": len(words) if include_words else 0,
            "speaker_count": int(document["num_global_speakers"]),
            "has_word_timings": bool(include_words and words),
            "has_speaker_labels": any(sentence.speaker_id for sentence in sentences),
            "confidence_coverage": confidence_coverage,
            "confidence_method": confidence_method,
            "source_representation_id": source_representation_id or None,
            "speech_representation_id": speech_representation_id or None,
        }
        caption_output = _managed_descriptor(
            representation_id=caption_representation_id,
            uri=caption_managed_uri,
            kind="text",
            format_="vtt",
            body=vtt_body or b"",
            technical={
                "mediaType": "timed_text",
                "format": "vtt",
                "language": meta.language,
                "cue_count": len(sentences),
                "duration_seconds": round(meta.audio_duration_sec, 3),
                "has_voice_spans": any(sentence.speaker_id for sentence in sentences),
                "confidence_coverage": confidence_coverage,
                "confidence_method": confidence_method,
            },
            embedded_metadata={
                **common_summary,
                "document_kind": "caption",
                "sibling_representation_id": transcript_representation_id,
            },
        )
        transcript_output = _managed_descriptor(
            representation_id=transcript_representation_id,
            uri=transcript_managed_uri,
            kind="text",
            format_="json",
            body=transcript_body,
            technical={
                "mediaType": "text",
                "format": "json",
                "schema": TRANSCRIPT_DOCUMENT_SCHEMA,
                "language": meta.language,
                "sentence_count": int(document["num_sentences"]),
                "word_count": len(words) if include_words else 0,
                "speaker_count": int(document["num_global_speakers"]),
                "duration_seconds": round(meta.audio_duration_sec, 3),
                "confidence_coverage": confidence_coverage,
                "confidence_method": confidence_method,
            },
            embedded_metadata={
                **common_summary,
                "document_kind": "transcript",
                "sibling_representation_id": caption_representation_id,
            },
        )

    speakers_key: str | None = None
    if emit_sidecar:
        speakers_uri = ctx.s3.node_artifact_uri(ctx.instance_id, SPEAKERS_NAME)
        ctx.s3.put_json(speakers_uri, _speaker_document(sentences, data))
        _, speakers_key = _split(speakers_uri)

    pointers = build_pointers(
        output_bucket=bucket,
        output_prefix=transcript_key.rsplit("/", 2)[0],
        transcript_key=transcript_key,
        vtt_key=vtt_key or "",
        speakers_key=speakers_key or "",
        num_global_speakers=int(document["num_global_speakers"]),  # type: ignore[arg-type]
        num_sentences=int(document["num_sentences"]),  # type: ignore[arg-type]
        clustering_method=meta.clustering_method,
        outliers_removed=meta.outliers_removed,
    )
    # An object that was not written has no key. `build_pointers` is shared with 1.0.0
    # and takes strings, so the null is applied here rather than in the shape owner.
    if not emit_vtt:
        pointers["final_transcript_vtt"] = None
    if not emit_sidecar:
        pointers["global_speakers"]["global_speakers_key"] = None  # type: ignore[index]

    # JSON and WebVTT retain sentence granularity; only the timeline plane
    # projects adjacent same-speaker sentences into actual turns.
    speaker_turn_gap = _as_float(
        config.get("speakerTurnMergeGapSeconds"), DEFAULT_SPEECH_GAP_SPLIT_SECONDS
    )
    segment_items, clamped, dropped = to_speaker_turn_items(
        sentences,
        words,
        media_duration_s=meta.audio_duration_sec,
        max_gap_seconds=speaker_turn_gap,
    )
    pointers["segments"] = segment_items
    pointers["segments_count"] = len(segment_items)
    pointers["sentence_count"] = len(sentences)
    pointers["confidence_coverage"] = confidence_coverage
    pointers["confidence_method"] = confidence_method
    pointers["segments_clamped"] = clamped
    pointers["segments_dropped"] = dropped
    # The reference sentence shape is exactly seven fields, so an inferred label cannot be
    # marked on the row. It is reported here and in the journal instead: a reviewer can see
    # how much of the attribution came from a neighbour rather than from a voiceprint, and
    # `unlabelled_sentences` is what remains genuinely unattributed after the fill.
    pointers["speaker_labels_filled"] = speaker_labels_filled
    pointers["unlabelled_sentences"] = sum(1 for s in sentences if not s.speaker_id)
    # Every timestamp the snap moved, and the speech it recovered. A change that rewrites turn
    # boundaries across the whole transcript has to be visible in the output, not inferred by
    # diffing against a previous run.
    pointers["snap_edges_moved"] = snap_edges_moved
    pointers["snap_seconds_added"] = round(snap_seconds_added, 3)
    # Sentences cut where they bridged silence no speech region covered. Reported for the same
    # reason: it changes the sentence count and every id after the first cut.
    pointers["speech_gap_cuts"] = speech_gap_cuts
    # Managed descriptors are null for configurations migrated from 1.1.0. The 1.7.0
    # Transcription & Diarization pipeline enables publication and registers both blocks.
    pointers["caption"] = caption_output
    pointers["transcript"] = transcript_output
    pointers["language"] = meta.language

    ctx.logger.info(
        "diarization output assembled",
        extra={
            "num_sentences": document["num_sentences"],
            "num_global_speakers": document["num_global_speakers"],
            "words_included": include_words and bool(words),
            "transcript_key": transcript_key,
            "vtt_written": emit_vtt,
            "speaker_sidecar_written": emit_sidecar,
            "segments": len(segment_items),
            "segments_clamped": clamped,
            "segments_dropped": dropped,
            "speaker_labels_filled": speaker_labels_filled,
            "unlabelled_sentences": pointers["unlabelled_sentences"],
            "snap_edges_moved": snap_edges_moved,
            "snap_seconds_added": pointers["snap_seconds_added"],
        },
    )
    return NodeOutput(data=pointers)


def _split(uri: str) -> tuple[str, str]:
    """``s3://bucket/key`` → ``(bucket, key)``.

    Local rather than imported from the layer's ``parse_s3_uri`` only to keep this
    module importable by the unit tests without the layer present.
    """
    rest = uri[len("s3://") :] if uri.startswith("s3://") else uri
    bucket, _, key = rest.partition("/")
    return bucket, key
