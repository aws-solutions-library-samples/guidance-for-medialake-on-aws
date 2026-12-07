"""Model-free core for the MOSS-Transcribe-Diarize serving container.

Everything in this module is pure and importable WITHOUT torch, transformers or the
MOSS package, so it can be unit-tested on CPU in CI (the image is 8 GB and GPU-only).
``serve.py`` owns the model load and the HTTP surface and calls into here for the
decisions that have to be exact: the token budget, mapping the model's raw
``[start][Sxx]text[end]`` output onto the asset timeline, lifting acoustic-event markup
out of the spoken text, and assembling the ``speech-transcript.v1`` document the contract
in ``contracts/speech-transcript`` defines.

Why a seam at all. The parts that are expensive to get wrong are arithmetic and string
handling, not the forward pass: a timestamp that forgets to add the region offset puts
every cue in a long asset at the wrong place; a token budget that is off by the audio
tokens the prompt already spends silently truncates a 90-minute window; an event marker
left inside ``text`` corrupts the transcript a user reads. Those are exactly the things a
CPU test can pin, and they are kept here so it can.

The transcript parser itself is MOSS' own ``parse_transcript`` (``moss_transcribe_diarize``),
not a reimplementation — reproducing its state machine would be a second, diverging source
of truth for the output grammar. ``serve.py`` passes the parsed
``(start, end, speaker, text)`` tuples in; this module shapes them.

"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

# --------------------------------------------------------------------------- identity

SCHEMA_ID = "speech-transcript.v1"
CANDIDATE_ID = "moss_native"
MODEL_ID = "moss-transcribe-diarize-0-9b"

#: The reviewed pins, mirrored from AUDIO_MODELS["moss-transcribe-diarize-0-9b"] /
#: the serving-image spec so the written document records exactly what ran. These are
#: provenance strings only; the authoritative digests are verified against the files on
#: the mount at startup (see serve.py), never trusted from here.
MODEL_REVISION = "704aa4a9c304e8520be88901e0d1960158ef5b15"
CODE_REVISION = "e3bdd93f8ad58418e04659818efd5fd87a0bc486"

#: config.json rate used to bound the token budget against the context window.
AUDIO_TOKENS_PER_SECOND = 12.5
#: config.json max_position_embeddings — the hard ceiling the budget must leave room under.
MAX_POSITION_EMBEDDINGS = 131072
#: generation_config default; also the budget floor, so a short window is never starved.
DEFAULT_MAX_NEW_TOKENS = 5120
#: The model's audio front end rate — the only sample rate a window may arrive at.
REQUIRED_SAMPLE_RATE = 16000

#: Reserve left for the rendered prompt and chat-template scaffolding when sizing the
#: budget against the context window. A constant rather than the measured prompt length
#: because the budget is computed before the prompt is tokenised and only needs to be a
#: safe over-estimate; the real prompt is a few dozen tokens.
_PROMPT_RESERVE_TOKENS = 2048
#: Per-second text-token allowance added on top of a fixed base. MEASURED, not estimated:
#: the output carries a speaker tag and two timestamps per segment, so it runs well above
#: the ~3 tok/s of bare conversational text. On six AMI meetings (test deployment, 2026-10-21) the
#: model generated 4.6-9.7 tok/s of covered audio, and the earlier 6.0 cut three of five
#: 14-21 minute meetings short (token_budget_exhausted, 2-6 minutes of speech lost).
#: 16 tok/s is ~1.6x the densest meeting. Unused budget costs nothing (generation stops
#: at EOS), and the context-window clamp below stays the real ceiling: a 90-minute
#: single pass is clamped to ~11.4 tok/s by it.
_TOKENS_PER_SECOND_BUDGET = 16.0
_BUDGET_BASE_TOKENS = 1024

#: Floating-point slack when clamping an end time to the region, matching the contract's
#: ``end <= duration + 0.5`` invariant: a model's final segment can round a hair past the
#: region end without that being an error.
_DURATION_SLACK = 0.5


class TranscriptBuildError(ValueError):
    """The parsed output cannot be shaped into a valid document."""


# --------------------------------------------------------------------------- token budget


def token_budget(seconds: float, *, override: int | None = None) -> int:
    """The ``max_new_tokens`` to generate for a window of ``seconds`` of audio.

    ``clamp(ceil(seconds * 16.0) + 1024, 5120, 131072 - ceil(12.5 * seconds) - 2048)``.

    The lower bound (``DEFAULT_MAX_NEW_TOKENS``) keeps a short window from being starved;
    the upper bound is what the context window has left once the audio tokens
    (``12.5 * seconds``) and a prompt reserve are accounted for, so generation can never be
    asked to run past the position-embedding ceiling. ``override`` (options.maxNewTokens)
    replaces the computed request but is still clamped to the same window — a caller may
    ask for fewer or more tokens, not for an impossible number.

    When the two bounds cross — a window so long the audio alone leaves less than the floor
    — the upper bound wins: it is a real limit of the model, where the floor is only a
    comfort minimum. The caller treats hitting it as ``token_budget_exhausted``.
    """
    if seconds < 0:
        raise TranscriptBuildError(f"seconds must be non-negative, got {seconds}")

    audio_tokens = math.ceil(AUDIO_TOKENS_PER_SECOND * seconds)
    ceiling = MAX_POSITION_EMBEDDINGS - audio_tokens - _PROMPT_RESERVE_TOKENS
    if ceiling < 1:
        # The audio alone exceeds the context window; nothing can be generated. One token
        # keeps generate() legal and the caller reports exhaustion immediately.
        return 1

    if override is not None:
        requested = int(override)
    else:
        requested = math.ceil(_TOKENS_PER_SECOND_BUDGET * seconds) + _BUDGET_BASE_TOKENS

    floor = min(DEFAULT_MAX_NEW_TOKENS, ceiling)
    return max(floor, min(requested, ceiling))


def budget_exhausted(generated_tokens: int, budget: int, *, unterminated_tail: bool) -> bool:
    """Whether generation ran out of room rather than finishing.

    Two signals, either sufficient: the decoder emitted at least as many tokens as the
    budget allowed (it was cut off, not stopped by EOS), or the raw text ends mid-segment
    (an open ``[start][Sxx]…`` the parser could not close). Both mean the transcript is
    truncated and the document is ``incomplete / token_budget_exhausted``.
    """
    return generated_tokens >= budget or unterminated_tail


#: How much of a region's end may carry no transcript before an under-budget run is called an
#: early stop. Normal endings leave a gap: credits, music, silence — measured 4-90 s on eight
#: 23-30 minute TV episodes. A 46-minute episode in one pass stopped 655 s short, under budget
#: (16,346 of 45,053 tokens). Both bounds must be exceeded: the absolute one so a short window
#: is not flagged for a quiet minute, the fraction so a long one is not flagged for its credits.
EARLY_STOP_MIN_GAP_SECONDS = 300.0
EARLY_STOP_MIN_GAP_FRACTION = 0.10


def stopped_early(last_segment_end: float | None, region_start: float, region_end: float) -> bool:
    """Whether a run that was NOT cut off by its budget still left a long untranscribed tail.

    The model ends generation (EOS) by itself. When that happens with many minutes of the
    region still ahead, the document is incomplete for a reason a larger budget cannot fix —
    the remedy is a shorter window. A region with no segments at all is not an early stop:
    an empty transcript is the honest answer for music, silence or a tone.
    """
    if last_segment_end is None:
        return False
    span = region_end - region_start
    gap = region_end - last_segment_end
    return gap >= EARLY_STOP_MIN_GAP_SECONDS and gap >= EARLY_STOP_MIN_GAP_FRACTION * span


def has_unterminated_tail(raw_text: str) -> bool:
    """True when the raw output ends inside an unclosed segment.

    MOSS segments are ``[start][Sxx]text[end]``. After removing every complete segment, a
    healthy transcript leaves only whitespace. If the trailing remainder still opens a bracket
    group — a ``[start]`` or ``[start][Sxx]…`` that never reached its closing ``[end]`` — the
    generation was cut off before the final segment terminated. Deliberately conservative: it
    only flags a remainder that clearly began a new bracketed segment, so ordinary trailing
    punctuation after a closed segment is not a tail.
    """
    stripped = raw_text.strip()
    if not stripped:
        return False
    # Everything after the last complete segment.
    matches = list(_SEGMENT.finditer(stripped))
    remainder = stripped[matches[-1].end() :] if matches else stripped
    return "[" in remainder


# --------------------------------------------------------------------------- events


@dataclass(frozen=True)
class Event:
    """An acoustic-event marker lifted out of a segment's spoken text."""

    label: str


