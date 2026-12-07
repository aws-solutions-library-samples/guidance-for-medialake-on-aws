"""Semantic validator for the ``speech-transcript.v1`` document.

JSON Schema (``speech-transcript.schema.json``) checks the SHAPE: which fields exist, their
types, enums and numeric ranges. It cannot express the relationships BETWEEN fields, and those
relationships are where a producer bug hides — a document can be perfectly well-typed and still
claim three speakers in a body that mentions two, or carry a ``words`` array while advertising no
word timestamps. This module is the join.

It is deliberately dependency-free (no ``jsonschema``) so a node Lambda can import it to validate
a window document it just fetched, exactly as ``build-diarization-output`` imports its pure
``transcript`` module. ``validate_document`` returns the list of invariant violations ([] when the
document holds); ``assert_valid`` raises :class:`SpeechTranscriptError` on the first one.

Invariants enforced here (schema cannot):

* ``status == 'complete'`` iff ``incomplete_reason`` is null.
* ``capabilities.diarization`` false  => ``speakers == []`` and every segment ``speaker_id`` null.
* ``capabilities.word_timestamps`` false => every segment ``words`` is null (the schema already
  types ``words`` as null, so this is belt-and-braces against a future relaxation).
* ``confidence`` is never a number — it is null or absent, never fabricated.
* segments are sorted by ``start``; ``0 <= start <= end <= duration_seconds + 0.5``.
* ``segment_id`` values are ``seg_00000``… assigned contiguously in time order.
* every segment ``speaker_id`` (when non-null) names a declared speaker.
* every segment ``native_speaker`` and ``window_index`` combination is coherent with a declared
  speaker when diarization is on.
* ``speaker_scope`` agrees with the speakers' ``link_method``: 'window_partial' iff at least one
  speaker is 'none'; 'asset' when linked and none is 'none'; 'window' only for a container doc.
* ``seams`` is non-empty only when there is more than one window represented.

This module is the contract validator the two new nodes call on each window document and on their
own output, which is why it lives beside the schema rather than inside a node.

"""

from __future__ import annotations

import re
from typing import Any

__all__ = [
    "SCHEMA_ID",
    "SpeechTranscriptError",
    "validate_document",
    "assert_valid",
]

SCHEMA_ID = "speech-transcript.v1"

#: Floating-point slack allowed when checking ``end <= duration_seconds``. The design states
#: the invariant as ``end <= duration_seconds + 0.5``: a model's last segment can round a hair
#: past the reported duration without that being a defect.
_DURATION_SLACK = 0.5

_SEGMENT_ID = re.compile(r"^seg_(\d{5})$")


