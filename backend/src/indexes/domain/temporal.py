"""Temporal normalization for embedding documents — pure Python, no AWS imports.

**Integer milliseconds are canonical.** Everything else on an embedding document
(``duration_ms``, ``start_seconds``/``end_seconds``, ``start_timecode``/
``end_timecode``) is *derived* here and never accepted from a caller.

Milliseconds rather than float seconds because a float cannot express a frame
boundary exactly. At 23.976 fps a frame is 41.708333…ms; a float-seconds round
trip drifts, and drift in a segment boundary is a clip that starts one frame
early. Integer ms is exact, sorts correctly, and ranges without an epsilon.

The three representations coexist because each answers a question the others
cannot: ms is exact and is what range filters use, seconds is what APIs and the UI
display, and SMPTE timecode is what an editor reads and cannot be derived without a
framerate that lives on the asset rather than on the embedding. Redundancy across
three encodings of one fact is a real drift risk, which is exactly why this module
is the only place allowed to compute them.

**A caller supplying two bounds that disagree is a 422, not a precedence rule.**
Picking one and ignoring the other hides a producer bug that would otherwise be
found on its first run.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "TemporalConflictError",
    "TemporalError",
    "format_timecode",
    "normalize_temporal",
    "seconds_to_ms",
    "timecode_to_ms",
]

#: Tolerance when comparing two supplied encodings of the same bound.
#:
#: One millisecond, because that is the resolution of the canonical unit: a
#: caller sending ``start_seconds=12.5124`` and ``start_ms=12512`` has supplied
#: the same instant as precisely as ms can represent, and rejecting that would
#: make the "supply either" contract unusable. Anything coarser would start
#: accepting genuinely different instants.
_AGREEMENT_TOLERANCE_MS = 1

#: Granularities that describe a bounded span of time.
_TIME_BOUNDED = frozenset({"segment", "frame"})


class TemporalError(ValueError):
    """Raised when temporal input cannot be normalized as given."""


class TemporalConflictError(TemporalError):
    """Raised when two supplied encodings of the same bound disagree.

    Surfaces as a 422. A distinct type because it is the one temporal failure that
    means "the producer has a bug", rather than "this input was incomplete".
    """


def seconds_to_ms(seconds: float) -> int:
    """Convert float seconds to canonical integer milliseconds.

    Args:
        seconds: Offset in seconds.

    Returns:
        Rounded integer milliseconds.

    Raises:
        TemporalError: The value is not a finite number.
    """
    try:
        value = float(seconds)
    except (TypeError, ValueError) as exc:
        raise TemporalError(f"seconds value {seconds!r} is not a number") from exc
    if value != value or value in (float("inf"), float("-inf")):  # NaN or ±inf
        raise TemporalError(f"seconds value {seconds!r} is not finite")
    return round(value * 1000)


def timecode_to_ms(timecode: str, frame_rate: float) -> int:
    """Convert an SMPTE ``HH:MM:SS:FF`` timecode to canonical milliseconds.

    **A non-drop-frame timecode is a FRAME COUNTER, not a clock.** Its
    ``HH:MM:SS`` fields advance at the *nominal integer* rate (24 at 23.976 fps,
    30 at 29.97), so at a fractional rate the label deliberately drifts from
    wall-clock time — ``00:00:41:16`` at 23.976 fps is frame 1000, which occurs at
    41.708 s, not 41.667 s. Reading the fields as wall-clock seconds and only the
    frame field as fractional is the classic NTSC mistake: it under-reads by
    ~0.1% and the error grows without bound (41 ms by frame 1000, ~3.6 s by the
    first hour).

    So both directions go through the frame index: this function multiplies out to
    frames at the nominal rate and then divides by the *actual* rate, and
    :func:`format_timecode` does the inverse. Any offset that lands on a frame
    boundary round-trips exactly.

    Drop-frame notation (``;``) is **rejected** rather than approximated.

    Args:
        timecode: ``HH:MM:SS:FF``.
        frame_rate: Frames per second the timecode was authored against.

    Returns:
        Integer milliseconds.

    Raises:
        TemporalError: Malformed timecode, drop-frame notation, non-positive
            framerate, or a frame number the nominal rate cannot contain.
    """
    text = str(timecode or "").strip()
    if not text:
        raise TemporalError("timecode is empty")
    if ";" in text:
        raise TemporalError(
            f"timecode {text!r} uses drop-frame notation, which this converter does not "
            "support. Reading it as non-drop would shift the boundary by roughly 3.6 "
            "seconds per hour — supply start_ms directly instead."
        )
    if not isinstance(frame_rate, (int, float)) or frame_rate <= 0:
        raise TemporalError(
            f"timecode {text!r} cannot be converted without a positive frame_rate "
            f"(got {frame_rate!r}); guessing 25 or 30 would fabricate the offset"
        )

    parts = text.split(":")
    if len(parts) != 4:
        raise TemporalError(f"timecode {text!r} is not in HH:MM:SS:FF form")
    try:
        hours, minutes, seconds, frames = (int(part) for part in parts)
    except ValueError as exc:
        raise TemporalError(f"timecode {text!r} has a non-integer component") from exc

    if min(hours, minutes, seconds, frames) < 0:
        raise TemporalError(f"timecode {text!r} has a negative component")
    if minutes > 59 or seconds > 59:
        raise TemporalError(f"timecode {text!r} has an out-of-range minute or second")

    nominal = _nominal_rate(frame_rate)
    if frames >= nominal:
        raise TemporalError(
            f"timecode {text!r} names frame {frames}, but {frame_rate} fps labels frames "
            f"0-{nominal - 1}"
        )

    total_frames = ((hours * 60 + minutes) * 60 + seconds) * nominal + frames
    return round(total_frames / frame_rate * 1000)


def format_timecode(total_ms: int, frame_rate: float) -> str:
    """Render canonical milliseconds as an SMPTE ``HH:MM:SS:FF`` timecode.

    Non-drop-frame, and the exact inverse of :func:`timecode_to_ms` — see that
    function for why both directions route through the frame index rather than
    treating ``HH:MM:SS`` as wall-clock seconds.

    A timecode cannot express sub-frame precision, so an offset that falls between
    two frame boundaries is quantized to the nearest frame. That is a property of
    the format, not a defect: it is why ``start_ms`` remains canonical and the
    timecode is a derived display field.

    Args:
        total_ms: Offset in integer milliseconds.
        frame_rate: Frames per second.

    Returns:
        ``HH:MM:SS:FF``.

    Raises:
        TemporalError: Negative offset or non-positive framerate.
    """
    if total_ms < 0:
        raise TemporalError(f"cannot format a negative offset ({total_ms} ms) as a timecode")
    if not isinstance(frame_rate, (int, float)) or frame_rate <= 0:
        raise TemporalError(f"frame_rate must be positive to format a timecode, got {frame_rate!r}")

    nominal = _nominal_rate(frame_rate)
    total_frames = round(total_ms / 1000 * frame_rate)
    frames = total_frames % nominal
    whole_seconds = total_frames // nominal
    hours, remainder = divmod(whole_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}:{frames:02d}"


def _nominal_rate(frame_rate: float) -> int:
    """The integer frame count an SMPTE label counts to at ``frame_rate``.

    23.976 → 24, 29.97 → 30, 25 → 25. This is the number the ``FF`` field wraps
    at, and it is deliberately NOT the actual rate: that difference is the whole
    reason non-drop-frame timecode drifts from wall-clock.
    """
    return max(1, round(frame_rate))


def _resolve_bound(
    label: str,
    *,
    ms: int | None,
    seconds: float | None,
    timecode: str | None,
    frame_rate: float | None,
) -> int | None:
    """Resolve one bound from whichever encoding(s) the caller supplied.

    Args:
        label: ``"start"`` or ``"end"``, for error messages.
        ms: Integer milliseconds, if supplied.
        seconds: Float seconds, if supplied.
        timecode: SMPTE timecode, if supplied.
        frame_rate: Needed only to interpret ``timecode``.

    Returns:
        Canonical milliseconds, or ``None`` when nothing was supplied.

    Raises:
        TemporalConflictError: Two supplied encodings disagree.
        TemporalError: A supplied encoding is unusable.
    """
    candidates: dict[str, int] = {}

    if ms is not None:
        if isinstance(ms, bool) or not isinstance(ms, int):
            raise TemporalError(f"{label}_ms must be an integer, got {ms!r}")
        candidates[f"{label}_ms"] = ms
    if seconds is not None:
        candidates[f"{label}_seconds"] = seconds_to_ms(seconds)
    if timecode is not None and str(timecode).strip():
        candidates[f"{label}_timecode"] = timecode_to_ms(timecode, frame_rate or 0)

    if not candidates:
        return None

    values = list(candidates.values())
    spread = max(values) - min(values)
    if spread > _AGREEMENT_TOLERANCE_MS:
        detail = ", ".join(f"{name}={value}ms" for name, value in sorted(candidates.items()))
        raise TemporalConflictError(
            f"conflicting {label} bounds: {detail}. Supply exactly one of "
            f"{label}_ms / {label}_seconds / {label}_timecode — two that disagree means "
            "the producer has a bug, and silently preferring one would hide it."
        )

    # Prefer the canonical encoding when several agree, so a caller that sends both
    # gets byte-identical output to one that sends only ms.
    return candidates.get(f"{label}_ms", values[0])


def normalize_temporal(
    *,
    granularity: str,
    start_ms: int | None = None,
    end_ms: int | None = None,
    start_seconds: float | None = None,
    end_seconds: float | None = None,
    start_timecode: str | None = None,
    end_timecode: str | None = None,
    frame_rate: float | None = None,
    frame_number: int | None = None,
    asset_duration_ms: int | None = None,
) -> dict[str, Any]:
    """Normalize any accepted temporal input to canonical ms plus derived fields.

    Rules, all of them load-bearing:

    * Accept exactly one of ``{ms, seconds, timecode}`` per bound. Several that
      agree within a millisecond are fine; two that disagree raise
      :class:`TemporalConflictError`.
    * ``duration_ms`` and ``*_seconds`` are **always computed**, never accepted.
    * ``*_timecode`` is computed only when ``frame_rate`` is known and **omitted**
      otherwise — never guessed at 25 or 30.
    * ``granularity: asset`` → ``start_ms = 0``; ``end_ms`` is
      ``asset_duration_ms`` when known and **omitted** otherwise. Omitted, not
      ``None``: a null in a range filter is a footgun, whereas a missing field
      simply does not match, which is the correct semantics.
    * ``granularity: segment`` requires **both** bounds. Half a range cannot be a
      searchable timecode, and inventing the missing bound would fabricate data.
    * ``granularity: frame`` requires ``end_ms == start_ms``; ``duration_ms`` is 0.

    Args:
        granularity: Canonical granularity value (``asset``, ``segment``,
            ``frame``, ``region``).
        start_ms: Start in integer milliseconds.
        end_ms: End in integer milliseconds.
        start_seconds: Start in float seconds.
        end_seconds: End in float seconds.
        start_timecode: Start as SMPTE ``HH:MM:SS:FF``.
        end_timecode: End as SMPTE ``HH:MM:SS:FF``.
        frame_rate: Frames per second; required to read or emit a timecode.
        frame_number: Absolute frame index, for ``frame`` granularity.
        asset_duration_ms: The asset's duration, used to close an ``asset`` range.

    Returns:
        A dict carrying only the fields that could be determined — suitable for
        merging straight into an embedding document. Keys that could not be
        determined are absent rather than ``None``.

    Raises:
        TemporalConflictError: Two encodings of one bound disagree.
        TemporalError: Required bounds are missing for the granularity, the range
            is inverted, or an encoding is unusable.
    """
    kind = str(granularity or "").strip().lower()
    if not kind:
        raise TemporalError("granularity is required to normalize temporal fields")

    resolved_start = _resolve_bound(
        "start", ms=start_ms, seconds=start_seconds, timecode=start_timecode, frame_rate=frame_rate
    )
    resolved_end = _resolve_bound(
        "end", ms=end_ms, seconds=end_seconds, timecode=end_timecode, frame_rate=frame_rate
    )

    if kind == "asset":
        # A whole-asset embedding starts at the origin by definition; anything the
        # caller supplied for the start is redundant and a non-zero value is a
        # contradiction worth surfacing.
        if resolved_start not in (None, 0):
            raise TemporalError(
                f"asset-granularity embedding cannot start at {resolved_start} ms — a "
                "whole-asset vector covers the asset from its origin"
            )
        resolved_start = 0
        if resolved_end is None:
            resolved_end = asset_duration_ms

    if kind in _TIME_BOUNDED and (resolved_start is None or resolved_end is None):
        supplied = "start" if resolved_start is not None else "end"
        raise TemporalError(
            f"{kind}-granularity embedding needs both bounds; only {supplied} was "
            "resolvable. Half a range cannot be stored as a searchable timecode, and "
            "inventing the other bound would fabricate data."
        )

    if resolved_start is not None and resolved_start < 0:
        raise TemporalError(f"start offset cannot be negative (got {resolved_start} ms)")

    if resolved_start is not None and resolved_end is not None:
        if resolved_end < resolved_start:
            raise TemporalError(
                f"time range is inverted: start={resolved_start} ms > end={resolved_end} ms"
            )
        if kind == "frame" and resolved_end != resolved_start:
            raise TemporalError(
                f"frame-granularity embedding must be an instant, but spans "
                f"{resolved_start}-{resolved_end} ms; use segment granularity for a range"
            )

    fields: dict[str, Any] = {}
    if resolved_start is not None:
        fields["start_ms"] = resolved_start
        fields["start_seconds"] = resolved_start / 1000
    if resolved_end is not None:
        fields["end_ms"] = resolved_end
        fields["end_seconds"] = resolved_end / 1000
    if resolved_start is not None and resolved_end is not None:
        fields["duration_ms"] = resolved_end - resolved_start

    if frame_rate:
        fields["frame_rate"] = float(frame_rate)
        if resolved_start is not None:
            fields["start_timecode"] = format_timecode(resolved_start, frame_rate)
        if resolved_end is not None:
            fields["end_timecode"] = format_timecode(resolved_end, frame_rate)

    if frame_number is not None:
        fields["frame_number"] = int(frame_number)

    return fields
