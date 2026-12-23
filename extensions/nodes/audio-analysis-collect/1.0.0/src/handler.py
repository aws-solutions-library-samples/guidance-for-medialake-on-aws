"""Collect a finished audio analysis job and write its timeline rows as a run artifact.

Runs after ``wait-for-async-job`` resumes the execution for an ``audio-analysis-submit``
job. Reads the Models Service's result document — one provider-neutral block per analysis
(``diarization``, ``musicDetection``, ``musicIdentification``, ``transcription`` or
``alignment``) — and turns it into the rows of one timeline lane:

* speaker diarization → ``audio.speaker-turns``: consecutive provider
  segments from the same non-empty ``SPEAKER_NN`` identity become one product
  turn when the gap is at most one second;
* music detection → ``audio.music-detection``: one row per window the provider found
  music in, labelled ``Music``;
* music identification → ``audio.music-identification``: one row per music event, with
  the recording's title, artist and album when it was matched;
* lyric alignment → ``audio.lyrics``: one row per sung line, ``label`` the line and
  ``words`` its timed words;
* lyric transcription → no rows. AudioShake's transcription model returns the lyrics as
  plain text with no timing, so there is nothing to place on a timeline and none is
  invented; the text travels as ``lyrics_text``. Use the alignment for a lyrics lane.

**The rows go to an artifact, never inline.** A two-hour asset yields hundreds of turns,
so the rows are written with ``medialake_node_core.artifact_io`` and only ``items_uri``
travels; ``update-asset-metadata`` reads it as ``itemsSourceUri``. The artifact is written
EVEN WHEN IT HOLDS NO ROWS: the writer then reads "this analysis ran and found nothing"
(which ``skipIfEmpty`` records as a no-op), whereas a null ``items_uri`` would fail it with
a missing-source error — on exactly the speech-only assets a music check is most likely to
see, and on every lyric transcription.

**Music regions for the next request.** Detection and identification also emit
``has_music`` and ``music_segments`` (``[{startMs, endMs}]``, merged where windows touch,
at most 200): the shape Separate Stems reads as its region hints, so a pipeline can
separate only the minutes that hold music.

**Rows are clamped to what was analysed.** AudioShake scores fixed 10-second windows, so
the last window can run past the end of the audio. A row ending past the provider's
reported duration is cut to it, and a row starting at or after it is dropped — a segment
that starts beyond the asset is refused by the segment plane, and the plane refuses the
whole batch for one bad row.

**Low-confidence matches are kept unless a threshold drops them (1.2.0).** By default
every music identification match is written as a match, because a weak match is a lead
for a rights reviewer. ``minIdentificationConfidence`` drops matches scored below it: the
event stays in the lane as unidentified music, so no music is hidden, and keeps every
score the provider gave plus ``matchDropped`` and the threshold. Every row carries every
score, because the lane is the only durable copy: the job's result document lives in the
pipeline-data bucket, which expires objects.

"""

from __future__ import annotations

import logging
import math
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from medialake_node_core.artifact_io import write_artifact  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = [
    "LANES",
    "LYRIC_ANALYSES",
    "MAX_MUSIC_REGIONS",
    "MUSIC_LABEL",
    "SPEAKER_TURN_JOIN_GAP_SECONDS",
    "UNIDENTIFIED_LABEL",
    "handler",
    "lyric_line_rows",
    "merge_music_regions",
    "music_detection_rows",
    "music_identification_rows",
    "read_result",
    "resolve_job_id",
    "resolve_min_confidence",
    "speaker_turn_rows",
    "transcription_text",
]

logger = logging.getLogger(__name__)

#: The result document version this node reads. A different version is refused rather
#: than guessed at: a moved field read as absent would write an empty lane and call it
#: complete.
RESULT_SCHEMA_VERSION = 1