#: Acoustic-event markup. The upstream model card states MOSS "can also emit optional
#: acoustic event annotations" but the repo pins no taxonomy and the parser carries event
#: text inside a segment's ``text`` (it only treats ``[timestamp]`` / ``[Sxx]`` brackets
#: specially). So events surface as bracketed or parenthesised non-speech tokens WITHIN the
#: text, e.g. ``(applause)``, ``[music]``, ``<laughter>``. This pattern lifts a marker that
#: occupies a whole bracketed/parenthesised group; it is intentionally conservative so a
#: genuine spoken aside in parentheses is far less likely to be mis-lifted than a one-word
#: non-speech tag.
#:
#: UNVERIFIED: the exact markup MOSS emits is only observable from a GPU smoke run (tasks.md
#: P0 "event markup" is still open). If the real markup differs, only this regex and
#: ``_EVENT_WORDS`` change — the contract placement (events[] never inside text) does not.
_EVENT_GROUP = re.compile(r"[\(\[\<]\s*([^\(\)\[\]\<\>]{1,40}?)\s*[\)\]\>]")

#: A bracketed group is treated as an event only when its content is a single short
#: non-speech token (letters/spaces/hyphen, at most three words). This keeps a bracketed
#: spoken clause — "(and I quote)" — in the text while lifting "(applause)" / "[music]".
_EVENT_CONTENT = re.compile(r"^[A-Za-z][A-Za-z \-]{0,38}$")
_MAX_EVENT_WORDS = 3


