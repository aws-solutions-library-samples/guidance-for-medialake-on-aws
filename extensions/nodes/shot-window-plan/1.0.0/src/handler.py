"""Pack a shot lane into image-bounded WINDOWS, with every frame already addressed.

A scene boundary is a comparative judgement: whether a shot opens a scene cannot be
answered from that shot alone, only against what preceded it. So shot metadata is read a
WINDOW at a time — a run of consecutive shots plus the previous window's last shot as
CONTEXT — and this node is the arithmetic half of that.

It does all the counting and all the naming; `analyze-shot-window` does only IO and the
model call. That split is deliberate: every boundary and budget rule here is a pure
function of a shot list, and is therefore testable without a model and without a deployed
environment — which is where the boundary bugs would otherwise hide.

**It reads the shot lane artifact itself**, rather than needing an adapter node in front of
it. `shot-detect` publishes the lane as an artifact reference because a thousand shots do
not fit a Step Functions payload, and the rows it holds are `payload.shotIndex` plus FRAMES
over the source rate — not the `{shot_id, start_time, end_time}` seconds this planner's
arithmetic speaks. `lane_shots` is that translation, and it lives here because this is the
only step that needs the times at all; a separate adapter would be one more place the
source rate could be restated and drift. An inline list is still accepted, which is what
keeps every rule above exercisable with no S3 in the test at all.

**Two budgets, and the tighter one wins.** A window packs until it holds `shotTarget` shots
OR `imageBudget` image blocks, whichever binds first. The shot count floats DOWNWARD from
the target when long shots stack up, never above it, because the image budget is the one
that costs money and the one the prompt cannot exceed.

**The frame tier.** A shot gets 1 frame under 4 s, 2 under 12 s, 3 at 12 s or more — a long
shot is not more important but it does contain more change, and one frame of a 60-second
shot describes a fraction of it. Ported from `shot-metadata-enrichment-on-aws`'s planner,
where the tier and the 10-shot/20-image pairing were settled against real assets.

**Frames are addressed, not listed.** `extract-frames` writes the grid as
`{prefix}/frame_{ordinal:06d}.jpg` where the ordinal is 1-based and GLOBAL across the
extraction fan-out (`-start_number` is what makes it global). Not listing is the design: a
50-minute programme at 4 fps is ~13,000 keys, and the plan must be a pure function of a shot
list so that every rule in it is testable with no S3 at all.

**The grid is uniform WITHIN an extraction window and not across them, which 1.0.0 got
wrong.** It computed `ordinal = round(t * fps) + 1`, i.e. one unbroken ruler from the top of
the programme. The real numbering is piecewise: `frame-extract-plan` gives window *k* the
block starting at `floor(k * window_seconds * fps) + k * ordinal_margin`, reserving
`ordinal_margin` spare ordinals per window so that a window emitting one frame more than
predicted — `-ss` seeks to a keyframe, so the `fps` filter can yield an extra sample at the
boundary — cannot overwrite the next window's first frame.

Those reserved ordinals are never written. Addressing with the flat ruler therefore lands
`k * ordinal_margin` short and asks for either a reserved gap (the key does not exist, the
window dies at the model) or a real frame from `k * ordinal_margin / fps` seconds earlier in
the programme. Measured on a 55-minute screener at 4 fps with 300 s windows: ten gaps of
exactly eight ordinals at every window boundary, and a run lost to
`Failed to download .../frame_007248.jpg` — 7248 being the last ordinal of the sixth gap.

So this node reconstructs the producer's own map instead of assuming a ruler, from the three
numbers `frame-extract-plan` publishes — `extracted_fps`, `window_seconds`, `ordinal_margin`.
All three are REQUIRED, none is defaulted, and an unresolved template placeholder is refused
by name: a wrong value here does not fail, it reads the wrong pictures, and a boundary judged
on the wrong evidence looks exactly like one judged on the right evidence.

**Sample times are inset from the cuts.** A frame taken exactly on a boundary can land on
the adjacent shot or mid-dissolve, which is the single sample most likely to mislead a
boundary judgement. Each shot's frames are spread across its interior.

**The transcript is sliced here too (2.1.0), for the same reason the labels are.** A window
is a span of time, and the dialogue heard over that span is evidence about whether the shot
in front of it opens a scene — a sentence that carries across a cut says the action did.
Pictures alone cannot see that: a reverse angle and a cut to a different room look equally
like a new framing. So each window carries a rendered transcript block alongside its frames,
and `shot-window-enrichment-prompt` 1.4.0 reads it as the `transcript` slot.

Three decisions in that slice, all of which are silent if got wrong:

* **A cue belongs to a window if it OVERLAPS the span, not if it is contained in it.** The
  interesting cue is precisely the one straddling a boundary — measured on a 55-minute
  screener, 23 of 82 scene boundaries have a sentence crossing them — and containment would
  drop exactly those.
* **The span includes the CONTEXT shot.** The first required shot is judged against the
  context shot, so the dialogue over the context shot is what makes "this continues the
  conversation" answerable at all. Context cues are marked as such, for the same reason the
  context shot's frames are: the model must not report a document for it.
* **It is rendered to TEXT here, not passed on as cues.** This node already owns every
  label the model reads; a second format assembled in the analyzer would be a second place
  the times could be restated and drift. It also keeps the map payload small — a rendered
  block is ~1 KB per window against ~4 KB of cue objects, and the plan is already the
  largest payload in the pipeline.

The transcript is OPTIONAL. Wire nothing and every window carries an empty block, the
prompt renders no transcript segment, and the judgement is exactly what 2.0.0 produced — so
an asset with no speech, or a deployment with no diarization lane, is not a failure.

**Out of scope in 1.0.0, deliberately.** The source planner also folds *burst runs* (six or
more consecutive sub-second shots — a jingle, a sting) down to three representative frames,
and reserves an image block for a face gallery. Neither is ported: burst runs are an
envelope `video.shots` does not carry, and Media Lake resolves identity from the
`appearances.people` lane by time overlap rather than by showing the model a gallery. Adding
either later changes the plan, not this node's contract.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sys
from typing import Any

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, cues, node_handler
    from node_middleware.artifact_io import read_artifact
except ImportError:  # pragma: no cover - only outside Lambda
    from pathlib import Path

    _LAYER = Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    if _LAYER.is_dir():
        sys.path.insert(0, str(_LAYER))
    from node_middleware import NodeContext, NodeInput, NodeOutput, cues, node_handler
    from node_middleware.artifact_io import read_artifact

sys.path.insert(0, os.path.dirname(__file__))

__all__ = [
    "handler",
    "frames_for_shot",
    "plan_windows",
    "frame_ordinal",
    "frame_key",
    "lane_shots",
    "parse_seconds",
    "transcript_cues",
    "cues_in_span",
    "render_transcript",
]

logger = logging.getLogger(__name__)

#: Journal event name.
JOURNAL_WINDOWS_PLANNED = "SHOT_WINDOWS_PLANNED"

#: Digits in the frame ordinal. Must match ``extract-frames._ORDINAL_DIGITS`` — the two
#: halves of one naming contract, and a mismatch addresses a key that does not exist.
_ORDINAL_DIGITS = 6

#: Frame count by shot duration: 1 under 4 s, 2 under 12 s, 3 at or above.
FRAME_TIER: tuple[tuple[float, int], ...] = ((4.0, 1), (12.0, 2), (math.inf, 3))

#: Defaults. The image budget is capped at what `shot-window-enrichment-prompt` declares
#: (40 frames = 80 of its 100 segments); a planner that exceeded it would hand the analyzer
#: frames the prompt has nowhere to put, and dropping the tail silently is the one outcome
#: that produces a wrong answer nobody can see.
DEFAULT_SHOT_TARGET = 16
DEFAULT_IMAGE_BUDGET = 36
PROMPT_FRAME_CEILING = 40

#: Guard: a lane this long is a misconfigured source, not a programme.
MAX_SHOTS = 20_000

#: Guard: a transcript this long is a misconfigured source, not a programme. A diarized
#: 55-minute screener is ~1,000 sentences; 100,000 is word-level output being read as
#: sentences, which would not error on its own — it would just render an unusable block.
MAX_TRANSCRIPT_CUES = 100_000

#: Per-window ceiling on the RENDERED transcript, in bytes.
#:
#: Byte-denominated rather than cue-counted because the thing that actually breaks is the
#: Step Functions payload: the plan carries every window, so a per-window block multiplies
#: by `window_count`. Measured on the 55-minute screener's real transcript — 1,029
#: sentences over 35 windows — the median window renders 183 words into roughly 1.1 KB and
#: the longest holds 58 cues, so 24 KB is more than an order of magnitude of headroom.
#:
#: REFUSED rather than truncated, consistent with the image budget: a dropped cue is a
#: boundary judged on evidence nobody knows is missing, and the error names the likely
#: cause instead of leaving a reader to guess at a size.
MAX_WINDOW_TRANSCRIPT_BYTES = 24_000

#: Seconds trimmed off each end of a shot before sampling, and the fraction used when the
#: shot is too short for the absolute inset.
_INSET_SECONDS = 0.12
_INSET_FRACTION = 0.15


class ShotWindowPlanError(ValueError):
    """The shot lane or the budget cannot produce a plan."""


def frames_for_shot(shot: dict[str, Any], tier=FRAME_TIER) -> int:
    """Planned frame count for one shot, from its duration."""
    duration = float(shot.get("end_time", 0.0)) - float(shot.get("start_time", 0.0))
    want = next(count for bound, count in tier if duration < bound)
    return max(1, want)


def frame_ordinal(
    seconds: float,
    fps: float,
    *,
    window_seconds: float,
    ordinal_margin: int,
) -> int:
    """The 1-based global ordinal of the extracted frame nearest ``seconds``.

    `frame-extract-plan.build_windows` read backwards. The grid is piecewise, one block per
    extraction window, because each block is padded by ``ordinal_margin`` spare ordinals that
    are reserved and never written::

        k       = floor(t / window_seconds)                       # which window owns t
        first   = floor(k * window_seconds * fps) + k * margin    # that window's block
        ordinal = first + 1 + floor((t - k * window_seconds) * fps)

    The ``+ 1`` is ffmpeg's ``-start_number``: `extract-frames` is invoked with
    ``first_frame_index + 1``, so a window's first picture is the ordinal AFTER its block
    index. ``floor`` throughout rather than ``round`` — the producer floors, and a consumer
    that rounds disagrees with it for half of every frame interval.

    Flooring the in-window offset is also what keeps the LAST frame of a window addressable
    and the one after it unaskable. A window of ``d`` seconds holds offsets ``0 .. d*fps - 1``;
    for any ``t`` inside it ``floor((t - start) * fps)`` cannot reach ``d * fps``, while
    rounding can — at 4 fps and a 300 s window, ``t = 299.99`` rounds to offset 1200 and asks
    for a 1,201st picture that was never written. The frame flooring selects is the one whose
    own timestamp is at or before ``t``, which is the frame that was actually showing.

    ``round(..., 3)`` on the window start mirrors the producer, which rounds each window's
    ``start_seconds`` to milliseconds before taking the floor. Without it a pitch that is not
    binary-exact would put the two sides a frame apart at some boundary.

    Raises:
        ShotWindowPlanError: On a non-positive rate or pitch, or a negative margin. None of
            these can be defaulted: the ordinal they produce is wrong rather than absent.
    """
    fps = float(fps)
    window_seconds = float(window_seconds)
    ordinal_margin = int(ordinal_margin)
    if fps <= 0:
        raise ShotWindowPlanError(f"extractedFps must be positive, got {fps!r}")
    if window_seconds <= 0:
        raise ShotWindowPlanError(f"extractWindowSeconds must be positive, got {window_seconds!r}")
    if ordinal_margin < 0:
        raise ShotWindowPlanError(f"ordinalMargin must be >= 0, got {ordinal_margin!r}")

    at = max(0.0, float(seconds))
    window_index = int(math.floor(at / window_seconds))
    window_start = round(window_index * window_seconds, 3)
    block = int(math.floor(window_start * fps)) + window_index * ordinal_margin
    offset = int(math.floor((at - window_start) * fps))
    return max(1, block + 1 + offset)


def frame_key(prefix: str, ordinal: int) -> str:
    """The S3 key for one frame — the other half of ``extract-frames``'s contract."""
    if ordinal < 1:
        raise ShotWindowPlanError(f"frame ordinal must be >= 1, got {ordinal}")
    return f"{prefix.rstrip('/')}/frame_{ordinal:0{_ORDINAL_DIGITS}d}.jpg"


