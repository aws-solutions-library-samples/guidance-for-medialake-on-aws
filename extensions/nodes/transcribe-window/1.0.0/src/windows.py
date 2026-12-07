"""Speech regions → decode windows. Pure arithmetic, no AWS, no middleware.

WHY THIS IS A SPEECH MODULE AND NOT A SHARED ONE

The diarization pipeline used to submit its transcription through the LYRICS nodes, and the
two callers want opposite treatment of the spans they pass:

* a MUSIC detector emits ``{startMs, endMs}`` — spans it chose deliberately, already the
  right size, and widening them would transcribe speech either side of a song;
* the SPEECH segmenter emits ``{start, end}`` in seconds — turn boundaries, which are a
  diarization answer and can be a fraction of a second long. Those are not decodable.

Serving both from one node meant inferring which caller it was from the SHAPE of the
regions at runtime, and gating the widening on that guess. It worked, and it was one silent
flip away from transcribing a song's worth of speech or handing the decoder a 0.5 s
fragment. This module exists so the speech contract can be stated instead of detected:
seconds in, decode windows out, no branch.

"""

from __future__ import annotations

import math
from typing import Any, Final

__all__ = [
    "DEFAULT_MERGE_GAP_SECONDS",
    "DEFAULT_MIN_WINDOW_SECONDS",
    "DEFAULT_PAD_SECONDS",
    "RegionError",
    "coerce_regions",
    "plan_windows",
]

#: Regions closer than this are decoded as ONE window.
#:
#: Coarser than the segmenter's own ``speech_group_max_gap_sec`` (1.0) on purpose: that
#: value decides what counts as one speaker turn, which is a diarization question. This one
#: decides what is worth a separate decoder invocation, and a decoder wants context far more
#: than it wants tight boundaries.
DEFAULT_MERGE_GAP_SECONDS: Final = 2.0

#: A decode window shorter than this is padded up to it.
#:
#: Whisper does not return nothing on a fragment — it repeats. Measured with the segmenter's
#: raw regions passed through untouched, one short region produced ninety-odd repetitions of
#: "Okay.".
#:
#: The floor is a FLOOR and not a target: padding a short region out to a long window makes
#: a window that is mostly silence, and that is the other way to make the model loop. On the
#: parity clip a 1.0 s region padded to 5 s returned 60 cues and the same region padded to
#: 15 s returned 138. The real defence against a sparse window is the ASR image's batching,
#: which concatenates spans to fill the encoder with speech; this floor only has to get a
#: fragment past the point where the decoder refuses it outright.
DEFAULT_MIN_WINDOW_SECONDS: Final = 5.0

#: Lead-in and tail added to every window, including one already past the floor.
#:
#: Tested as a suspected bug and kept. Every decode window was losing its opening seconds,
#: and a run whose first window was the raw region rather than the padded one had put its
#: first cue 3.3 s earlier, which reads as a clean cause. Making the pad conditional on a
#: shortfall was deployed and measured: the sentence count went from 21/21/17 across three
#: runs to 10/10, and the head moved 0.5 s LATER.
#:
#: The head loss had a different cause entirely — an inverted boolean in the ASR image's
#: timestamp rule, which forced an empty opening ``<|0.00|>``–``<|X|>`` pair and is fixed
#: there. This value is load-bearing and the measurements say so; do not change it, the
#: merge gap or the floor without deploying and measuring, and take repeats, because the
#: decoder is not deterministic (23, 23 and 19 cues on identical input).
DEFAULT_PAD_SECONDS: Final = 0.5


class RegionError(ValueError):
    """A region cannot be read as a span of seconds."""