def extract_events(text: str) -> tuple[str, list[str]]:
    """Split spoken text from acoustic-event markers.

    Returns ``(clean_text, [event_label, ...])`` in document order. The event text never
    stays in ``clean_text`` (contract: "event text never appears inside a segment's text").
    A bracketed group that does not look like a short non-speech tag is left untouched in
    the text, so ordinary bracketed prose survives.
    """
    events: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        content = match.group(1).strip()
        if _EVENT_CONTENT.match(content) and len(content.split()) <= _MAX_EVENT_WORDS:
            events.append(content.lower())
            return " "
        return match.group(0)

    cleaned = _EVENT_GROUP.sub(_replace, text)
    # Collapse the whitespace a lifted marker leaves behind.
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned, events


# --------------------------------------------------------------------------- segments


@dataclass
class RawSegment:
    """One parsed MOSS segment, in window-relative seconds (what parse_transcript yields)."""

    start: float
    end: float
    speaker: str
    text: str


# --------------------------------------------------------------------------- parsing

#: Matches one ``[start][Sxx]text[end]`` segment. The timestamps are digits with an optional
#: single decimal point (MOSS emits seconds); the speaker is ``S`` + digits; the text is
#: everything up to the next ``[``. This is a model-free reading of the same grammar MOSS'
#: own ``transcript_parser`` implements as a character state machine. In the container,
#: ``serve.py`` uses MOSS' ``parse_transcript`` directly (the authoritative implementation);
#: this function is the CPU-testable equivalent used by the tests and as a fallback, so the
#: grammar is pinned in one place a test can reach without importing the MOSS package.
_SEGMENT = re.compile(
    r"\[(?P<start>\d+(?:\.\d+)?)\]"
    r"\[(?P<speaker>S\d+)\]"
    r"(?P<text>[^\[]*)"
    r"\[(?P<end>\d+(?:\.\d+)?)\]"
)