def sample_times(shot: dict[str, Any], count: int) -> list[float]:
    """``count`` sample times inside the shot, inset from both cuts."""
    start = float(shot.get("start_time", 0.0))
    end = float(shot.get("end_time", start))
    span = max(0.0, end - start)
    if span < 0.08 or count <= 1:
        return [start + span / 2.0]
    inset = min(_INSET_SECONDS, span * _INSET_FRACTION)
    first, last = start + inset, end - inset
    step = (last - first) / (count - 1)
    return [first + step * index for index in range(count)]


def parse_seconds(value: Any) -> float | None:
    """Seconds from either of the two time spellings `load-output` emits, or ``None``.

    `load-output`'s ``timeFormat`` decides which arrives: ``hms`` (the DEFAULT) renders
    ``"00:12:34.500"`` and ``seconds`` renders ``"754.500"``. Both are accepted on purpose.

    The alternative — accepting only decimal seconds — makes the pipeline's `timeFormat`
    load-bearing in a way nothing states, and the two failure modes are not symmetric. An
    hms string read as a float raises, which is loud; but ``"00:12:34.500"`` is also
    exactly the shape a careless split-on-colon would reduce to ``0``, placing a cue at the
    top of the programme. Parsing both removes the question rather than documenting it.

    A bare number is taken as seconds, which is what a hand-built cue list or an upstream
    other than `load-output` supplies.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if ":" in text:
        parts = text.split(":")
        if len(parts) > 3:
            return None
        try:
            scaled = [float(part) for part in parts]
        except ValueError:
            return None
        total = 0.0
        for part in scaled:
            total = total * 60.0 + part
        return total
    try:
        return float(text)
    except ValueError:
        return None


def transcript_cues(value: Any) -> list[dict[str, Any]]:
    """Normalize `load-output`'s transcript into ``{start, end, speaker, text}`` rows.

    ``output.transcript`` is a JSON STRING and not an array — deliberately, so it stays
    valid JSON inside a compiled prompt — so the string case is the normal one and a
    pre-parsed list is the test case. ``"[]"`` is what a skipped run emits and is not an
    error.

    Rows with no usable start, or with no text, are dropped: a cue with no time cannot be
    placed in a window, and a cue with no words adds nothing to the judgement. An absent
    ``end`` falls back to the start, which makes a point-in-time cue a zero-length one
    rather than discarding it.

    Raises:
        ShotWindowPlanError: If the value is not JSON, is not an array, or holds more rows
            than :data:`MAX_TRANSCRIPT_CUES`.
    """
    if value in (None, "", {}):
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("{{") and text.endswith("}}"):
            raise ShotWindowPlanError(
                f"transcript is the literal placeholder {text!r} — the expression did not "
                "resolve, so the node it names is absent from the pipeline, is spelled "
                "differently, or does not publish that output. Leave the parameter EMPTY "
                "to plan without a transcript; an unresolved reference is refused because "
                "it means a transcript was intended and silently did not arrive."
            )
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise ShotWindowPlanError(
                f"transcript is not valid JSON ({exc}). load-output emits "
                "output.transcript as a JSON string of cues."
            ) from exc
    if isinstance(value, dict):
        raise ShotWindowPlanError(
            "transcript must be an array of cues, got an object. Wire it to "
            "load-output's output.transcript, not to the whole node output."
        )
    if not isinstance(value, list):
        raise ShotWindowPlanError(
            f"transcript must be an array of cues, got {type(value).__name__}"
        )
    if len(value) > MAX_TRANSCRIPT_CUES:
        raise ShotWindowPlanError(
            f"{len(value)} transcript cues exceeds the {MAX_TRANSCRIPT_CUES} guard — this "
            "is a word-level document being read as sentences rather than a programme. "
            "Point load-output's segmentsPath at the sentence array."
        )

    rows: list[dict[str, Any]] = []
    for cue in value:
        if not isinstance(cue, dict):
            continue
        start = parse_seconds(cue.get("start_time", cue.get("start")))
        if start is None:
            continue
        end = parse_seconds(cue.get("end_time", cue.get("end")))
        words = str(cue.get("text") or "").strip()
        if not words:
            continue
        rows.append(
            {
                "start": max(0.0, start),
                "end": max(0.0, end if end is not None else start),
                "speaker": str(cue.get("speaker_id") or cue.get("speaker") or "").strip(),
                "text": words,
            }
        )
    rows.sort(key=lambda row: (row["start"], row["end"]))
    return rows


def cues_in_span(cues_list: list[dict[str, Any]], start: float, end: float) -> list[dict[str, Any]]:
    """The cues OVERLAPPING ``[start, end]``, in time order.

    Overlap and not containment. The cue that matters most to a boundary judgement is the
    one running ACROSS a cut — on the measured screener, 23 of 82 boundaries have a
    sentence straddling them — and a containment test drops precisely those, leaving the
    model the half of the evidence that agrees with the pictures.

    The bounds are inclusive on both sides so a cue that merely touches the span is kept:
    at the window edge that cue is the one spoken over the cut.
    """
    return [cue for cue in cues_list if cue["end"] >= start and cue["start"] <= end]


def render_transcript(cues_list: list[dict[str, Any]], *, context_end: float | None = None) -> str:
    """One window's cues as the text block the prompt reads.

    Seconds with two decimals, matching :func:`_label` exactly — the model aligns a cue to
    a shot by comparing the two, so one format is not a style choice. ``[CONTEXT]`` marks a
    cue that ends at or before the context shot does, which is what lets the model use the
    dialogue over the context shot to judge the first required shot while still knowing it
    must not report a document for it.

    An absent speaker renders as ``speaker?``: diarization that failed to assign a turn is
    a fact about the transcript, and an invented label would group two voices into one.
    """
    lines: list[str] = []
    for cue in cues_list:
        role = " [CONTEXT]" if context_end is not None and cue["end"] <= context_end + 1e-9 else ""
        speaker = cue["speaker"] or "speaker?"
        lines.append(f"[{cue['start']:.2f}s -> {cue['end']:.2f}s]{role} {speaker}: {cue['text']}")
    return "\n".join(lines)


def plan_windows(
    shots: list[dict[str, Any]],
    *,
    shot_target: int,
    image_budget: int,
    tier=FRAME_TIER,
) -> list[dict[str, Any]]:
    """Pack consecutive shots into windows, each with its context shot.

    Ported from ``shot-metadata-enrichment-on-aws/lib/windowing.py``. The refusal when a
    single shot plus its context cannot fit is kept verbatim in spirit: that is a
    configuration error, and discovering it as a silently short window would mean a
    boundary judged without the evidence it needed.
    """
    windows: list[dict[str, Any]] = []
    index = 0
    while index < len(shots):
        context = shots[index - 1] if index > 0 else None
        context_frames = frames_for_shot(context, tier) if context else 0
        used = context_frames
        members: list[int] = []
        frames: dict[int, int] = {}
        if context is not None:
            frames[int(context["shot_id"])] = context_frames

        while index < len(shots) and len(members) < shot_target:
            count = frames_for_shot(shots[index], tier)
            if used + count > image_budget:
                if members:
                    break  # the budget binds first; the shot opens the next window
                raise ShotWindowPlanError(
                    f"shot {shots[index].get('shot_id')} needs {count} frames but the "
                    f"budget {image_budget} cannot fit them beside {context_frames} "
                    "context frames — raise imageBudget or widen the tier"
                )
            frames[int(shots[index]["shot_id"])] = count
            members.append(int(shots[index]["shot_id"]))
            used += count
            index += 1

        windows.append(
            {
                "index": len(windows),
                "shot_ids": members,
                "context_shot_id": int(context["shot_id"]) if context is not None else None,
                "frames": frames,
                "image_blocks": used,
            }
        )
    return windows


def _label(shot: dict[str, Any], *, role: str) -> str:
    """The text block that introduces a shot's frames.

    Carries the timecodes and the duration as well as the id: they cost almost nothing and
    they are what let a reader of the request echo check the model was shown what the plan
    says it was shown.
    """
    start = float(shot.get("start_time", 0.0))
    end = float(shot.get("end_time", start))
    return (
        f"--- shot_id {int(shot['shot_id'])} [{role}] "
        f"{shot.get('start_timecode') or f'{start:.2f}s'} -> "
        f"{shot.get('end_timecode') or f'{end:.2f}s'} "
        f"({max(0.0, end - start):.1f}s) ---"
    )


def lane_shots(rows: Any) -> list[dict[str, Any]]:
    """Convert `video.shots` lane rows into the planner's own shot shape.

    This is the adapter the pipeline would otherwise need as a separate node, and it lives
    here because this is the only step that needs the times at all.

    Two translations, both of which are silent if got wrong:

    * **The id is ``payload.shotIndex``.** `shot-detect` writes no ``shotId`` and no uuid.
      A row without it cannot be addressed by the analyzer's answer, so it is refused
      rather than renumbered — renumbering would make every document land on the wrong
      shot while looking entirely well-formed.
    * **The times are FRAMES over the source rate, not seconds.** `shot-detect` writes
      ``{"value": <source frame>, "rate": <source fps>}`` deliberately, because a seconds
      value at 30000/1001 is a repeating decimal. Reading the frame number as a second
      makes a 2-second shot look like a 60-second one, which does not error: it changes
      the frame tier, the window packing and every sample time at once.

    The rate must agree across rows. A lane with two rates was written against two
    timebases, so one set of times is wrong by that ratio and nothing downstream says so.

    Raises:
        ShotWindowPlanError: On no usable rows, a missing or non-integer shot index, a
            duplicate index, a malformed time range, or rows that disagree about the rate.
    """
    shots: dict[int, dict[str, Any]] = {}
    rates: set[float] = set()
    for position, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        payload = row.get("payload") or {}
        raw = payload.get("shotIndex")
        if raw is None:
            raise ShotWindowPlanError(
                f"shot lane row {position} carries no payload.shotIndex. That is the id "
                "the analyzer reports against, so a plan built without it would place "
                "every document on the wrong shot."
            )
        try:
            shot_id = int(raw)
        except (TypeError, ValueError) as exc:
            raise ShotWindowPlanError(
                f"shot lane row {position}: shotIndex {raw!r} is not an integer"
            ) from exc
        if shot_id in shots:
            raise ShotWindowPlanError(
                f"shot lane carries shotIndex {shot_id} twice. Two rows claim one shot, "
                "so the times its frames are sampled at are ambiguous."
            )
        bounds = cues.range_bounds(row.get("timeRange") or row.get("time_range") or {})
        if bounds is None:
            raise ShotWindowPlanError(
                f"shot lane row {position} (shotIndex {shot_id}) has no usable OTIO "
                "timeRange. Treating it as zero would sample the top of the programme "
                "for a shot somewhere in the middle."
            )
        start_s, end_s, start_rate, _ = bounds
        # `range_bounds` coerces an absent or zero rate to 1.0, which is right where it
        # came from (one transcript cue) and wrong here: a frame count read at rate 1.0
        # is that many seconds, so the tier and the packing both change.
        declared = (row.get("timeRange") or {}).get("start_time") or (
            row.get("timeRange") or {}
        ).get("startTime")
        if (
            not isinstance(declared, dict)
            or not isinstance(declared.get("rate"), (int, float))
            or declared["rate"] <= 0
        ):
            raise ShotWindowPlanError(
                f"shot lane row {position} (shotIndex {shot_id}) declares no positive "
                "rate on its timeRange. video.shots is frames over the SOURCE rate, and "
                "reading a frame number as a second changes every sample time."
            )
        rates.add(start_rate)
        shots[shot_id] = {
            "shot_id": shot_id,
            "start_time": start_s,
            "end_time": end_s,
        }
    if not shots:
        raise ShotWindowPlanError(
            "the shot lane artifact holds no rows. Planning nothing would make a "
            "programme with shots indistinguishable from one the detector never ran on."
        )
    if len(rates) > 1:
        raise ShotWindowPlanError(
            f"shot lane rows disagree about the source rate: {sorted(rates)}. One of them "
            "was written against a different timebase, so its times are wrong by that "
            "ratio."
        )
    return [shots[shot_id] for shot_id in sorted(shots)]


def _artifact_reference(value: Any) -> dict[str, Any] | None:
    """An artifact reference from ``shots``, or ``None`` when none was configured."""
    if not value:
        return None
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{{") and text.endswith("}}"):
            raise ShotWindowPlanError(
                f"shots is the literal placeholder {text!r} — the expression did not "
                "resolve, so the node it names is absent from the pipeline, is spelled "
                "differently, or does not publish that output."
            )
        if not text.startswith("{"):
            raise ShotWindowPlanError(f"shots must be an artifact reference, got {text!r}")
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise ShotWindowPlanError(f"shots is not valid JSON ({exc})") from exc
    if not isinstance(value, dict):
        raise ShotWindowPlanError(
            f"shots must be an artifact reference object, got {type(value).__name__}"
        )
    block = value.get("artifact") if "artifact" in value else value
    if not isinstance(block, dict) or not str(block.get("uri") or "").strip():
        raise ShotWindowPlanError("shots carries no 'uri'")
    return block


def _resolve_shots(
    ctx: NodeContext, config: dict[str, Any], data: dict[str, Any]
) -> list[dict[str, Any]]:
    """The shot list to plan over, from the lane ARTIFACT or from an inline list.

    The artifact is the route a real pipeline uses: `shot-detect` publishes the lane as an
    artifact reference, not as inline rows, because 1,000 shots do not fit a Step Functions
    payload. The inline path stays because an inline list is what a test, a hand-built
    run, or a non-`shot-detect` source of shots can supply — and because keeping it means
    every boundary rule is still exercised without S3.

    Exactly one of them is used, and `shots` wins when both are set: an explicit artifact
    reference is never an accident, while `shotsPath` has a default and would otherwise
    shadow it silently.
    """
    reference = _artifact_reference(config.get("shots") or data.get("shots_artifact"))
    if reference is not None:
        rows = lane_shots(read_artifact(ctx.s3.client, reference))
    else:
        path = str(config.get("shotsPath") or "shots")
        cursor: Any = data
        for part in path.split("."):
            if not isinstance(cursor, dict):
                cursor = None
                break
            cursor = cursor.get(part)
        if not isinstance(cursor, list):
            raise ShotWindowPlanError(
                f"no shot list at {path!r} on the input, and no 'shots' artifact "
                "reference. Wire 'shots' to shot-detect's lane artifact, or set "
                "shotsPath to where an inline list of shots is."
            )
        rows = [row for row in cursor if isinstance(row, dict) and "shot_id" in row]
        if not rows:
            raise ShotWindowPlanError(f"the list at {path!r} carries no rows with a shot_id")
        rows = sorted(rows, key=lambda row: int(row["shot_id"]))
    if len(rows) > MAX_SHOTS:
        raise ShotWindowPlanError(
            f"{len(rows)} shots exceeds the {MAX_SHOTS} planning guard — this is a "
            "misconfigured source rather than a programme"
        )
    return rows


def _positive_int(raw: Any, default: int) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _required_number(
    raw: Any, name: str, *, producer_field: str, allow_zero: bool = False
) -> float:
    """A number from config that has no safe default, with the placeholder case named.

    The three grid numbers (``extractedFps``, ``extractWindowSeconds``, ``ordinalMargin``)
    share one failure mode: supply the wrong one and nothing errors — the plan addresses
    pictures that are not the ones it says it is addressing. So none of them is defaulted,
    and the error has to distinguish the two ways they go missing.

    The second way is the one worth naming. These are wired from
    ``{{nodes.extract_plan.output.<field>}}``, and `frame-extract-plan` only began publishing
    ``window_seconds`` and ``ordinal_margin`` in 1.1.0. Wire this node behind 1.0.0 and the
    expression does not resolve: the template engine leaves the literal ``{{...}}`` through,
    which would otherwise fail as "not a number" and send the reader looking at the value
    instead of at the version.
    """
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("{{") and text.endswith("}}"):
            raise ShotWindowPlanError(
                f"{name} is the literal placeholder {text!r} — the expression did not "
                f"resolve. {producer_field} is published by frame-extract-plan 1.1.0 and "
                "later; a pipeline wiring this node behind 1.0.0 gets no value for it. "
                "Refused rather than defaulted because a guessed grid number addresses the "
                "wrong frames without failing."
            )
        raw = text
    if raw in (None, ""):
        raise ShotWindowPlanError(
            f"{name} is required and was not supplied. Wire it to frame-extract-plan's "
            f"{producer_field}: it is part of the ordinal's definition, and a consumer that "
            "guesses it reads a reserved gap or a frame from earlier in the programme."
        )
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ShotWindowPlanError(f"{name} is not a number: {raw!r}") from exc
    if value < 0 or (value == 0 and not allow_zero):
        raise ShotWindowPlanError(
            f"{name} must be {'>= 0' if allow_zero else 'positive'}, got {value!r}"
        )
    return value


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Plan the windows and address every frame in them.

    Raises:
        ShotWindowPlanError: If the shot lane is missing or unusable, the frames prefix is
            absent, any of the three grid numbers (``extractedFps``,
            ``extractWindowSeconds``, ``ordinalMargin``) is absent or an unresolved
            placeholder, the budget exceeds what the prompt can hold, or a single shot plus
            its context cannot fit the budget.
    """
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = inputs.data or {}

    frames_prefix = str(config.get("framesPrefix") or "").strip()
    if not frames_prefix.startswith("s3://"):
        raise ShotWindowPlanError(
            f"framesPrefix must be an s3:// URI, got {frames_prefix!r}. It is the prefix "
            "frame-extract-plan emitted for this asset's extraction."
        )
    # The three numbers that define the ordinal. One producer publishes all of them and
    # none has a default, because every one of them fails the same silent way.
    extracted_fps = _required_number(
        config.get("extractedFps"), "extractedFps", producer_field="extracted_fps"
    )
    extract_window_seconds = _required_number(
        config.get("extractWindowSeconds"),
        "extractWindowSeconds",
        producer_field="window_seconds",
    )
    ordinal_margin = int(
        _required_number(
            config.get("ordinalMargin"),
            "ordinalMargin",
            producer_field="ordinal_margin",
            # A producer that reserves nothing is legitimate — it just means the blocks are
            # exactly as wide as the frames they hold — so zero is a value, not an omission.
            allow_zero=True,
        )
    )

    shot_target = _positive_int(config.get("shotTarget"), DEFAULT_SHOT_TARGET)
    image_budget = _positive_int(config.get("imageBudget"), DEFAULT_IMAGE_BUDGET)
    if image_budget > PROMPT_FRAME_CEILING:
        raise ShotWindowPlanError(
            f"imageBudget {image_budget} exceeds the {PROMPT_FRAME_CEILING} frames the "
            "enrichment prompt declares. Refused here rather than in the analyzer: a "
            "window the prompt cannot hold would have its tail dropped, and a dropped "
            "frame is a boundary judged on evidence nobody knows is missing."
        )

    shots = _resolve_shots(ctx, config, data)
    by_id = {int(row["shot_id"]): row for row in shots}
    planned = plan_windows(shots, shot_target=shot_target, image_budget=image_budget)

    # Optional, and absent is a legitimate configuration: see the module docstring. An
    # unresolved `{{...}}` is NOT absent — `transcript_cues` refuses it by name, because it
    # means a transcript was intended and did not arrive.
    all_cues = transcript_cues(config.get("transcript") or data.get("transcript"))

    windows: list[dict[str, Any]] = []
    frame_total = 0
    transcript_cue_total = 0
    windows_with_speech = 0
    for window in planned:
        entries: list[dict[str, Any]] = []
        order = (
            [window["context_shot_id"]] if window["context_shot_id"] is not None else []
        ) + list(window["shot_ids"])
        for shot_id in order:
            shot = by_id[shot_id]
            role = "CONTEXT" if shot_id == window["context_shot_id"] else "REQUIRED"
            count = int(window["frames"].get(shot_id, 1))
            label = _label(shot, role=role)
            for seconds in sample_times(shot, count):
                ordinal = frame_ordinal(
                    seconds,
                    extracted_fps,
                    window_seconds=extract_window_seconds,
                    ordinal_margin=ordinal_margin,
                )
                entries.append(
                    {
                        # The slot key the prompt reads: f0..fN in window order. Assigned
                        # here so the analyzer never has to re-derive an ordering that the
                        # labels already depend on.
                        "slot": f"f{len(entries)}",
                        "shot_id": shot_id,
                        "role": role,
                        "label": label,
                        "at_seconds": round(seconds, 3),
                        "frame_ordinal": ordinal,
                        "s3_uri": f"{frames_prefix.rstrip('/')}/frame_{ordinal:0{_ORDINAL_DIGITS}d}.jpg",
                    }
                )
        frame_total += len(entries)

        # The window's SPAN, taken from the shots it holds rather than from the extraction
        # grid: the extraction window is a decode budget and has nothing to do with where
        # this window's shots start and end. `order` already leads with the context shot
        # when there is one, so its start is the span's start — which is what brings the
        # dialogue over the context shot into the slice.
        span_start = min(float(by_id[s]["start_time"]) for s in order)
        span_end = max(float(by_id[s]["end_time"]) for s in order)
        context_id = window["context_shot_id"]
        context_end = float(by_id[context_id]["end_time"]) if context_id is not None else None

        window_cues = cues_in_span(all_cues, span_start, span_end)
        transcript = render_transcript(window_cues, context_end=context_end)
        if len(transcript.encode("utf-8")) > MAX_WINDOW_TRANSCRIPT_BYTES:
            raise ShotWindowPlanError(
                f"window {window['index']} renders {len(transcript.encode('utf-8'))} bytes "
                f"of transcript from {len(window_cues)} cues, over the "
                f"{MAX_WINDOW_TRANSCRIPT_BYTES} byte ceiling. The plan carries every "
                "window, so this multiplies by the window count and would overflow the "
                "step payload. Refused rather than truncated, for the same reason as the "
                "image budget. Either the cues are word-level rather than sentences "
                "(check load-output's segmentsPath) or shotTarget is packing far more "
                "content per window than the budget was sized for."
            )
        transcript_cue_total += len(window_cues)
        if window_cues:
            windows_with_speech += 1

        windows.append(
            {
                "index": window["index"],
                "shot_ids": window["shot_ids"],
                "context_shot_id": window["context_shot_id"],
                "required_shot_ids": ",".join(str(s) for s in window["shot_ids"]),
                "image_blocks": len(entries),
                "frames": entries,
                # Empty string, not absent, when there is no speech over the span. The
                # prompt segment is conditional on the slot being non-empty, so an empty
                # block renders nothing and the judgement is 2.0.0's — whereas a MISSING
                # key would make `{{transcript}}` an unresolved reference.
                "transcript": transcript,
                "transcript_cue_count": len(window_cues),
                "start_time": round(span_start, 3),
                "end_time": round(span_end, 3),
            }
        )

    log.info(
        JOURNAL_WINDOWS_PLANNED,
        extra={
            "journal_event": JOURNAL_WINDOWS_PLANNED,
            "shot_count": len(shots),
            "window_count": len(windows),
            "frame_total": frame_total,
            "shot_target": shot_target,
            "image_budget": image_budget,
            # The grid addressed against, journalled because the failure it guards is
            # invisible in the plan itself: every frame entry looks well-formed whether the
            # map was right or wrong, so the numbers that produced it are the only evidence.
            "extracted_fps": extracted_fps,
            "extract_window_seconds": extract_window_seconds,
            "ordinal_margin": ordinal_margin,
            # The transcript slice, journalled for the same reason as the grid numbers:
            # a window carrying the wrong cues is as well-formed as one carrying the
            # right ones. `windows_with_speech` is the number to read first — zero of N
            # with a non-empty source transcript means the two timebases disagree.
            "transcript_cue_count": len(all_cues),
            "transcript_cues_windowed": transcript_cue_total,
            "windows_with_speech": windows_with_speech,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
        },
    )

    return NodeOutput(
        data={
            "windows": windows,
            "window_count": len(windows),
            "shot_count": len(shots),
            "frame_total": frame_total,
            "extracted_fps": extracted_fps,
            "extract_window_seconds": extract_window_seconds,
            "ordinal_margin": ordinal_margin,
            "frames_prefix": frames_prefix,
            "transcript_cue_count": len(all_cues),
            "transcript_cues_windowed": transcript_cue_total,
            "windows_with_speech": windows_with_speech,
        }
    )