#: Models Service mode -> the analysis it is, and the block the result stores it under.
_MODES: dict[str, tuple[str, str]] = {
    "audio-diarize": ("diarize", "diarization"),
    "audio-detect-music": ("detect-music", "musicDetection"),
    "audio-identify-music": ("identify-music", "musicIdentification"),
    "audio-transcribe": ("transcribe-lyrics", "transcription"),
    "audio-align": ("align-lyrics", "alignment"),
}

#: analysis -> the timeline lane its rows are shaped for. Informational here (the writing
#: step names the lane); recorded on the artifact so a reader months later knows what
#: the rows were for. A lyric transcription's artifact is always empty (no timing), but
#: it is lyrics, so it names the lane its text belongs to.
LANES: dict[str, str] = {
    "diarize": "audio.speaker-turns",
    "detect-music": "audio.music-detection",
    "identify-music": "audio.music-identification",
    "transcribe-lyrics": "audio.lyrics",
    "align-lyrics": "audio.lyrics",
}

#: The analyses whose result is lyrics: they emit ``lyrics_text``, ``language`` and
#: ``line_count``.
LYRIC_ANALYSES = frozenset({"transcribe-lyrics", "align-lyrics"})

#: The Models Service's cap on ``input.regions``: the regions exist to be handed to the
#: next request, and a longer list would be refused there.
MAX_MUSIC_REGIONS = 200

#: Regions this close are one region, in milliseconds. Adjacent windows meet exactly, but
#: each edge is rounded from seconds on its own.
MUSIC_REGION_JOIN_GAP_MS = 1

#: Adjacent provider diarization segments from the same speaker are one product
#: turn across this much silence. This is the same established boundary native
#: diarization uses; private rather than configurable so the two producers cannot
#: silently define "back to back" differently.
SPEAKER_TURN_JOIN_GAP_SECONDS = 1.0

#: The label of a detected music window — the lane's display field needs a value, and a
#: window says only that music plays there.
MUSIC_LABEL = "Music"

#: The label of a music event no recording was matched to. Written rather than skipped:
#: for a rights check, music nobody could identify is the row that matters most.
UNIDENTIFIED_LABEL = "Unidentified music"

#: The artifact stage every timeline lane's rows are written under.
_ARTIFACT_STAGE = "segments"


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _number(value: Any) -> float | None:
    """A finite number, or ``None``. A boolean is not a number here."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _entries(block: dict[str, Any], key: str) -> list[Any]:
    """The block's list of entries. Anything but a list is refused, not read as empty:
    an empty lane written from a malformed block would read as "nothing found"."""
    entries = block.get(key)
    if not isinstance(entries, list):
        raise ValueError(f"the analysis result's {key!r} is {type(entries).__name__}, not a list")
    return entries


def resolve_job_id(data: dict[str, Any]) -> str | None:
    """The job id from a resumed ``wait-for-async-job`` payload, or ``None``."""
    handle = _as_record(data.get("job_handle"))
    job_id = handle.get("job_id") or handle.get("jobId")
    return job_id if isinstance(job_id, str) and job_id else None


def resolve_min_confidence(value: Any, *, name: str = "minConfidence") -> float:
    """A confidence threshold setting as a number in ``[0, 1]``; absent or blank is 0.

    A numeric string is accepted because a template variable substituted into the
    configuration arrives as text.

    Raises:
        ValueError: The value is set but is not a number between 0 and 1.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0.0
    number: float | None
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            number = None
    else:
        number = _number(value)
    if number is None or not math.isfinite(number) or not 0.0 <= number <= 1.0:
        raise ValueError(f"{name} must be a number between 0 and 1; got {value!r}")
    return number


def read_result(document: Any) -> tuple[str, dict[str, Any]]:
    """The analysis a result document holds, and its block.

    Raises:
        ValueError: The document is not a version-1 result of a known analysis mode, or
            it lacks that mode's block.
    """
    record = _as_record(document)
    version = record.get("schemaVersion")
    if version != RESULT_SCHEMA_VERSION:
        raise ValueError(
            f"the analysis result has schemaVersion {version!r}; this node reads "
            f"{RESULT_SCHEMA_VERSION}"
        )
    mode = record.get("mode")
    if mode not in _MODES:
        raise ValueError(
            f"the analysis result has mode {mode!r}, which is not one of {sorted(_MODES)}"
        )
    analysis, key = _MODES[mode]
    block = record.get(key)
    if not isinstance(block, dict):
        raise ValueError(f"the {mode} result carries no {key!r} block")
    return analysis, block