def parse_segments(text: str) -> list[RawSegment]:
    """Parse MOSS ``[start][Sxx]text[end]`` output into window-relative segments.

    A model-free equivalent of MOSS' ``parse_transcript``: it reads the same grammar and, like
    the upstream parser, is lenient — content that does not form a complete segment is skipped
    rather than raising, so an unterminated tail yields the segments before it and the caller
    detects the shortfall via :func:`has_unterminated_tail`. Only segments whose ``end >=
    start`` are kept.
    """
    segments: list[RawSegment] = []
    for match in _SEGMENT.finditer(text):
        start = float(match.group("start"))
        end = float(match.group("end"))
        if end < start:
            continue
        body = match.group("text").strip()
        if not body:
            continue
        segments.append(RawSegment(start=start, end=end, speaker=match.group("speaker"), text=body))
    return segments


@dataclass
class BuiltSegment:
    """A finished contract segment plus the event markers lifted from it."""

    segment_id: str
    start: float
    end: float
    text: str
    speaker_id: str
    native_speaker: str
    events: list[str] = field(default_factory=list)


def _clamp_to_region(
    start: float, end: float, region_start: float, region_end: float
) -> tuple[float, float]:
    """Offset window-relative times to asset time and clamp to the region.

    MOSS times are relative to the cropped window, so the region's asset-time start is
    added back (contract: times are on the asset timeline, the container rebases them).
    The result is clamped into ``[region_start, region_end + slack]`` and ``end`` is never
    left before ``start`` — a model that rounds a hair past the crop must not produce a
    cue outside the asset.
    """
    asset_start = start + region_start
    asset_end = end + region_start
    lo = region_start
    hi = region_end + _DURATION_SLACK
    asset_start = min(max(asset_start, lo), hi)
    asset_end = min(max(asset_end, lo), hi)
    if asset_end < asset_start:
        asset_end = asset_start
    return asset_start, asset_end


def build_segments(
    raw: list[RawSegment],
    *,
    region_start: float,
    region_end: float,
) -> tuple[list[BuiltSegment], list[str]]:
    """Shape parsed MOSS segments into contract segments on the asset timeline.

    Applies, per segment, in order: event extraction (so ``text`` is speech only), timeline
    offset + region clamp, and contiguous ``seg_00000``… ids assigned in input (time) order.
    Returns ``(segments, ordered_speaker_labels)`` where the labels are the native ``Sxx``
    in first-appearance order — the order the document's ``speakers`` array must use.

    A segment whose spoken text is empty AFTER event extraction (the model emitted only an
    event marker for that span) is dropped from ``segments`` but its event is still
    returned on the surviving :class:`BuiltSegment` ordering via the events list, so no
    acoustic event is lost. An event-only span attaches its events to a zero-length marker
    the caller turns into an ``events[]`` entry.
    """
    built: list[BuiltSegment] = []
    speaker_order: list[str] = []
    index = 0

    for seg in raw:
        clean_text, events = extract_events(seg.text)
        asset_start, asset_end = _clamp_to_region(seg.start, seg.end, region_start, region_end)
        native = seg.speaker
        # Registered only by SPOKEN text. A label that appears solely on event-only spans
        # would be a speaker with no segments and no activity: downstream it counts as a
        # person, can never be linked across windows, and marks the asset window_partial.
        if clean_text and native not in speaker_order:
            speaker_order.append(native)

        if not clean_text:
            # Event-only span: keep the events (attached to a synthetic, textless carrier
            # so the caller can emit them into events[]) but do not create a spoken segment.
            if events:
                built.append(
                    BuiltSegment(
                        segment_id="",  # not a real segment; carries events only
                        start=asset_start,
                        end=asset_end,
                        text="",
                        speaker_id=native,
                        native_speaker=native,
                        events=events,
                    )
                )
            continue

        built.append(
            BuiltSegment(
                segment_id=f"seg_{index:05d}",
                start=asset_start,
                end=asset_end,
                text=clean_text,
                speaker_id=native,
                native_speaker=native,
                events=events,
            )
        )
        index += 1

    return built, speaker_order


# --------------------------------------------------------------------------- config hash