def coerce_regions(raw: Any) -> list[dict[str, int]]:
    """Speech regions in SECONDS → ``{startMs, endMs}`` integer milliseconds.

    Seconds in, because that is what ``diarize-segment`` emits and what its frame
    arithmetic works in; milliseconds out, because that is the transport the Models Service
    invoke schema takes. One conversion, in one place, stated rather than inferred.

    ``end`` absent is preserved as ``endMs: 0``, the open-ended "to the end of the file"
    encoding the invoke schema already uses. It is not resolved against a duration here:
    only the runner knows the audio's real length, and putting that bound in two places is
    how a double-applied offset becomes invisible.

    Raises:
        RegionError: On a region with no readable ``start``. A region that coerced to
            ``{startMs: 0, endMs: 0}`` would not mean "unknown", it would mean THE WHOLE
            FILE — so a list in the wrong shape became a request to transcribe the entire
            asset once per region, reported as success. That happened, and it is why this
            refuses instead of defaulting.
    """
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise RegionError(f"regions must be a list, got {type(raw).__name__}")

    regions: list[dict[str, int]] = []
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise RegionError(f"regions[{index}] is not an object: {entry!r}")
        if "start" not in entry:
            raise RegionError(
                f"regions[{index}] has no 'start' in seconds (keys: {sorted(entry)}). "
                "This node takes the speech segmenter's own unit; a millisecond span "
                "belongs to the lyrics path. Defaulting a missing start to 0 would mean "
                "'the whole file', so it is refused."
            )
        try:
            # FLOOR the start and CEIL the end rather than rounding both. A region is a
            # crop, and rounding to nearest loses up to half a millisecond at each edge —
            # 13.9725 s rounds to 13972 ms and clips the end of the last word. Widening by
            # under a millisecond cannot drop speech.
            start_ms = math.floor(float(entry["start"]) * 1000.0)
            end_raw = entry.get("end")
            end_ms = math.ceil(float(end_raw) * 1000.0) if end_raw is not None else 0
        except (TypeError, ValueError) as exc:
            raise RegionError(f"regions[{index}] has a non-numeric start/end: {exc}") from exc
        if start_ms < 0:
            raise RegionError(f"regions[{index}] starts before zero: {entry!r}")
        if end_ms and end_ms <= start_ms:
            raise RegionError(f"regions[{index}] ends at or before its start: {entry!r}")
        regions.append({"startMs": start_ms, "endMs": end_ms})
    return regions


def plan_windows(
    regions: list[dict[str, int]],
    *,
    merge_gap_ms: int,
    min_window_ms: int,
    pad_ms: int,
) -> list[dict[str, int]]:
    """Widen regions into windows a decoder will actually decode.

    Two mechanisms, and they are different:

    * MERGING joins regions separated by less than ``merge_gap_ms`` into one CONTIGUOUS
      window. Contiguous matters — the window still covers the silence between them, so
      cues stay in asset time and no speech is relocated.
    * PADDING widens every window by ``pad_ms`` either side, and by more if that leaves it
      under ``min_window_ms``.

    Neither drops audio. A window is only ever the same size or larger, so no speech the
    segmenter found can be lost here, which is what makes this safe to apply
    unconditionally rather than behind a heuristic.

    Padding can leave two windows overlapping, and they are LEFT that way. The ASR crops
    per window and returns cues in asset time, so an overlap decodes a little audio twice
    rather than misplacing it; coalescing them was measured as part of a change that took
    the sentence count from 21 to 10.

    An open-ended region (``endMs == 0``) passes through untouched and stops merging: its
    length is unknown here, so it can be neither measured nor safely joined to a neighbour.
    """
    if not regions:
        return []

    ordered = sorted(regions, key=lambda r: r["startMs"])
    windows: list[dict[str, int]] = []
    for region in ordered:
        if region["endMs"] <= 0:
            windows.append(dict(region))
            continue
        if windows and windows[-1]["endMs"] > 0:
            previous = windows[-1]
            if region["startMs"] - previous["endMs"] <= merge_gap_ms:
                previous["endMs"] = max(previous["endMs"], region["endMs"])
                continue
        windows.append(dict(region))

    for window in windows:
        if window["endMs"] <= 0:
            continue
        shortfall = min_window_ms - (window["endMs"] - window["startMs"])
        grow = max(pad_ms, (shortfall + 1) // 2 if shortfall > 0 else 0)
        # Clamped at zero only. The upper bound is the runner's business: it knows the
        # file's length and already drops a span that lies past the end of the audio.
        window["startMs"] = max(0, window["startMs"] - grow)
        window["endMs"] = window["endMs"] + grow

    return windows