def _span(start: Any, end: Any, limit: float | None) -> tuple[float, float] | None:
    """A row's seconds, clamped to ``[0, limit]``, or ``None`` when nothing is left."""
    begin = _number(start)
    finish = _number(end)
    if begin is None or finish is None:
        return None
    begin = max(0.0, begin)
    if limit is not None:
        if begin >= limit:
            return None
        finish = min(finish, limit)
    return (begin, finish) if finish > begin else None


def _row(span: tuple[float, float], payload: dict[str, Any]) -> dict[str, Any]:
    """One segment row in the shape Update Asset Metadata writes verbatim (rate 1 = seconds)."""
    start, end = span
    return {
        "timeRange": {
            "start_time": {"value": start, "rate": 1},
            "duration": {"value": end - start, "rate": 1},
        },
        "payload": payload,
    }


def speaker_turn_rows(
    block: dict[str, Any], *, limit: float | None
) -> tuple[list[dict[str, Any]], int, int | None]:
    """Consecutive speaker turns as ``audio.speaker-turns`` rows.

    AudioShake may split uninterrupted speech from one speaker into many adjacent
    provider segments. The product lane's unit is the consecutive SPEAKER TURN,
    so valid provider segments merge when the immediately preceding valid segment
    carries the same non-empty machine speaker identity and the gap is at most
    :data:`SPEAKER_TURN_JOIN_GAP_SECONDS`. Touching and overlapping segments merge;
    a different speaker, a larger gap, an out-of-order start, or an invalid/blank
    entry is a boundary. The merge happens here, before persistence, so the Assets
    API, marker count, timeline and Segment Metadata list all see the same rows.

    ``speaker`` remains the provider's exact ``SPEAKER_NN`` tag — display-name
    equality is never enough to merge identities — and ``label`` repeats it because
    AudioShake diarization carries no transcript text. ``confidence`` remains the
    provider's whole-file speaker-assignment score, stamped on every merged turn;
    it is omitted when the provider gave none.

    Returns:
        ``(rows, dropped, num_speakers)``. ``num_speakers`` is the provider's
        count, else the distinct speakers among valid source segments, else
        ``None``.
    """
    confidence = _number(_as_record(block.get("confidence")).get("assignment"))
    rows: list[dict[str, Any]] = []
    dropped = 0
    speakers: set[str] = set()
    pending_speaker: str | None = None
    pending_start = pending_end = 0.0

    def flush_pending() -> None:
        nonlocal pending_speaker
        if pending_speaker is None:
            return
        payload: dict[str, Any] = {"label": pending_speaker, "speaker": pending_speaker}
        if confidence is not None:
            payload["confidence"] = confidence
        rows.append(_row((pending_start, pending_end), payload))
        pending_speaker = None

    for entry in _entries(block, "segments"):
        record = _as_record(entry)
        speaker = _text(record.get("speaker"))
        span = _span(record.get("start"), record.get("end"), limit)
        if speaker is None or span is None:
            # An invalid entry is still an intervening provider fact. Flush so two
            # labelled segments on either side cannot bridge across missing truth.
            flush_pending()
            dropped += 1
            continue

        speakers.add(speaker)
        start, end = span
        can_merge = (
            pending_speaker == speaker
            and start >= pending_start
            and start - pending_end <= SPEAKER_TURN_JOIN_GAP_SECONDS
        )
        if can_merge:
            pending_end = max(pending_end, end)
            continue

        flush_pending()
        pending_speaker = speaker
        pending_start = start
        pending_end = end

    flush_pending()

    reported = block.get("numSpeakers")
    if isinstance(reported, int) and not isinstance(reported, bool) and reported >= 0:
        num_speakers: int | None = reported
    else:
        num_speakers = len(speakers) if speakers else None
    return rows, dropped, num_speakers