def config_hash(effective_config: dict[str, Any]) -> str:
    """SHA-256 of the canonical JSON of the effective runtime config.

    Canonical = sorted keys, no insignificant whitespace, so the same configuration always
    hashes to the same value regardless of dict ordering. Recorded in provenance so two
    runs that claim the same config can be proven to have used it.
    """
    canonical = json.dumps(effective_config, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- document


def build_document(
    *,
    built: list[BuiltSegment],
    speaker_order: list[str],
    region_start: float,
    region_end: float,
    duration_seconds: float,
    language: str | None,
    status: str,
    incomplete_reason: str | None,
    warnings: list[dict[str, Any]],
    metrics: dict[str, Any],
    provenance: dict[str, Any],
    representation_id: str | None = None,
) -> dict[str, Any]:
    """Assemble the ``speech-transcript.v1`` container document for one window.

    ``speaker_scope`` is always ``window`` here: this container produces a single-window
    document with the native ``Sxx`` labels; asset-wide linking is the stitch node's job,
    and until then ``speaker_id`` IS the native label and ``link_method`` is
    null. Events carried on the built segments (including event-only spans) are collected
    into ``events[]`` and never left in any segment text.
    """
    speakers = [
        {
            "speaker_id": label,
            "native_label": label,
            "window_index": None,
            "identity_id": None,
            "link_method": None,
        }
        for label in speaker_order
    ]

    segments: list[dict[str, Any]] = []
    activity: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []

    for carrier in built:
        for label in carrier.events:
            events.append(
                {
                    "start": carrier.start,
                    "end": carrier.end,
                    "label": label,
                    "window_index": None,
                }
            )
        if not carrier.segment_id:
            continue  # event-only carrier, no spoken segment
        segments.append(
            {
                "segment_id": carrier.segment_id,
                "start": carrier.start,
                "end": carrier.end,
                "text": carrier.text,
                "speaker_id": carrier.speaker_id,
                "native_speaker": carrier.native_speaker,
                "window_index": None,
                "confidence": None,
                "timing_source": "native_model",
                "speaker_source": "native_model",
                "words": None,
            }
        )
        activity.append(
            {"start": carrier.start, "end": carrier.end, "speaker_id": carrier.speaker_id}
        )

    diarized = bool(speaker_order)

    return {
        "schema": SCHEMA_ID,
        "status": status,
        "incomplete_reason": incomplete_reason,
        "candidate_id": CANDIDATE_ID,
        "model_id": MODEL_ID,
        "language": language,
        "duration_seconds": duration_seconds,
        "capabilities": {
            "transcription": True,
            "segment_timestamps": True,
            "word_timestamps": False,
            "diarization": diarized,
        },
        "timeline": {
            "origin": "asset",
            "region": {"start": region_start, "end": region_end},
            "source_time_base": None,
            "rendition": {
                "sample_rate": REQUIRED_SAMPLE_RATE,
                "channels": 1,
                "representation_id": representation_id,
            },
        },
        "speaker_scope": "window",
        "speakers": speakers,
        "segments": segments,
        "speaker_activity": activity,
        "events": events,
        "warnings": warnings,
        "seams": [],
        "metrics": metrics,
        "provenance": provenance,
    }


def summarise(document: dict[str, Any]) -> dict[str, Any]:
    """The ack summary (I1) derived from a finished document.

    ``complete`` iff the document's status is complete; segment/speaker counts and audio
    seconds come straight off the document so the ack can never disagree with result.json.
    """
    return {
        "status": "complete" if document["status"] == "complete" else "incomplete",
        "segmentCount": len(document["segments"]),
        "speakerCount": len(document["speakers"]),
        "audioSeconds": document["metrics"].get("audio_seconds"),
        "incompleteReason": document["incomplete_reason"],
        "language": document["language"],
        # Said explicitly: the Models Service defaults an absent flag to True, which made a
        # no-speech window report diarized=true next to a document with diarization=false.
        "diarized": bool(document["capabilities"]["diarization"]),
        # The seconds this request held the GPU (generation runs under the inference
        # lock, one at a time). The Models Service prices the job on it at the
        # instance's hourly rate; the queue wait before it is not this job's compute.
        "computeSeconds": document["metrics"].get("inference_seconds"),
    }