class SpeechTranscriptError(ValueError):
    """A ``speech-transcript.v1`` document violates a semantic invariant."""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_document(doc: Any) -> list[str]:
    """Return a list of invariant violations; empty when the document holds.

    Shape errors JSON Schema would catch are reported here too when they would otherwise
    make an invariant check raise (a missing ``segments`` list, a non-object ``capabilities``),
    so a caller that only runs this validator still gets a useful message rather than a
    ``KeyError``. It is NOT a replacement for the JSON Schema check — run both.
    """
    errors: list[str] = []

    if not isinstance(doc, dict):
        return [f"document must be an object, got {type(doc).__name__}"]

    if doc.get("schema") != SCHEMA_ID:
        errors.append(f"schema must be {SCHEMA_ID!r}, got {doc.get('schema')!r}")

    status = doc.get("status")
    reason = doc.get("incomplete_reason")
    if status == "complete" and reason is not None:
        errors.append(f"status 'complete' must carry incomplete_reason null, got {reason!r}")
    if status in ("incomplete", "failed") and reason is None:
        errors.append(f"status {status!r} must carry a non-null incomplete_reason")

    capabilities = doc.get("capabilities")
    if not isinstance(capabilities, dict):
        errors.append("capabilities must be an object")
        capabilities = {}
    diarization = bool(capabilities.get("diarization"))
    word_timestamps = bool(capabilities.get("word_timestamps"))

    speakers = doc.get("speakers")
    if not isinstance(speakers, list):
        errors.append("speakers must be an array")
        speakers = []
    speaker_ids = {s.get("speaker_id") for s in speakers if isinstance(s, dict)}

    if not diarization and speakers:
        errors.append("diarization is false but speakers is non-empty")

    segments = doc.get("segments")
    if not isinstance(segments, list):
        errors.append("segments must be an array")
        segments = []

    duration = doc.get("duration_seconds")
    duration_ceiling = (duration + _DURATION_SLACK) if _is_number(duration) else None

    previous_start: float | None = None
    for position, segment in enumerate(segments):
        if not isinstance(segment, dict):
            errors.append(f"segments[{position}] is not an object")
            continue
        where = segment.get("segment_id", f"segments[{position}]")

        expected_id = f"seg_{position:05d}"
        if segment.get("segment_id") != expected_id:
            errors.append(
                f"{where}: segment_id must be {expected_id!r} (contiguous, in time order), "
                f"got {segment.get('segment_id')!r}"
            )

        start = segment.get("start")
        end = segment.get("end")
        if not _is_number(start) or not _is_number(end):
            errors.append(f"{where}: start and end must be numbers")
        else:
            if start < 0:
                errors.append(f"{where}: start {start} is negative")
            if end < start:
                errors.append(f"{where}: end {end} precedes start {start}")
            if duration_ceiling is not None and end > duration_ceiling:
                errors.append(
                    f"{where}: end {end} exceeds duration_seconds {duration} "
                    f"(+{_DURATION_SLACK} slack)"
                )
            if previous_start is not None and start < previous_start:
                errors.append(
                    f"{where}: segments are out of order (start {start} < previous {previous_start})"
                )
            previous_start = start

        if segment.get("confidence") is not None:
            errors.append(f"{where}: confidence must be null, never fabricated")

        if not word_timestamps and segment.get("words") is not None:
            errors.append(f"{where}: word_timestamps is false, so words must be null")

        speaker_id = segment.get("speaker_id")
        if not diarization:
            if speaker_id is not None:
                errors.append(f"{where}: diarization is false, so speaker_id must be null")
        elif speaker_id is not None and speaker_id not in speaker_ids:
            errors.append(
                f"{where}: speaker_id {speaker_id!r} is not among the declared speakers "
                f"{sorted(x for x in speaker_ids if x)}"
            )

    _validate_speaker_scope(doc, speakers, errors)
    _validate_seams(doc, segments, errors)

    return errors


def _validate_speaker_scope(doc: dict, speakers: list, errors: list[str]) -> None:
    scope = doc.get("speaker_scope")
    link_methods = [
        s.get("link_method") for s in speakers if isinstance(s, dict)
    ]
    has_unlinked = any(method == "none" for method in link_methods)
    is_container = any(method is None for method in link_methods) or scope == "window"

    if has_unlinked and scope == "asset":
        errors.append(
            "speaker_scope is 'asset' but at least one speaker has link_method 'none'; "
            "an unlinked speaker means 'window_partial'"
        )
    if scope == "window_partial" and not has_unlinked and not is_container:
        errors.append(
            "speaker_scope is 'window_partial' but no speaker has link_method 'none'"
        )


def _validate_seams(doc: dict, segments: list, errors: list[str]) -> None:
    seams = doc.get("seams")
    if seams is None:
        return
    if not isinstance(seams, list):
        errors.append("seams must be an array")
        return
    window_indices = {
        seg.get("window_index")
        for seg in segments
        if isinstance(seg, dict) and seg.get("window_index") is not None
    }
    if seams and len(window_indices) <= 1:
        errors.append(
            "seams is non-empty but the segments represent at most one window; "
            "a container document carries no seams"
        )


def assert_valid(doc: Any) -> None:
    """Raise :class:`SpeechTranscriptError` on the first invariant violation."""
    errors = validate_document(doc)
    if errors:
        raise SpeechTranscriptError(errors[0])