def music_detection_rows(
    block: dict[str, Any], *, min_confidence: float, limit: float | None
) -> tuple[list[dict[str, Any]], list[tuple[float, float]], int, int]:
    """Music windows as ``audio.music-detection`` rows.

    Every window the provider returned is music (it reports only the windows it found
    music in); ``min_confidence`` drops the ones it scored below the threshold. A window
    with no score is kept: the threshold filters what the provider judged, and it judged
    this one music.

    Returns:
        ``(rows, spans, dropped, filtered)`` — the spans feed :func:`merge_music_regions`;
        ``dropped`` counts unusable entries, ``filtered`` the windows under the threshold.
    """
    rows: list[dict[str, Any]] = []
    spans: list[tuple[float, float]] = []
    dropped = filtered = 0
    for entry in _entries(block, "segments"):
        record = _as_record(entry)
        span = _span(record.get("start"), record.get("end"), limit)
        if span is None:
            dropped += 1
            continue
        confidence = _number(record.get("confidence"))
        if confidence is not None and confidence < min_confidence:
            filtered += 1
            continue
        payload: dict[str, Any] = {"label": MUSIC_LABEL}
        if confidence is not None:
            payload["confidence"] = confidence
        rows.append(_row(span, payload))
        spans.append(span)
    return rows, spans, dropped, filtered


def music_identification_rows(
    block: dict[str, Any], *, limit: float | None, min_identification_confidence: float = 0.0
) -> tuple[list[dict[str, Any]], list[tuple[float, float]], int, int, int]:
    """Music events as ``audio.music-identification`` rows.

    An event the provider says holds no music is skipped. An identified event is labelled
    with its title (else :data:`UNIDENTIFIED_LABEL`) and carries ``title``, ``artist``
    (the artists joined with ", ") and ``album`` — the lane's governed fields — plus the
    cue-sheet facts the lane does not govern (``recordLabel``, ``releaseDate``, ``isrc``)
    and both scores. ``confidence`` is the identification score for a matched event and
    the detection score otherwise. ``recordLabel`` is the provider's ``label``, renamed
    because ``label`` is the lane's display field.

    **A match scored below ``min_identification_confidence`` is dropped, not the music.**
    The event is written as unidentified music — no title, artist, album or other
    recording facts, so search does not surface the match — but it keeps BOTH scores,
    ``matchDropped: true`` and the ``identificationThreshold`` it fell under, so the row
    says what was found and why it is not shown as a match. Removing the row instead would
    hide music from a rights check, and its scores would survive only in the job's result
    document, which the pipeline-data bucket expires. A match with no identification
    score is kept: the threshold filters what the provider scored. The default, 0, keeps
    every match.

    Returns:
        ``(rows, spans, dropped, identified, demoted)`` — ``identified`` counts the
        matches written as matches, ``demoted`` the matches dropped under the threshold.
    """
    rows: list[dict[str, Any]] = []
    spans: list[tuple[float, float]] = []
    dropped = identified = demoted = 0
    for entry in _entries(block, "events"):
        record = _as_record(entry)
        is_identified = record.get("musicIdentified") is True
        if record.get("musicDetected") is not True and not is_identified:
            continue
        span = _span(record.get("start"), record.get("end"), limit)
        if span is None:
            dropped += 1
            continue
        detection = _number(record.get("detectionConfidence"))
        identification = _number(record.get("identificationConfidence"))
        below_threshold = (
            is_identified
            and identification is not None
            and identification < min_identification_confidence
        )
        is_match = is_identified and not below_threshold
        title = _text(record.get("title")) if is_match else None
        payload: dict[str, Any] = {"label": title or UNIDENTIFIED_LABEL}
        confidence = identification if is_match and identification is not None else detection
        if confidence is not None:
            payload["confidence"] = confidence
        if is_match:
            raw_artists = record.get("artists")
            listed = raw_artists if isinstance(raw_artists, list) else [raw_artists]
            artists = [name for name in (_text(a) for a in listed) if name]
            facts = {
                "title": title,
                "artist": ", ".join(artists) or None,
                "album": _text(record.get("album")),
                "recordLabel": _text(record.get("label")),
                "releaseDate": _text(record.get("releaseDate")),
                "isrc": _text(record.get("isrc")),
            }
            payload.update({key: value for key, value in facts.items() if value})
        payload["musicIdentified"] = is_match
        # Every score the provider gave is kept, on every row: a dropped match keeps the
        # identification score that dropped it.
        if detection is not None:
            payload["detectionConfidence"] = detection
        if identification is not None:
            payload["identificationConfidence"] = identification
        if below_threshold:
            payload["matchDropped"] = True
            payload["identificationThreshold"] = min_identification_confidence
        rows.append(_row(span, payload))
        spans.append(span)
        identified += int(is_match)
        demoted += int(below_threshold)
    return rows, spans, dropped, identified, demoted


def lyric_line_rows(
    block: dict[str, Any], *, language: str | None, limit: float | None
) -> tuple[list[dict[str, Any]], int, int]:
    """Aligned lyric lines as ``audio.lyrics`` rows: one row per sung line.

    ``label`` is the line — the lane's display and search field, where every lyrics
    producer puts the sung text — and ``words`` its timed words, ``[{start, end, text}]``
    in seconds on the asset's timeline, clamped as the line is. ``words`` is not one of
    the lane's governed fields; `lyric-segment-schema` declares its block open, so it is
    stored and returned, but it is neither searchable nor filterable. ``language`` is stamped on every line when known.
    AudioShake scores nothing here, so no ``confidence`` is written.

    A line or word with unreadable times or no text is dropped and counted, and a line
    keeps the words that are readable.

    Returns:
        ``(rows, dropped, word_count)``.
    """
    rows: list[dict[str, Any]] = []
    dropped = word_count = 0
    for entry in _entries(block, "lines"):
        record = _as_record(entry)
        text = _text(record.get("text"))
        span = _span(record.get("start"), record.get("end"), limit)
        if text is None or span is None:
            dropped += 1
            continue
        raw_words = record.get("words")
        words: list[dict[str, Any]] = []
        for raw in raw_words if isinstance(raw_words, list) else []:
            word = _as_record(raw)
            word_text = _text(word.get("text"))
            word_span = _span(word.get("start"), word.get("end"), limit)
            if word_text is None or word_span is None:
                dropped += 1
                continue
            words.append({"start": word_span[0], "end": word_span[1], "text": word_text})
        payload: dict[str, Any] = {"label": text}
        if language:
            payload["language"] = language
        payload["words"] = words
        rows.append(_row(span, payload))
        word_count += len(words)
    return rows, dropped, word_count


def transcription_text(block: dict[str, Any]) -> str:
    """A lyric transcription's text. Empty is a real answer (nothing was sung).

    Raises:
        ValueError: The block's ``text`` is not a string — read as empty, a malformed
            result would report an asset with lyrics as an instrumental.
    """
    text = block.get("text")
    if not isinstance(text, str):
        raise ValueError(f"the lyric transcription's 'text' is {type(text).__name__}, not a string")
    return text


def _ms(seconds: float) -> int:
    # Half-up, as the Models Service's own merge rounds (JavaScript's Math.round); the
    # times are never negative, so floor(x + 0.5) is exactly that.
    return int(math.floor(seconds * 1000 + 0.5))


def merge_music_regions(
    spans: list[tuple[float, float]], cap: int = MAX_MUSIC_REGIONS
) -> list[dict[str, int]]:
    """Music spans as region hints: milliseconds, merged where they touch, at most ``cap``.

    Over the cap, the regions separated by the SMALLEST gaps are merged first, so the
    extra non-music a downstream separation is handed — and billed for — is as little as
    the cap allows. Ties close the earliest gap. The same rule the Models Service applies
    to the detection block's own ``regions``.
    """
    limit = max(1, int(cap))
    ordered = sorted(
        (start, end) for start, end in ((_ms(s), _ms(e)) for s, e in spans) if end > start
    )
    merged: list[list[int]] = []
    for start, end in ordered:
        if merged and start - merged[-1][1] <= MUSIC_REGION_JOIN_GAP_MS:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    if len(merged) > limit:
        # Gap i lies between merged[i] and merged[i + 1].
        gaps = sorted(range(len(merged) - 1), key=lambda i: (merged[i + 1][0] - merged[i][1], i))
        closing = set(gaps[: len(merged) - limit])
        capped: list[list[int]] = []
        for index, region in enumerate(merged):
            if capped and (index - 1) in closing:
                capped[-1][1] = max(capped[-1][1], region[1])
            else:
                capped.append(list(region))
        merged = capped
    return [{"startMs": start, "endMs": end} for start, end in merged]


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Read the finished analysis job, write its rows as an artifact, emit the reference."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}
    handle_meta = _as_record(_as_record(data.get("job_handle")).get("metadata"))

    configured_asset = config.get("assetId")
    asset_id = (
        (configured_asset.strip() if isinstance(configured_asset, str) else "")
        or data.get("asset_id")
        or handle_meta.get("asset_id")
    )
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError(
            "Missing or unresolved asset_id; provide config.assetId or place this node "
            "after audio-analysis-submit and wait-for-async-job."
        )

    # Resolved before any read: a bad threshold is an authoring error.
    min_confidence = resolve_min_confidence(config.get("minConfidence"))
    min_identification_confidence = resolve_min_confidence(
        config.get("minIdentificationConfidence"), name="minIdentificationConfidence"
    )

    job_id = resolve_job_id(data)
    if job_id is None:
        raise ValueError(
            "No job to collect: the input carries no job_handle.job_id. Place this node "
            "after a Wait For Async Job step that waits on an audio-analysis-submit job."
        )

    job = ctx.models.get_job(job_id)
    status = job.get("status")
    if status != "succeeded":
        # The router resumes only on a terminal event, so anything but success is a
        # failed job. Raised rather than written as an empty lane, which would read as
        # "no speakers" or "no music" for an asset nobody analysed.
        raise RuntimeError(
            f"Audio analysis job {job_id} is '{status}', not 'succeeded': "
            f"{job.get('error') or job.get('result')}"
        )
    result = _as_record(job.get("result"))
    result_uri = result.get("resultUri")
    if not isinstance(result_uri, str) or not result_uri.startswith("s3://"):
        raise RuntimeError(
            f"Audio analysis job {job_id} succeeded without an S3 resultUri "
            f"(result keys: {sorted(result)})."
        )

    document = ctx.s3.get_json(result_uri)
    analysis, block = read_result(document)
    expected = handle_meta.get("analysis")
    if isinstance(expected, str) and expected and expected != analysis:
        raise ValueError(
            f"Job {job_id} was submitted as {expected!r} but its result is a {analysis!r} "
            "result; the collect step is waiting on the wrong job."
        )

    record = _as_record(document)
    model = record.get("model") if isinstance(record.get("model"), str) else None
    duration = _number(record.get("durationSeconds"))
    limit = duration if duration is not None and duration > 0 else None

    num_speakers: int | None = None
    has_music: bool | None = None
    identified_count: int | None = None
    dropped_match_count: int | None = None
    lyrics_text: str | None = None
    language: str | None = None
    line_count: int | None = None
    word_count: int | None = None
    spans: list[tuple[float, float]] = []
    rows: list[dict[str, Any]] = []
    dropped = filtered = 0
    if analysis == "diarize":
        rows, dropped, num_speakers = speaker_turn_rows(block, limit=limit)
    elif analysis == "detect-music":
        rows, spans, dropped, filtered = music_detection_rows(
            block, min_confidence=min_confidence, limit=limit
        )
        has_music = bool(rows)
    elif analysis == "identify-music":
        rows, spans, dropped, identified_count, dropped_match_count = music_identification_rows(
            block, limit=limit, min_identification_confidence=min_identification_confidence
        )
        has_music = bool(rows)
    else:
        # The language AudioShake reported, else the one the submit step asked for (the
        # handle carries it; absent when the author left detection to AudioShake).
        language = _text(block.get("language")) or _text(handle_meta.get("language"))
        if analysis == "transcribe-lyrics":
            lyrics_text = transcription_text(block)
            line_count = sum(1 for line in lyrics_text.split("\n") if line.strip())
        else:
            rows, dropped, word_count = lyric_line_rows(block, language=language, limit=limit)
            raw_text = block.get("text")
            lyrics_text = (
                raw_text
                if isinstance(raw_text, str)
                else "\n".join(row["payload"]["label"] for row in rows)
            )
            line_count = len(rows)

    if min_confidence > 0 and analysis != "detect-music":
        log.warning(
            "AUDIO_ANALYSIS_MIN_CONFIDENCE_IGNORED",
            extra={
                "journal_event": "AUDIO_ANALYSIS_MIN_CONFIDENCE_IGNORED",
                "reason": "applies_to_music_detection_only",
                "analysis": analysis,
                "min_confidence": min_confidence,
                "asset_id": asset_id,
                "correlation_id": ctx.correlation_id,
            },
        )
    if min_identification_confidence > 0 and analysis != "identify-music":
        log.warning(
            "AUDIO_ANALYSIS_MIN_CONFIDENCE_IGNORED",
            extra={
                "journal_event": "AUDIO_ANALYSIS_MIN_CONFIDENCE_IGNORED",
                "reason": "applies_to_music_identification_only",
                "analysis": analysis,
                "min_identification_confidence": min_identification_confidence,
                "asset_id": asset_id,
                "correlation_id": ctx.correlation_id,
            },
        )

    model_version = _as_record(record.get("provenance")).get("modelVersion")
    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage=_ARTIFACT_STAGE,
        items=rows,
        producer={
            "node_id": ctx.node_id,
            "version": ctx.version,
            "asset_id": asset_id,
            "analysis": analysis,
            "namespace": LANES[analysis],
            "job_id": job_id,
            "result_uri": result_uri,
        },
        model_versions=(
            {model: model_version} if model and isinstance(model_version, str) else None
        ),
    )

    log.info(
        "AUDIO_ANALYSIS_COLLECTED",
        extra={
            "journal_event": "AUDIO_ANALYSIS_COLLECTED",
            "asset_id": asset_id,
            "analysis": analysis,
            "job_id": job_id,
            "item_count": reference.total_items,
            "dropped_count": dropped,
            "filtered_count": filtered,
            "num_speakers": num_speakers,
            "has_music": has_music,
            "identified_count": identified_count,
            "dropped_match_count": dropped_match_count,
            "min_identification_confidence": (
                min_identification_confidence if analysis == "identify-music" else None
            ),
            "line_count": line_count,
            "word_count": word_count,
            "language": language,
            "result_uri": result_uri,
            "items_uri": reference.uri,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "analysis": analysis,
            "model": model,
            "job_id": job_id,
            "result_uri": result_uri,
            # The manifest URI, the form Update Asset Metadata's itemsSourceUri reads.
            "items_uri": reference.uri,
            "item_count": reference.total_items,
            "duration_seconds": duration,
            # Every key on every analysis, null where it does not apply: a downstream
            # `{{nodes...}}` reference to a missing key resolves to the LITERAL
            # placeholder, which a consumer then reads as a value.
            "num_speakers": num_speakers,
            "has_music": has_music,
            "music_segments": merge_music_regions(spans) if spans else [],
            "identified_count": identified_count,
            "dropped_match_count": dropped_match_count,
            "lyrics_text": lyrics_text,
            "language": language,
            "line_count": line_count,
            "word_count": word_count,
        }
    )
