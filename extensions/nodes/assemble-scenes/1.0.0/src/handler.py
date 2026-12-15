"""Fold the window fan-out into scenes, and correlate them to people by time.

This is the FOLD of the scene-extraction fan-out: `shot-window-plan` packs the shot lane
into windows, `analyze-shot-window` reads one window per Map iteration, and this node puts
the answers back together. It reads the map MANIFEST rather than the Map's output, because
`map-items` keeps per-chunk outputs out of its own output.

**Grouping starts from the model's flags.** A scene runs from one `starts_new_scene: true`
to the shot before the next one. No clustering — the judgement was already made, per shot,
by the model that could see the pictures. What this node adds are a few narrow overrides,
each switchable and each recorded per scene in `absorbed_boundaries`: a change of subject
in an unchanged place, and a place change at a window seam and a boundary
whose two sides look like one set-up in `shot-detect`'s own shot embeddings. They remove
boundaries and never add one.

**Scene attributes are aggregated IN CODE, never read off one shot.** The prompt
deliberately tells the model NOT to be consistent across windows, so the same room comes
back as `police_office` in one window and `detective_office` in the next — reproduced on
real material. Majority vote across a scene's members is the stable answer, and the
tie-break is (count desc, then value) so the same inputs produce the same scene document
byte for byte.

**A shot the model skipped breaks nothing.** It is carried as a member, listed in the
scene's `shotsGap`, and NEVER opens a scene. Letting a gap open a scene would invent a
boundary from missing evidence, which is indistinguishable in the output from a boundary
the model actually saw.

**People are joined by TIME, not by name.** The model is never asked who anyone is. Every
`appearances.people` row that overlaps the scene contributes its already-resolved
`payload.personId`. Matching on names would mint a duplicate entity for every spelling and
casing variant, and would attribute a person to a scene on the model's say-so rather than
on face recognition's.

**Both time systems are normalised to seconds before anything is compared.** `video.shots`
carries FRAMES over the source rate (exact at 30000/1001); `appearances.people` carries
SECONDS at rate 1.0. An overlap test that treated a frame number as a second would silently
place every person in the first fraction of the programme — the kind of wrong that looks
like a plausible answer. One helper reads both, and a row whose `timeRange` is not an OTIO
pair is refused rather than defaulted to zero.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sys
from collections import Counter
from typing import Any

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
    from node_middleware.artifact_io import read_artifact, write_artifact
    from node_middleware.cues import range_bounds
except ImportError:  # pragma: no cover - only outside Lambda
    from pathlib import Path

    _LAYER = Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    if _LAYER.is_dir():
        sys.path.insert(0, str(_LAYER))
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
    from node_middleware.artifact_io import read_artifact, write_artifact
    from node_middleware.cues import range_bounds

sys.path.insert(0, os.path.dirname(__file__))

__all__ = [
    "handler",
    "assemble_scenes",
    "build_scenes",
    "group_shots",
    "merge_at_window_edges",
    "merge_similar_boundaries",
    "read_centroids",
    "correlate_people",
    "lane_rows",
    "read_shot_lane",
    "otio_seconds",
]

logger = logging.getLogger(__name__)

#: Journal event name.
JOURNAL_SCENES_ASSEMBLED = "SCENES_ASSEMBLED"

#: The lane this node writes. `structure.scenes`, matching the shipped
#: `scene-segment-schema`; `structure.shots` is the finer cut this folds.
SCENES_NAMESPACE = "structure.scenes"

#: Minimum overlap, in seconds, before a person is listed on a scene. A face that appears
#: for three frames as someone walks through the back of a shot is not a participant, and
#: zero would make every scene boundary a membership change.
DEFAULT_MIN_OVERLAP_SECONDS = 0.5

#: Which bucket of `collect-entities`' lookup holds the people. It is the spec's own
#: `key`, so it is a pipeline-authoring choice rather than a platform constant — exposed
#: as `entityLookupKey` and defaulted to the obvious value.
DEFAULT_ENTITY_LOOKUP_KEY = "person"

#: How a named cluster's provider id becomes the external id `collect-entities` keyed the
#: Person on. Must match the pipeline's `externalIdTemplate` EXACTLY or every join misses;
#: both sides default to this, and the node reports `named_clusters_unresolved` so a
#: mismatch shows up as "every cluster unresolved" rather than as silently empty scenes.
#: No `{assetId}` on purpose: Rekognition's celebrity id is globally stable, so one Person
#: per public figure serves the whole library instead of one per episode.
DEFAULT_CELEBRITY_EXTERNAL_ID_TEMPLATE = "rekognition:celebrity:{celebrity_id}"

#: Optional upper bound on the inline `scene_records` list. OFF by default (0), because
#: the limit this used to cite does not apply to that list.
#:
#: WHAT THE OLD DEFAULT GOT WRONG, spelled out because the wrong model is the kind a
#: reader inherits: through 1.4.0 this defaulted to 200_000 on the stated grounds that the
#: list "has to travel on the output" and that 256 KB is "the hard state limit". The
#: second half is true of Step Functions STATE and false of this list, which never enters
#: it. The compiled Task payload carries only a `context` block
#: (`sfn_generator._build_task_payload_block`), the handler's return is reduced to
#: `{payload_uri, status}` (`_build_task_result_selector`), and a consumer reads
#: `inputs.data` out of the producer's `output.json` on S3 (the middleware's fan-in
#: phase). `map-items` then writes its chunks to S3 as well and lifts only a bare index
#: array into state.
#:
#: MEASURED, in one execution of the pipeline that owns this node: `n_face_windows`
#: resolved a 438-item list from a 2,234,512-byte `output.json` and fanned out 438 chunks,
#: and `n_batches` did the same for 274 items from 1,979,969 bytes. Both succeeded in the
#: very run where this guard then refused a 469,025-byte scene list — 4.7x SMALLER than
#: what the same mechanism had carried minutes earlier — failing a 114-scene asset the
#: pipeline was otherwise entirely correct about.
#:
#: The knob is KEPT rather than deleted, so an operator can still bound a pathological
#: producer. But a number here now has to be justified against a ceiling that exists, and
#: the ones that do are the prepare Lambda's memory and the artifact part caps, both in
#: megabytes.
DEFAULT_MAX_INLINE_BYTES = 0

#: How much of the fan-out may be missing before assembly refuses.
#:
#: 10 to match `failure_policy.tolerate_percent` in the shipped body, because the two
#: numbers describe the same decision from either end: the Map decides how many windows a
#: run may lose, and this decides how many the lane may be assembled without. Set them
#: apart deliberately or not at all — a Map that tolerates 25% feeding a node that accepts
#: 10% simply fails later, with a worse message, after paying for every window.
DEFAULT_MAX_UNREAD_WINDOW_PERCENT = 10.0

#: Attributes aggregated by majority vote. Closed-vocabulary strings from the prompt.
#:
#: They do NOT all vote the same way. ``setting`` is optional in the prompt's
#: output contract and the prompt says when to omit it, so an omission is an answer and is
#: counted as one — see :func:`_voted_setting`. ``time_of_day`` and ``sentiment`` are
#: required, so a missing one is a defect rather than a judgement.
VOTED_FIELDS = ("setting", "time_of_day", "sentiment")

#: The prompt's ``time_of_day`` vocabulary written as the lane's ``timeOfDay``.
#:
#: From `scene-segment-schema` 1.1.0 the lane DECLARES ``timeOfDay``, bound to the platform
#: catalog's closed screenplay vocabulary (``DAY``, ``NIGHT``, ``DAWN``, ``DUSK``,
#: ``MORNING``, ``EVENING``, ``CONTINUOUS``, ``LATER``), so the facet a script alignment
#: writes and the one this node writes are the same facet. The prompt answers in lower
#: case, and an enum is compared exactly: ``day`` would fail the WHOLE batch with the
#: field's name and nothing else, wherever the namespace is pinned at 1.1.0 or later.
#:
#: ``golden_hour`` and ``indeterminate`` have no equivalent and are omitted, as a vote
#: with no answer is. Golden hour is either end of the day, and choosing one would be a
#: guess. The scene RECORD keeps the model's own answer, so the entity and the scene page
#: still show it.
LANE_TIME_OF_DAY = {"day": "DAY", "night": "NIGHT", "dawn": "DAWN", "dusk": "DUSK"}

#: Guard: more scenes than this means the boundaries are noise, not structure.
MAX_SCENES = 5_000

#: Boundary reasons that describe a change of SUBJECT rather than of PLACE, and so do
#: not open a scene on their own when the place is unchanged.
#:
#: ``subject_change`` was the original member. The other reasons the prompt can
#: return are statements about the frame itself — ``location_change`` is the definition of
#: a scene boundary, and ``after_black`` is a cut the editor made — whereas "the subject
#: changed" is true of most shot changes inside any scene. Measured: on one 719 s
#: programme this is exactly the reason behind five consecutive one-shot end-card
#: "scenes", and behind no correct boundary that a place change did not also justify.
#:
#: ``intercut_return`` is deliberately NOT a member — see :data:`FALSE_SIDE_REASONS`. It
#: would be a no-op here: this merge also requires the voted ``setting`` to be unchanged
#: across the boundary, and a return by definition arrives somewhere different from the
#: group immediately before it. Verified on the shots that motivated the repair — 1371
#: votes ``house_interior_living_room`` against the preceding group's
#: ``interrogation_room`` — so adding it would have looked like a fix and changed nothing.
#: INERT under `shot-window-enrichment-prompt` 1.3.0 and later, and kept deliberately.
#: 1.3.0 removed ``subject_change`` from the enum altogether — it contradicted the prompt's
#: own rule that a change of subject is not a boundary, and its two legitimate meanings now
#: live on the FALSE side as ``reverse_angle`` and ``insert_of_same_scene``. This node still
#: reads lanes produced by 1.1.0-1.2.0, so the member stays; it simply stops matching.
WEAK_BOUNDARY_REASONS = frozenset({"subject_change"})

#: Reasons that describe a GRAPHIC rather than a place. A run of these, with no
#: setting on either side, is ONE graphics unit however many cards it contains.
#:
#: Separate from :data:`WEAK_BOUNDARY_REASONS` because the two are absorbed on opposite
#: evidence. A weak boundary needs the setting to be the SAME AND KNOWN on both sides; this
#: one needs it to be ABSENT on both. For an ordinary scene an absent setting is an absence
#: of evidence and must not merge — that is why `merge_weak_boundaries` refuses it — but two
#: consecutive shots that are both "a credit card on black" are not two unidentifiable
#: places, they are positively the same non-place.
#:
#: MEASURED on the 06:44 run, which is what distinguishes this from a guess. Seven
#: consecutive credit cards each answered `graphics_boundary` — a TRUE reason — so each
#: opened a scene: 12 tail scenes against the reference's 7. Absorbing them takes the run
#: from 86 scenes to 79 (reference 77) and boundary precision from 0.523 to 0.557.
#:
#: IT IS NOT FREE, and the first measurement said it was because the metric hid the cost.
#: At a 2 s match tolerance recall does not move; at 0.5 s it falls 0.584 -> 0.571, which
#: is exactly ONE reference boundary. The reference separates the black frame from the
#: first credit card and those are 1.6 s apart, so merging the card into the black frame
#: blurs a distinction it makes. Seven false boundaries removed against one true one
#: blurred, and F1 improves at EVERY tolerance tried (0.5, 1, 2, 4 s) — but the trade is a
#: trade, not a clean win.
PLACELESS_GRAPHIC_REASONS = frozenset({"graphics_boundary"})

#: What a placeless graphic may be absorbed INTO.
#:
#: Narrower than "any placeless predecessor", and deliberately so: a genuinely dark scene
#: is settingless because it is DARK, not because it is a graphic, and without this a credit
#: card following one would be swallowed into it. Both variants were measured and scored
#: IDENTICALLY on this material (79 scenes, F1 0.596), so the narrower one is free.
GRAPHIC_ABSORBING_REASONS = frozenset({"graphics_boundary", "after_black"})

#: Reasons that STATE a shot continues the scene before it. A ``starts_new_scene: true``
#: paired with one of these is a contradiction, and :func:`repair_pairings` resolves it in
#: favour of the reason.
#:
#: `shot-window-enrichment-prompt` 1.1.0 partitions its enum and tells the model to "pick
#: the reason first, then let it decide the flag", so the reason is the more specific
#: statement of the two. A shot that opens a scene while naming ``intercut_return`` is
#: saying "a new scene starts here because we have been here before", which cannot hold
#: both ways.
#:
#: OBSERVED, not hypothetical: on the first run of the partitioned enum the model crossed
#: the groups exactly twice in 1774 documents — shots 1371 and 1373, both
#: ``starts_new_scene: true`` with ``intercut_return``, both genuine returns (1370 cuts
#: away to ``interrogation_room``; 1371 goes back to the living room the four shots before
#: it were in). Resolving toward the reason is also what makes an interleaved block come
#: out as ONE scene rather than one per leg, which is the answer the grain is supposed to
#: produce.
#:
#: Note what this cannot do. Linear grouping has no way to say "this returns to the scene
#: two groups back", so the repaired shot joins the group immediately before it rather
#: than the one it returns to. That is less wrong than opening a scene, not right.
#: 1.3.0 ADDS the four specific continuation reasons. Before it the prompt offered one
#: generic ``continues_previous`` for every kind of continuation, which made a crossed
#: group detectable but not diagnosable: 1673 of 1918 documents said ``continues_previous``
#: and nothing recorded whether that was a reverse angle, a cutaway or an unreadable frame.
#: ``no_location_evidence`` is the one that matters most here — it is the prompt's rule 4
#: ("when you cannot tell, answer false") finally having a value to answer WITH, instead of
#: a model being forced to assert a continuity it did not observe.
#:
#: 1.4.0 ADDS ``continues_conversation``, the first reason grounded in something other than
#: the pictures: the prompt now receives the speech heard over the window, and a sentence
#: running ACROSS a cut is direct evidence the action did not stop. Measured on the
#: 55-minute screener, 23 of its 82 boundaries have a sentence straddling them.
#:
#: It has NO true-side counterpart by design, so nothing is added to the other group here.
#: A `new_conversation` was considered for 1.4.0 and rejected: a change of topic or speaker
#: is the same kind of claim as the ``subject_change`` 1.3.0 withdrew — true of most cuts
#: inside one scene — and the two readings a transcript legitimately supports on the true
#: side are already more specifically expressible as ``time_change`` and
#: ``new_line_of_action``. Speech argues against a boundary; it never argues for one.
#:
#: Membership here is not cosmetic. An omitted member does not fail: `pairing_repairs`
#: simply stops seeing the contradiction, and a ``starts_new_scene: true`` paired with a
#: reason that denies one silently opens a scene — which is the whole failure 1.6.0 exists
#: to catch. So this set has to be extended in the same change that widens the prompt's
#: enum, every time.
FALSE_SIDE_REASONS = frozenset(
    {
        "continues_previous",
        "intercut_return",
        "same_location",
        "continues_action",
        "reverse_angle",
        "insert_of_same_scene",
        "no_location_evidence",
        "continues_conversation",
    }
)

#: Reasons that CLAIM A PLACE, and so cannot be answered without naming one.
#:
#: `shot-window-enrichment-prompt` 2.0.0 closed the `setting` vocabulary to 35 terms and
#: made the field OPTIONAL, so "this frame is not a place" is finally expressible — a black
#: frame, a credit roll, a full-screen graphic. That is the right answer for those, and it
#: is why the field had to become omittable.
#:
#: It also makes a new contradiction expressible: `starts_new_scene: true` with
#: `location_change` and NO setting says "the place changed" and then declines to say what
#: it changed to. Unlike the flag/reason cross-pairing this needs no interpretation at all
#: — the reason's own meaning is a claim about a field the answer left empty.
#:
#: NARROW TO `location_change` ON PURPOSE. The other true-side reasons do not claim a
#: place, and the settingless ones among them are usually CORRECT: measured on an
#: 83-scene run, 15 scenes had no setting and 13 of them were `after_black`,
#: `graphics_boundary` or `time_change` — the opening black and a ten-scene credit roll,
#: every one a real boundary. Demoting those would merge the credits into the last scene
#: of the programme. Only 2 of the 15 were `location_change`, and both were the
#: contradiction.
PLACE_CLAIMING_REASONS = frozenset({"location_change"})

#: NOT SHIPPED, and recorded so the next reader does not re-derive it.
#:
#: A `location_change` whose `setting` equals the preceding shot's looks like the same
#: self-contradiction as a crossed flag/reason pair, and on one 83-scene programme five
#: openings did exactly that — `beach` -> `beach`, `office` -> `office` twice,
#: `street_night` -> `street_night`, `dark_room` -> `dark_room`. Repairing those was
#: implemented and then withdrawn, because the same rule fires once on the 17-scene
#: reference programme — scene 2, `city_street` -> `city_street` — and that one is the
#: case `test_a_strong_reason_is_never_absorbed_even_with_one_setting` exists to protect.
#:
#: Exact label equality cannot separate a contradiction from a genuine boundary between
#: two places that happen to share a coarse free-text label, and nothing in the document
#: can. The judgement is hidden in whether the label identifies a PLACE or a place TYPE,
#: which is a property of the vocabulary and not of this node — so the fix belongs in the
#: prompt, as a closed `setting` vocabulary at a consistent granularity.
#:
#: A 12-family vocabulary was also measured and also rejected: it took the 83-scene
#: programme to 62 against an external reference's 76, by merging `living_room` ->
#: `bedroom` and `interior_room` -> `bedroom`. A cut from one room of a house to another
#: IS a location change. The granularity has to be the place, not the kind of place.

#: Reasons the window-edge rule may override.
#:
#: The rule above was withdrawn because label equality cannot tell a contradiction from
#: two places that share a label. 1.2.0 brings back ONE narrow case of it, where something
#: other than the label explains the boundary: the opening shot is the FIRST shot a window
#: had to answer. That shot is the one the model saw with the least context — the window
#: before it ended one shot earlier, and only a single context shot crosses the seam — so
#: a `location_change` there whose own `setting` repeats the shot just before it is far
#: more often the window seam than a cut.
#:
#: MEASURED on the stored answers of four runs of the 55-minute reference drama (one with
#: 16-shot windows, three with 28). Of the cuts the reference does not make, 11 of 32 fell
#: on a window's first shot with 16-shot windows against 4-7 of 31-34 with 28-shot ones:
#: more seams, more seam cuts, which is the effect in isolation. On its own the
#: rule takes mean precision 0.553 -> 0.571 at unchanged recall 0.530, and it removed NO
#: reference boundary in any of the four runs (match tolerance 1.5 s). The case
#: `test_a_strong_reason_is_never_absorbed_even_with_one_setting` protects is still
#: protected everywhere except on that one shot per window.
WINDOW_EDGE_REASONS = frozenset({"location_change"})

#: Reasons the similarity rule never overrides.
#:
#: These are statements about the EDIT rather than about the place. A cut back to a
#: set-up seen a minute earlier can look exactly like it because the place IS the same,
#: while the black frame, the graphic or the time skip in between is what makes it a new
#: scene, and a picture comparison cannot argue against that. `location_change` and
#: `new_line_of_action` stay open: overriding them is what the measurement below scored.
#: The measured set also held `time_jump`, which no prompt version emits, so leaving it
#: out changes nothing.
SIMILARITY_PROTECTED_REASONS = frozenset({"after_black", "graphics_boundary", "time_change"})

#: Default cosine threshold for the similarity rule. 0 turns it off.
#:
#: MEASURED on the same four runs, scored against `examples/scenes.json` (77 reference
#: scenes, means over the runs, boundary match within 0.5 s; "lost" counts reference
#: cuts within 1.5 s of a removed boundary, summed over the runs):
#:
#:     rule                             P      R      F1     lost   scenes per run
#:     1.1.3 as shipped                 0.553  0.530  0.541   0     74 69 73 79
#:     window edge only                 0.571  0.530  0.549   0     71 66 71 78
#:     edge + similarity 0.65, K=4      0.677  0.500  0.575   9     54 54 57 64
#:     edge + similarity 0.70, K=4      0.661  0.503  0.571   8     55 56 59 66
#:     edge + similarity 0.75, K=4      0.649  0.503  0.566   8     57 56 61 66
#:     edge + similarity 0.80, K=4      0.611  0.516  0.560   4     62 64 65 70
#:     edge + similarity 0.70, K=8      0.655  0.490  0.560  12     54 55 58 65
#:
#: 0.70 rather than the best F1 because it loses one reference cut fewer for 0.004 of F1.
#: A merged true boundary is the costlier error for search: it hides a scene, where an
#: extra boundary only splits one. It is a parameter because it was calibrated on one
#: programme.
DEFAULT_SIMILARITY_MERGE_THRESHOLD = 0.7

#: How many shots at the END of the scene before a boundary the opener is compared to.
#: 4 beat 8 at every threshold measured: a longer look-back reaches set-ups from earlier
#: in the scene, which a genuinely new scene can also resemble.
DEFAULT_SIMILARITY_LOOKBACK_SHOTS = 4

#: How many shots at the START of the opening group are compared. Two, because the first
#: shot of a scene is often an establishing or transitional frame and the second is where
#: the set-up actually shows.
SIMILARITY_OPENER_SHOTS = 2


class AssembleScenesError(ValueError):
    """The fan-out, the shot lane or the appearances cannot produce a trustworthy lane."""


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------


def otio_seconds(time_range: Any, *, where: str) -> tuple[float, float]:
    """``(start_seconds, end_seconds)`` from an OTIO ``timeRange``.

    Both lanes this node reads are OTIO but on different timebases — `video.shots` is
    frames over the source rate, `appearances.people` is seconds over rate 1.0 — and
    ``value / rate`` is the only expression that is correct for both.

    The arithmetic is the layer's own :func:`node_middleware.cues.range_bounds` rather than
    a second parser: one shape, one reader, and it already tolerates the ``startTime``
    spelling the Models Service REST response uses where the segment plane writes
    ``start_time``.

    What is NOT delegated is the policy on a malformed range. ``range_bounds`` coerces an
    absent or zero rate to 1.0 and returns ``None`` for the rest, which is right where it
    came from — clamping one transcript cue — and wrong here. A rate silently read as 1.0
    turns a frame count into that many seconds, so a two-second shot at 29.97 becomes a
    60-second one and every scene after it moves. This refuses instead, for the same
    reason it refuses an absent range: zero overlaps the first scene, which is a wrong
    answer rather than a missing one.

    Raises:
        AssembleScenesError: If the range is absent, is not an OTIO TimeRange, or declares
            a non-positive rate.
    """
    if not isinstance(time_range, dict):
        raise AssembleScenesError(
            f"{where}: timeRange is {type(time_range).__name__}, not an OTIO TimeRange. "
            "A row with no usable time cannot be placed, and placing it at zero would "
            "silently attribute it to the first scene."
        )
    for key in ("start_time", "startTime", "duration"):
        part = time_range.get(key)
        if part is None:
            continue
        if not isinstance(part, dict):
            raise AssembleScenesError(
                f"{where}: timeRange.{key} is {type(part).__name__}, not an OTIO "
                "RationalTime — a bare number has no timebase to read it on"
            )
        if "rate" not in part or not isinstance(part["rate"], (int, float)) or part["rate"] <= 0:
            raise AssembleScenesError(
                f"{where}: timeRange.{key} declares rate {part.get('rate')!r}. A "
                "non-positive or absent rate makes the time meaningless, and reading it "
                "as 1.0 would turn a frame count into that many seconds."
            )
    bounds = range_bounds(time_range)
    if bounds is None:
        raise AssembleScenesError(
            f"{where}: timeRange is not a complete OTIO TimeRange — it needs both "
            "start_time and duration as {{value, rate}} pairs"
        )
    start, end, _, _ = bounds
    return start, max(start, end)


def _overlap(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Seconds the two half-open intervals share. Zero when they merely touch."""
    return max(0.0, min(a[1], b[1]) - max(a[0], b[0]))


# ---------------------------------------------------------------------------
# Reading the inputs
# ---------------------------------------------------------------------------


def read_shot_lane(rows: Any) -> tuple[dict[int, dict[str, Any]], list[int], float]:
    """Index `video.shots` rows by shot id, in order, with the source rate.

    The shot id is ``payload.shotIndex`` — `shot-detect` writes no ``shotId`` and no uuid.
    The source rate is read off the rows rather than taken from config so the lane stays
    self-describing: a rate passed separately is a second statement of one number, and the
    two drifting shifts every scene boundary with no error.

    Returns ``(shots_by_id, ordered_ids, source_fps)`` where each shot carries
    ``start_time``/``end_time`` in SECONDS alongside its original payload.

    Raises:
        AssembleScenesError: On no rows, a row with no shot index, a duplicate index, or
            rows that disagree about the source rate.
    """
    shots: dict[int, dict[str, Any]] = {}
    rates: set[float] = set()
    for position, row in enumerate(rows):
        if not isinstance(row, dict):
            raise AssembleScenesError(f"shot lane row {position} is not an object")
        payload = row.get("payload") or {}
        raw = payload.get("shotIndex")
        if raw is None:
            raise AssembleScenesError(
                f"shot lane row {position} carries no payload.shotIndex. That is the id "
                "every window was planned against, so without it the documents cannot be "
                "placed on the lane at all."
            )
        try:
            shot_id = int(raw)
        except (TypeError, ValueError) as exc:
            raise AssembleScenesError(
                f"shot lane row {position}: shotIndex {raw!r} is not an integer"
            ) from exc
        if shot_id in shots:
            raise AssembleScenesError(
                f"shot lane carries shotIndex {shot_id} twice. Two rows claim the same "
                "shot, so the times this scene is built on are ambiguous."
            )
        start, end = otio_seconds(row.get("timeRange"), where=f"shot lane row {position}")
        rate = float((row["timeRange"]["start_time"])["rate"])
        rates.add(rate)
        shots[shot_id] = {
            "shot_id": shot_id,
            "start_time": start,
            "end_time": end,
            "payload": payload,
        }
    if not shots:
        raise AssembleScenesError(
            "the shot lane artifact holds no rows. A scene lane built from nothing would "
            "be a single scene spanning the asset, which is indistinguishable from a "
            "programme that genuinely never cuts."
        )
    if len(rates) > 1:
        raise AssembleScenesError(
            f"shot lane rows disagree about the source rate: {sorted(rates)}. One of them "
            "was written against a different timebase and its times are wrong by that "
            "ratio."
        )
    return shots, sorted(shots), rates.pop()


def _unread_window(ctx: NodeContext, chunk: dict[str, Any]) -> dict[str, Any]:
    """Account for a chunk whose output never appeared.

    Both halves of the accounting come out of the manifest entry, which is why this can be
    precise rather than a shrug:

    * ``input_uri`` holds the chunk's own items — the window objects `shot-window-plan`
      produced — so the shots that window was RESPONSIBLE for can be named exactly instead
      of inferred from the gap either side.
    * ``failure_uri`` holds the durable ``failure.json`` the middleware wrote on the failed
      iteration, so the reason travels with the hole.

    Both reads are best-effort. A window that cannot even be identified is still recorded,
    with ``shot_ids: []`` and the reason saying so — losing the record because the
    diagnosis failed would be the silent outcome this whole version exists to remove.
    """
    index = chunk.get("index")
    shot_ids: list[int] = []
    try:
        document = ctx.s3.get_json(str(chunk.get("input_uri") or ""))
        for item in (document or {}).get("items") or []:
            if not isinstance(item, dict):
                continue
            for raw in item.get("shot_ids") or []:
                try:
                    shot_ids.append(int(raw))
                except (TypeError, ValueError):
                    continue
    except Exception as exc:  # noqa: BLE001 — diagnosis must not replace the record
        ctx.logger.warning(
            "assemble-scenes: could not recover the shot ids of unread chunk %s (%s)",
            index,
            exc,
        )

    reason = ""
    try:
        failure = ctx.s3.get_json(str(chunk.get("failure_uri") or ""))
        if isinstance(failure, dict):
            reason = str(
                failure.get("cause") or failure.get("error") or failure.get("message") or ""
            ).strip()
    except Exception:  # noqa: BLE001 — a tolerated chunk may not have written one
        reason = ""

    return {
        "index": index,
        "shot_ids": sorted(set(shot_ids)),
        "reason": (reason or "no failure document; the iteration left no output")[:300],
    }


def read_window_documents(
    ctx: NodeContext, manifest_uri: str, *, max_unread_percent: float = 10.0
) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:
    """Every shot document the fan-out produced, keyed by shot id.

    A manifest with ZERO chunks raises. An empty fan-out is a wiring fault rather than an
    asset with no shots: `shot-window-plan` refuses to emit an empty plan, so no chunks
    means the Map never ran — and publishing one scene over the whole programme for that
    would be worse than failing.

    **A chunk whose output is missing is RECORDED, not fatal.** 1.0.0 raised, and
    the reasoning was sound as far as it went: skipping a window drops a run of shots, and
    a dropped run does not leave a visible hole — the shots either side become one scene,
    so the lane looks plausible with a boundary removed. What that reasoning missed is that
    it contradicts the Map. `map-items` is configured with `failure_policy.tolerate_percent`
    and the shipped body sets it to 10, which PROMISES the run survives losing a window;
    this node then refused every run that exercised the promise. On the first complete
    run that is exactly what happened: 24 of 26 windows read, two lost to nondeterministic
    answers, the Map tolerated them at 7.7% — and assembly refused.

    So the two now agree. A lost window is folded in as an accounted hole: its shots are
    named in ``unread_shot_ids``, the reason travels in ``unread_windows``, and because
    those shots have no document they are not flagged as scene openings and surface in
    each scene's ``shots_gap`` — the mechanism that already existed for a shot the model
    declined to report. Nothing is fabricated and nothing is hidden.

    ``max_unread_percent`` keeps the loud failure where it belongs. Tolerating a window is
    not tolerating a collapsed fan-out: assembling a scene lane from a small minority of
    answered windows produces confident nonsense. Above the ceiling this raises and names
    the arithmetic.

    Returns ``(docs_by_shot_id, diagnostics)``.
    """
    manifest = ctx.s3.get_json(manifest_uri)
    chunks = manifest.get("chunks") if isinstance(manifest, dict) else None
    if not isinstance(chunks, list) or not chunks:
        raise AssembleScenesError(
            f"the map manifest at {manifest_uri} names no chunks. shot-window-plan never "
            "emits an empty plan, so the fan-out did not run — and publishing a "
            "single-scene lane for that would be worse than failing."
        )

    docs: dict[int, dict[str, Any]] = {}
    windows_read = 0
    reported_missing: list[int] = []
    unread: list[dict[str, Any]] = []
    window_starts: set[int] = set()
    # Sorted by the map's own chunk index so an error message names the right chunk. The
    # authoritative ordering of the RESULT is the shot lane, not arrival order.
    for chunk in sorted(chunks, key=lambda entry: int(entry.get("index") or 0)):
        output_uri = str(chunk.get("output_uri") or "")
        if not output_uri:
            # Still fatal: the MANIFEST is malformed, which is a different thing from an
            # iteration that ran and failed. There is nothing to account against.
            raise AssembleScenesError(
                f"map manifest {manifest_uri} chunk {chunk.get('index')} names no output "
                "document. A tolerated iteration still gets an output_uri in the "
                "manifest, so this is a malformed manifest rather than a lost window."
            )
        try:
            document = ctx.s3.get_json(output_uri)
        except Exception as exc:  # noqa: BLE001 — a tolerated iteration writes nothing
            record = _unread_window(ctx, chunk)
            ctx.logger.warning(
                "assemble-scenes: window %s was never read (%s shots): %s",
                record["index"],
                len(record["shot_ids"]),
                record["reason"] or exc,
            )
            unread.append(record)
            if record["shot_ids"]:
                window_starts.add(record["shot_ids"][0])
            continue
        payload = document.get("data") if isinstance(document, dict) else None
        if not isinstance(payload, dict):
            raise AssembleScenesError(
                f"map chunk output {output_uri} carries no 'data' envelope; a node output "
                "document is always {data, source_instance_id, ...}"
            )
        if payload.get("job_handle"):
            raise AssembleScenesError(
                f"map chunk {chunk.get('index')} output at {output_uri} carries a job "
                "handle, not documents: the analyzer ran asynchronously and the job has "
                "not been folded back. Put a wait-for-async-job inside the Map, or turn "
                "the analyzer's 'async' off."
            )
        window_docs = payload.get("shot_documents")
        if not isinstance(window_docs, list):
            raise AssembleScenesError(
                f"map chunk {chunk.get('index')} output at {output_uri} names no "
                "'shot_documents' list; analyze-shot-window always emits one"
            )
        windows_read += 1
        # Where the window began, for the window-edge rule. From the
        # analyzer's own echo of the shots it was asked to answer, not from the documents
        # it returned: a window whose first shot went unreported still began there.
        start = _first_shot_id(payload.get("required_shot_ids"))
        if start is not None:
            window_starts.add(start)
        for raw in payload.get("missing_shot_ids") or []:
            try:
                reported_missing.append(int(raw))
            except (TypeError, ValueError):
                continue
        for doc in window_docs:
            if not isinstance(doc, dict):
                continue
            try:
                shot_id = int(doc["shot_id"])
            except (KeyError, TypeError, ValueError):
                continue
            if shot_id in docs:
                raise AssembleScenesError(
                    f"shot {shot_id} was reported by two windows. Windows share only a "
                    "CONTEXT shot, which the prompt forbids reporting, so overlapping "
                    "required ranges mean the plan and the fan-out disagree — and the "
                    "second answer would silently overwrite the first."
                )
            docs[shot_id] = doc
    if not docs:
        raise AssembleScenesError(
            f"the fan-out across {windows_read} window(s) produced no shot documents at "
            "all. Every window reported nothing, which is a model or prompt failure "
            "rather than a programme with no scenes."
        )

    # The ceiling. Checked against the PLANNED chunk count, not against the windows that
    # happened to answer, because the denominator has to be what was asked for — measuring
    # losses against survivors makes the ratio improve as more windows are lost.
    planned = len(chunks)
    unread_percent = (len(unread) / planned * 100.0) if planned else 0.0
    if unread and unread_percent > max_unread_percent:
        lost_shots = sorted({shot for entry in unread for shot in entry["shot_ids"]})
        raise AssembleScenesError(
            f"{len(unread)} of {planned} windows were never read ({unread_percent:.1f}% > "
            f"the {max_unread_percent:.0f}% this node accepts), covering {len(lost_shots)} "
            "shot(s). A scene lane assembled from a minority of answered windows is "
            "confident nonsense rather than a lane with gaps. Raise "
            "maxUnreadWindowPercent only if a partial lane is genuinely what you want; "
            f"the reasons are {[entry['reason'] for entry in unread[:3]]}"
        )

    unread_shot_ids = sorted({shot for entry in unread for shot in entry["shot_ids"]})
    return docs, {
        "windows_read": windows_read,
        "windows_planned": planned,
        "documents_read": len(docs),
        "reported_missing_shot_ids": sorted(set(reported_missing)),
        "unread_window_count": len(unread),
        "unread_shot_ids": unread_shot_ids,
        # Bounded: the reasons are for a human reading the run, and an output document is
        # not a log. The counts above stay exact however many were lost.
        "unread_windows": unread[:16],
        # The first shot of every window, read or not. Empty when the
        # analyzer does not echo `required_shot_ids`, which turns the window-edge rule off
        # rather than letting it guess where the windows began.
        "window_start_shot_ids": sorted(window_starts),
    }


def _first_shot_id(raw: Any) -> int | None:
    """The lowest integer shot id in a list, or ``None`` when there is none to read."""
    if not isinstance(raw, list):
        return None
    ids: list[int] = []
    for value in raw:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    return min(ids) if ids else None


def read_appearances(rows: Any) -> tuple[list[tuple[str, list[tuple[float, float]]]], int]:
    """``(person_id, [(start_s, end_s), ...])`` per identified row, and a span-fallback count.

    Rows with no ``payload.personId`` are skipped, not an error: `face-name` writes the
    key ABSENT (never null) for a cluster nobody could name, so an unidentified face is
    the normal case rather than a defect. Skipping it means the scene lists the people who
    were actually resolved.

    ``payload.presenceIntervals`` WINS OVER ``timeRange``. `timeRange` on an
    appearance row is the cluster's BOUNDING span and always has been, and on real
    material it overstates presence badly: measured on a 719 s programme one cluster
    declared 349 s for 22 s of footage (6.3%), two others 42.8% and 21.9%. Correlating
    three named actors to ten scenes by span gave 21 scene-person links against 13 by real
    presence — 8 of 21 claimed a person was in footage they never appear in, and claimed
    it plausibly, because the span is a real number computed from real tracks. It is
    simply the wrong measurement.

    A row with no intervals falls back to its span and is COUNTED, not silently accepted:
    the count is the only way a reader can tell a lane whose presence was measured from
    one where it was inferred from the outer bound. `face-name` older than 1.2.0 omits the
    field entirely, so the fallback is the normal path for an existing lane rather than a
    defect.
    """
    out: list[tuple[str, list[tuple[float, float]]]] = []
    span_fallbacks = 0
    for position, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        payload = row.get("payload") or {}
        person_id = str(payload.get("personId") or "").strip()
        if not person_id:
            continue
        intervals = _clean_intervals(payload.get("presenceIntervals"))
        if not intervals:
            span_fallbacks += 1
            intervals = [otio_seconds(row.get("timeRange"), where=f"appearances row {position}")]
        out.append((person_id, intervals))
    return out, span_fallbacks


def _clean_intervals(raw: Any) -> list[tuple[float, float]]:
    """``[[start, end], ...]`` as sorted float pairs, dropping anything malformed.

    Tolerant because this is DATA from an upstream artifact, not a contract this node can
    enforce, and one bad pair must not cost the asset its whole correlation. A pair whose
    end does not exceed its start is dropped rather than clamped: a zero-length presence
    contributes nothing to an overlap, and clamping would invent a duration.
    """
    out: list[tuple[float, float]] = []
    if not isinstance(raw, (list, tuple)):
        return out
    for entry in raw:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            continue
        try:
            start, end = float(entry[0]), float(entry[1])
        except (TypeError, ValueError):
            continue
        if end > start:
            out.append((start, end))
    return sorted(out)


def read_named_clusters(
    named_clusters: Any,
    lookup: Any,
    *,
    lookup_key: str,
    external_id_template: str,
) -> tuple[list[tuple[str, list[tuple[float, float]]]], dict[str, int]]:
    """``(person_id, intervals)`` for each named cluster whose Person entity exists.

    The route that does not need an identity-overlay artifact. `face-name` 1.2.0 emits the
    clusters a celebrity vote decided INLINE, each with its provider id and its real
    presence intervals; `collect-entities` mints one Person per public figure and returns a
    ``lookup``. Joining the two here is what lets a recognised celebrity reach a scene
    without an overlay node, without `appearance-identify`, and without this node reading
    durable asset state.

    The join key is the RENDERED EXTERNAL ID, never the name. `collect-entities` indexes
    its lookup bucket on both (``identity = ext_value or name.casefold()``, and it also
    sets the folded name), so either would resolve — but Rekognition's celebrity id is a
    globally stable handle while a name is a display string, and two spellings of one
    actor would be two people. A cluster whose vote carried no provider id renders an
    external id with an empty substitution; it is counted as unresolved rather than
    falling back to the name, because the fallback is exactly the duplicate-minting this
    key was chosen to prevent.

    A cluster the lookup cannot answer is counted and skipped. That is a legitimate
    outcome — `collect-entities` skips a candidate it could not name, and an excluded or
    filtered one never enters the lookup — and inventing an id would write an edge to an
    entity that does not exist, which the graph projection would materialise as a
    dangling node.

    **A face on a screen is not a participant.** When the row carries
    ``intervals_excluding_screens`` (`face-name` 1.4.0), that is what is correlated: the
    cluster's presence without the tracks whose face is shown on a laptop, a television,
    a monitor or a phone. Measured on the reference drama it removes exactly two scene
    links, both wrong — a reporter seen only on a laptop and an actor seen only on a
    courtroom monitor — and no correct one. The KEY decides, not its truthiness: an
    empty list is a measurement (the person is visible only as a picture, so in no
    scene), counted as ``named_clusters_only_on_screen``; an absent key means the check
    did not run, and ``intervals`` is used exactly as before. A row from `face-name` 1.3
    never carries the key, so every pipeline still on that line is unchanged.
    """
    bucket = {}
    if isinstance(lookup, dict):
        candidate = lookup.get(lookup_key)
        if isinstance(candidate, dict):
            bucket = candidate

    out: list[tuple[str, list[tuple[float, float]]]] = []
    unresolved = 0
    without_intervals = 0
    only_on_screen = 0
    screen_excluded = 0
    if not isinstance(named_clusters, (list, tuple)):
        named_clusters = []
    for entry in named_clusters:
        if not isinstance(entry, dict):
            continue
        celebrity_id = str(entry.get("celebrity_id") or "").strip()
        if not celebrity_id:
            unresolved += 1
            continue
        external_id = external_id_template.replace("{celebrity_id}", celebrity_id)
        record = bucket.get(external_id)
        person_id = ""
        if isinstance(record, dict):
            person_id = str(record.get("entity_id") or "").strip()
        if not person_id:
            unresolved += 1
            continue
        intervals = _clean_intervals(entry.get("intervals"))
        if not intervals:
            # No span to fall back on, and that is deliberate: this route carries the
            # cluster's real presence or nothing. Attributing a person to every scene
            # because their intervals were missing is the failure the intervals exist to
            # end, and it would be invisible.
            without_intervals += 1
            continue
        if isinstance(entry.get("intervals_excluding_screens"), (list, tuple)):
            # 1.1.3. Checked AFTER `intervals`, so a row with no presence at all is still
            # counted as without intervals rather than as on-screen.
            in_room = _clean_intervals(entry["intervals_excluding_screens"])
            if not in_room:
                only_on_screen += 1
                continue
            if in_room != intervals:
                screen_excluded += 1
            intervals = in_room
        out.append((person_id, intervals))
    return out, {
        "named_clusters_unresolved": unresolved,
        "named_clusters_without_intervals": without_intervals,
        # 1.1.3, journal only (a patch adds no output field): clusters visible ONLY on a
        # screen, and clusters some of whose presence was a screen and was left out.
        "named_clusters_only_on_screen": only_on_screen,
        "named_clusters_screen_excluded": screen_excluded,
    }


def read_centroids(rows: Any) -> dict[int, list[float]]:
    """`shot-detect`'s per-shot centroids as UNIT vectors keyed by shot id.

    Each row is ``{"vector": [...], "metadata": {"shotIndex": n, ...}}``. Normalised here
    so the similarity rule is a dot product, and so a producer that stops normalising
    does not silently move every score.

    A row with no vector, no shot index or a zero vector is skipped: `shot-detect` writes
    no centroid for a shot it could not sample, and a missing centroid only means that
    shot cannot vote. Rows of DIFFERENT lengths raise, because two embedding models in one
    artifact make every comparison between them meaningless while still producing numbers.
    """
    out: dict[int, list[float]] = {}
    dimension: int | None = None
    for position, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        vector = row.get("vector")
        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        raw_id = metadata.get("shotIndex")
        if not isinstance(vector, list) or not vector or raw_id is None:
            continue
        try:
            shot_id = int(raw_id)
            values = [float(x) for x in vector]
        except (TypeError, ValueError) as exc:
            raise AssembleScenesError(
                f"centroid row {position} carries a non-numeric shotIndex or vector"
            ) from exc
        if dimension is None:
            dimension = len(values)
        elif len(values) != dimension:
            raise AssembleScenesError(
                f"centroid row {position} has {len(values)} dimensions where earlier rows "
                f"have {dimension}. The artifact mixes two embedding spaces, so a "
                "similarity between them would be a number with no meaning."
            )
        norm = math.sqrt(sum(x * x for x in values))
        if norm == 0.0:
            continue
        out[shot_id] = [x / norm for x in values]
    return out


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


def _majority(docs: list[dict[str, Any]], field: str) -> str | None:
    """The most-voted non-empty string value, or ``None``.

    Tie-break is count descending then value ascending, so the same members always produce
    the same scene document. Without it a two-two split would follow dict ordering and the
    same asset could re-enrich to a different answer.
    """
    votes = Counter(doc[field] for doc in docs if isinstance(doc.get(field), str) and doc[field])
    if not votes:
        return None
    return sorted(votes.most_common(), key=lambda kv: (-kv[1], kv[0]))[0][0]


#: The abstention ballot, kept out of the vocabulary by using a character no setting can
#: contain. Only :func:`_voted_setting` ever sees it.
_NO_PLACE = "\x00no_place"


def _voted_setting(docs: list[dict[str, Any]]) -> str | None:
    """The scene's ``setting``, counting a shot that OMITTED one as a vote for "no place".

    WHY ``setting`` AND NOT THE OTHER VOTED FIELDS. ``shot-window-enrichment-prompt``
    2.0.0 made this field optional and told the model when to leave it out — "darkness, a
    frame with no background, a full-screen graphic or a black frame" — so an omission is
    an ANSWER, and this is the only voted field where that is true. ``time_of_day`` and
    ``sentiment`` are both still required, so a missing one is a defect rather than a
    judgement and :func:`_majority` goes on ignoring it.

    WHAT WAS WRONG. :func:`_majority` counts only the shots that reported a string, so
    abstainers leave the DENOMINATOR entirely and a minority can name the scene. Measured
    on the 20:24 run: a 126-second credit roll was published ``living_room`` because 2 of
    its 8 shots were a living-room vignette and the other 6 correctly abstained. The
    reference segmentation of the same material gives that span no setting at all.

    MEASURED BEFORE IT WAS WRITTEN, because the risk ran the other way: abstention is
    common — 83 of 852 shot documents on that run — and over-counting it would erase
    settings that are real. Replaying the run's own documents through both rules, 3 of 82
    scenes change, every one of them LOSING a label and none gaining one. Against the
    reference, one becomes right where it was wrong (the credit roll) and two move from a
    wrong place to no place: ``stadium_arena`` for a gymnasium seen on a laptop, and
    ``hallway_stairs``. Nothing got worse.

    A TIE GOES TO THE PLACE, NOT TO SILENCE. Four shots naming a room and four abstaining
    is a scene with a room in it; only a PLURALITY of abstentions removes the label. That
    is what keeps this from firing on a half-dark scene, which is the case that would have
    made it a regression.

    A GAP IS NOT AN ABSTENTION. Only documents reach here, and a shot whose window was
    lost has none — it never got asked, so it has no opinion. Counting absent shots would
    let one lost window erase a setting, and a window IS lost on real runs (window 8 of 36
    on the 20:24 run, 25 shots).
    """
    votes: Counter[str] = Counter()
    for doc in docs:
        value = doc.get("setting")
        votes[value if isinstance(value, str) and value else _NO_PLACE] += 1
    if not votes:
        return None
    # Count descending, then abstention LAST on a tie, then value ascending — so the same
    # members always produce the same answer, for the reason `_majority` tie-breaks at all.
    ranked = sorted(votes.most_common(), key=lambda kv: (-kv[1], kv[0] == _NO_PLACE, kv[0]))
    winner = ranked[0][0]
    return None if winner == _NO_PLACE else winner


def _union(docs: list[dict[str, Any]], field: str) -> list[str]:
    """First-seen order, deduped. Stable, so the row is join-friendly."""
    seen: set[str] = set()
    out: list[str] = []
    for doc in docs:
        for value in doc.get(field) or []:
            if isinstance(value, str) and value and value not in seen:
                seen.add(value)
                out.append(value)
    return out


def _union_named(docs: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    """Dict-valued lists (brands, named entities) deduped on ``name``.

    The FIRST occurrence keeps its evidence fields — a later mention of the same brand
    carries no more information about it, and merging the two would have to decide which
    evidence wins.
    """
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for doc in docs:
        for value in doc.get(field) or []:
            name = value.get("name") if isinstance(value, dict) else None
            if name and name not in seen:
                seen.add(str(name))
                out.append(value)
    return out


def _summarise(docs: list[dict[str, Any]]) -> str | None:
    """The scene's shot descriptions joined into one string, or ``None``.

    The members' own sentences in order, nothing generated: the model described each
    shot, and a scene's prose is those descriptions read end to end. No second model
    call summarises the summary — that would put an unmeasured paraphrase where the
    measured answers already are, and it would cost one inference per scene.

    ``None`` rather than ``""`` when no member carried a description, so a caller can
    tell "the model described nothing here" from "it described an empty string". Every
    consumer omits the field on a falsy value, which keeps an absent description absent
    instead of making it a selectable empty facet.
    """
    joined = " ".join(
        str(doc["description"]).strip()
        for doc in docs
        if isinstance(doc.get("description"), str) and doc["description"].strip()
    ).strip()
    return joined or None


def merge_weak_boundaries(
    groups: list[list[int]], docs: dict[int, dict[str, Any]]
) -> tuple[list[list[int]], dict[int, list[int]]]:
    """Absorb boundaries the model declared where the PLACE did not change.

    Returns ``(merged_groups, absorbed)`` where ``absorbed`` maps a merged group's
    index to the shot ids whose declared boundary was overridden.

    WHY THIS EXISTS. The grouping above cuts on every ``starts_new_scene`` and never
    merges, so a boundary the model reports at SHOT level becomes a scene. Measured on
    real material: the tail of a programme produced five consecutive one-shot "scenes"
    of three seconds each — Netflix, Sony, Red, Fotokem, Dolby end cards — every one of
    them ``boundary_reason: subject_change`` with ``setting: title_card`` unchanged
    throughout. The model was not wrong that each card is a different subject; it was
    answering at the wrong grain, and a logo swap is a shot distinction.

    THE RULE IS NARROW ON PURPOSE. A boundary is absorbed only when BOTH hold:

    * its ``boundary_reason`` is in :data:`WEAK_BOUNDARY_REASONS` — currently
      ``subject_change`` alone, the one reason that describes what is ON screen rather
      than WHERE the camera is;
    * the voted ``setting`` is the same on both sides, and is actually known.

    On that same material this absorbs exactly the five tail cuts (17 scenes -> 12) and
    touches nothing else. It leaves a ``subject_change`` that DOES change place
    (``studio_dark`` -> ``dark_void``), every ``location_change``, and every
    ``after_black``. The blunter rule — merge any adjacent pair sharing a setting —
    would have gone to 10 by also swallowing a ``location_change`` pair and an
    ``after_black`` pair, which were cut for stronger reasons than the one being
    overridden.

    A ``None`` setting never merges UNDER THAT RULE. The vote returning no answer is an
    absence of evidence, and merging two ordinary groups because neither could be
    identified would be treating "we do not know" as "they are the same".

    1.1.2 ADDS A SECOND, OPPOSITE RULE FOR GRAPHICS. A boundary is also absorbed when its
    reason is in :data:`PLACELESS_GRAPHIC_REASONS`, BOTH sides vote no setting, and the
    predecessor's own reason is in :data:`GRAPHIC_ABSORBING_REASONS`. The evidence runs the
    other way round on purpose: for an ordinary scene an absent setting means the place
    could not be read, but two consecutive shots that are both "a credit card on black"
    are not two unidentifiable places — they are positively the same non-place.

    WHY IT WAS NEEDED. ``shot-window-enrichment-prompt`` 2.1.0 told the model that a title
    card, a credit card and a logo are not places, which stopped them being labelled with a
    room — and had the side effect of making the model answer ``graphics_boundary``, a TRUE
    reason, on every single card. The 06:44 run therefore produced seven consecutive
    one-shot credit scenes: 12 tail scenes against the reference's 7, and 86 scenes overall
    against 77.

    MEASURED, on that run's own documents replayed through this function. 86 scenes -> 79,
    seven boundaries removed and all seven inside the credit roll, boundary precision
    0.523 -> 0.557 against the reference.

    AND IT COSTS ONE TRUE BOUNDARY, which the first measurement missed because a 2 s match
    tolerance hid it. The reference separates the black frame (#71) from the first credit
    card (#72) and they are 1.6 s apart, so at that tolerance one of our boundaries
    matched both and dropping it looked free. At 0.5 s recall falls 0.584 -> 0.571 —
    exactly one boundary. Seven false removed against one true blurred, with F1 up at
    every tolerance tried (0.5, 1, 2, 4 s). Worth doing, and worth knowing it is a trade.

    THE PREDECESSOR CONSTRAINT IS NOT DECORATION. Without it the rule reads "absorb a
    graphic into any placeless neighbour", and a genuinely dark scene — settingless because
    it is dark, not because it is a graphic — would swallow a credit card that followed it.
    Both variants were measured and scored identically here (79 scenes, F1 0.596), so the
    narrower one costs nothing.

    1.1.1 reads that setting through :func:`_voted_setting`, so a group whose shots mostly
    abstain now votes ``None`` and stops merging where a minority label used to let it.
    That runs the same way as the rule above — a credit roll in which one shot happened to
    show a living room is not "both living_room" — and it is INERT on current material
    either way: :data:`WEAK_BOUNDARY_REASONS` holds ``subject_change`` alone, which
    ``shot-window-enrichment-prompt`` 2.0.0 removed from the reason vocabulary, and the
    20:24 run reported ``absorbed_boundary_count: 0``. Recorded because this path wakes up
    the moment a reason like it comes back.

    Compared against the PREDECESSOR GROUP's own vote rather than the running merge, so
    the decision for each boundary depends only on the two groups it separates. A chain
    still collapses transitively (the five cards all vote ``title_card``), and a run
    that drifts mid-way stops being absorbed at the shot where it drifts instead of at
    whatever the accumulated majority happened to become.
    """
    if not groups:
        return [], {}

    def setting_of(members: list[int]) -> str | None:
        return _voted_setting([docs[s] for s in members if s in docs])

    def reason_of(members: list[int]) -> Any:
        return (docs.get(members[0]) or {}).get("boundary_reason")

    merged: list[list[int]] = [list(groups[0])]
    absorbed: dict[int, list[int]] = {}
    for previous, group in zip(groups, groups[1:], strict=False):
        this_setting = setting_of(group)
        placeless_graphic = (
            reason_of(group) in PLACELESS_GRAPHIC_REASONS
            and this_setting is None
            and setting_of(previous) is None
            and reason_of(previous) in GRAPHIC_ABSORBING_REASONS
        )
        weak = placeless_graphic or (
            reason_of(group) in WEAK_BOUNDARY_REASONS
            and this_setting is not None
            and this_setting == setting_of(previous)
        )
        if weak:
            merged[-1].extend(group)
            absorbed.setdefault(len(merged) - 1, []).append(group[0])
        else:
            merged.append(list(group))
    return merged, absorbed


def merge_at_window_edges(
    groups: list[list[int]],
    docs: dict[int, dict[str, Any]],
    ordered_ids: list[int],
    window_starts: set[int],
) -> tuple[list[list[int]], list[int]]:
    """Absorb a place change that is really a window seam.

    Returns ``(merged_groups, absorbed_shot_ids)``. A boundary is absorbed only when ALL
    of these hold for its opening shot:

    * it is the first shot of a window (``window_starts``);
    * its ``boundary_reason`` is in :data:`WINDOW_EDGE_REASONS`;
    * its OWN ``setting`` is known and equals the ``setting`` of the shot just before it.

    The shot's own answer, not the scene's vote, is compared on purpose: the claim being
    tested is "this shot says the place changed and then names the place it was already
    in", which is a statement about two adjacent answers. Why the rule is confined to the
    window's first shot is recorded at :data:`WINDOW_EDGE_REASONS`.
    """
    if not groups:
        return [], []
    position = {shot_id: index for index, shot_id in enumerate(ordered_ids)}
    merged: list[list[int]] = [list(groups[0])]
    absorbed: list[int] = []
    for group in groups[1:]:
        opener_id = group[0]
        opener = docs.get(opener_id) or {}
        index = position.get(opener_id, 0)
        before = docs.get(ordered_ids[index - 1]) if index > 0 else None
        setting = _setting_text(opener.get("setting"))
        seam = (
            opener_id in window_starts
            and opener.get("boundary_reason") in WINDOW_EDGE_REASONS
            and setting is not None
            and before is not None
            and _setting_text(before.get("setting")) == setting
        )
        if seam:
            merged[-1].extend(group)
            absorbed.append(opener_id)
        else:
            merged.append(list(group))
    return merged, absorbed


def _setting_text(value: Any) -> str | None:
    """A setting label stripped, or ``None`` when the answer named no place."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def best_similarity(
    opener: list[int],
    previous: list[int],
    centroids: dict[int, list[float]],
    *,
    lookback: int = DEFAULT_SIMILARITY_LOOKBACK_SHOTS,
) -> float | None:
    """Highest cosine between the opener's first shots and the previous scene's last ones.

    ``None`` when either side has no centroid at all, so "could not compare" never reads
    as "dissimilar enough" or, worse, as similar. The BEST pair rather than the mean,
    because the case this exists for is a cut back to one set-up: one matching pair is the
    evidence, and the other shots of either side may be reverse angles that match nothing.
    """
    best: float | None = None
    for a in opener[:SIMILARITY_OPENER_SHOTS]:
        va = centroids.get(a)
        if va is None:
            continue
        for b in previous[-lookback:]:
            vb = centroids.get(b)
            if vb is None:
                continue
            score = sum(x * y for x, y in zip(va, vb, strict=True))
            if best is None or score > best:
                best = score
    return best


def merge_similar_boundaries(
    groups: list[list[int]],
    docs: dict[int, dict[str, Any]],
    centroids: dict[int, list[float]],
    *,
    threshold: float,
    lookback: int = DEFAULT_SIMILARITY_LOOKBACK_SHOTS,
) -> tuple[list[list[int]], list[int]]:
    """Absorb a boundary whose two sides LOOK like one set-up.

    Returns ``(merged_groups, absorbed_shot_ids)``. A boundary is absorbed when the best
    cosine between the first :data:`SIMILARITY_OPENER_SHOTS` shots of the opening group
    and the last ``lookback`` shots of the scene before it reaches ``threshold``, unless
    the opener's reason is in :data:`SIMILARITY_PROTECTED_REASONS`.

    WHY. The model judges a boundary from the frames of one window, and the failure seen
    on the reference drama is one stretch of action split into two to five scenes whose
    sides show the same place. `shot-detect` already computes a DINOv2 centroid per shot,
    so whether the two sides look alike is measured here rather than asked of the model
    again. The numbers are at :data:`DEFAULT_SIMILARITY_MERGE_THRESHOLD`.

    Compared against the ACCUMULATED previous scene, unlike :func:`merge_weak_boundaries`.
    That is what the measurement scored, and it is what lets a conversation split three
    ways come back as one: after the first merge, the third part is compared with the end
    of the merged scene, which is the second part.

    Things tried and rejected on the same data, so they are not re-derived: adding the
    dialogue to the comparison (no gain), refusing a cut inside a spoken line (F1 fell —
    the reference itself cuts inside a line at 15 of its 76 boundaries), a look-back of 8
    (worse at every threshold), and merging any return to a place seen within 30 s
    (F1 0.51 -> 0.42).
    """
    if not groups:
        return [], []
    merged: list[list[int]] = [list(groups[0])]
    absorbed: list[int] = []
    for group in groups[1:]:
        reason = (docs.get(group[0]) or {}).get("boundary_reason")
        similar = False
        if reason not in SIMILARITY_PROTECTED_REASONS:
            score = best_similarity(group, merged[-1], centroids, lookback=lookback)
            similar = score is not None and score >= threshold
        if similar:
            merged[-1].extend(group)
            absorbed.append(group[0])
        else:
            merged.append(list(group))
    return merged, absorbed


def pairing_repairs(docs: dict[int, dict[str, Any]]) -> list[int]:
    """Shot ids whose ``starts_new_scene`` contradicts their own ``boundary_reason``.

    Reported rather than only acted on. The repair in :func:`assemble_scenes` is an
    override of the model's answer, and an override nobody can count is indistinguishable
    from the model having been right — which is the same argument ``absorbed_boundaries``
    and ``shots_gap`` already make for their own cases.

    A rising count is the signal that the prompt's two reason groups have stopped being
    understood, and that is worth seeing before the scene grain drifts.
    """
    return sorted(
        shot_id
        for shot_id, doc in docs.items()
        if doc.get("starts_new_scene") and _contradicts_itself(doc)
    )


def _scene_label(index: int, setting: str | None) -> str:
    """What the scene is called: ``Scene 64 - bedroom``, or ``Scene 27`` with no setting.

    WHY IT IS ON THE RECORD and not composed downstream. `materialize-entity-graph` names
    an entity from a `nameTemplate`, and a template is all-or-nothing by design — an
    unresolved placeholder empties the whole string, so a half-built external id cannot
    collide with another half-built one. Correct for an id, and for a NAME it means the
    entity falls through to `namePath` and is catalogued as whatever bare value sits there.

    MEASURED, on the run after `shot-window-enrichment-prompt` 2.0.0 made `setting`
    optional so a black frame or a credit roll can answer "no place" instead of inventing
    a label. With `nameTemplate: "Scene {scene_index} - {setting}"` and
    `namePath: scene_index`, of 83 scenes:

        68 with a setting  ->  "Scene 64 - bedroom", "Scene 72 - hallway_stairs"
        14 without         ->  "27", "28", "46", "63", "73" … "82"
         1 without, index 0 ->  dropped entirely (`0 or ""`; fixed in
                                materialize-entity-graph 1.3.1)

    Indices 73 to 82 are the programme's ten-scene credit roll and 0 is the opening black.
    Real scenes, named as if they were debris, in a list beside properly named siblings.

    The alternative was a second template in the materialiser, declared per body. Rejected:
    what a scene is CALLED is a property of the scene, so it belongs to the node that
    builds scenes — and as a node minor it would have left six unrelated news pipelines
    behind a capability they have no use for.
    """
    if isinstance(setting, str) and setting.strip():
        return f"Scene {index} - {setting.strip()}"
    return f"Scene {index}"


def _contradicts_itself(doc: dict[str, Any]) -> bool:
    """Whether a ``starts_new_scene: true`` document denies its own boundary.

    Two shapes, and neither needs interpretation:

    * the reason is on the FALSE side — "a new scene starts here because we have been
      here before" cannot hold both ways;
    * the reason CLAIMS A PLACE and no place is reported — `location_change` with no
      `setting` says the place changed and declines to say to what (1.0.1, see
      :data:`PLACE_CLAIMING_REASONS`).
    """
    reason = doc.get("boundary_reason")
    if reason in FALSE_SIDE_REASONS:
        return True
    setting = doc.get("setting")
    return reason in PLACE_CLAIMING_REASONS and not (isinstance(setting, str) and setting.strip())


#: The rules that can absorb a declared boundary, in the order they run. Keys of
#: ``absorbed_boundaries_by_rule``.
ABSORB_RULES = ("weak", "window_edge", "similarity")


def assemble_scenes(
    docs: dict[int, dict[str, Any]],
    shots_by_id: dict[int, dict[str, Any]],
    ordered_ids: list[int],
    *,
    merge_weak: bool = True,
    window_starts: set[int] | None = None,
    centroids: dict[int, list[float]] | None = None,
    similarity_threshold: float = 0.0,
    similarity_lookback: int = DEFAULT_SIMILARITY_LOOKBACK_SHOTS,
) -> list[dict[str, Any]]:
    """Group shots into scenes and aggregate each scene's attributes.

    :func:`group_shots` and :func:`build_scenes` in one call. The handler calls the two
    separately because it also reports which rule absorbed which boundary.
    """
    groups, absorbed_by_rule = group_shots(
        docs,
        ordered_ids,
        merge_weak=merge_weak,
        window_starts=window_starts,
        centroids=centroids,
        similarity_threshold=similarity_threshold,
        similarity_lookback=similarity_lookback,
    )
    absorbed = {shot for shots in absorbed_by_rule.values() for shot in shots}
    return build_scenes(groups, docs, shots_by_id, absorbed=absorbed)


def group_shots(
    docs: dict[int, dict[str, Any]],
    ordered_ids: list[int],
    *,
    merge_weak: bool = True,
    window_starts: set[int] | None = None,
    centroids: dict[int, list[float]] | None = None,
    similarity_threshold: float = 0.0,
    similarity_lookback: int = DEFAULT_SIMILARITY_LOOKBACK_SHOTS,
) -> tuple[list[list[int]], dict[str, list[int]]]:
    """Group shot ids into scenes. Returns ``(groups, absorbed_by_rule)``.

    ``docs`` is keyed by shot id with gaps ABSENT.

    A scene opens on a shot whose document says ``starts_new_scene``. A shot with no
    document never opens one: the flag is missing, not false, and treating missing as
    "starts a scene" would invent boundaries from gaps.

    Three rules may then absorb a declared boundary, in this order, each a switch because
    each is a heuristic calibrated on one programme:

    * ``merge_weak`` — a change of subject rather than of place, see
      :func:`merge_weak_boundaries`.
    * ``window_starts`` — a place change at a window seam, see
      :func:`merge_at_window_edges`. ``None`` or empty turns it off.
    * ``centroids`` with ``similarity_threshold`` above 0 — the two sides look like one
      set-up, see :func:`merge_similar_boundaries`.

    With all three off this is exactly the raw flag grouping; with only ``merge_weak`` on
    it is node 1.1.3's grouping, which is what makes a new rule comparable on new
    material without shipping a version to find out.
    """
    if not ordered_ids:
        raise AssembleScenesError("no shots to assemble")

    groups: list[list[int]] = []
    for shot_id in ordered_ids:
        doc = docs.get(shot_id)
        starts = bool(doc and doc.get("starts_new_scene"))
        # A flag that contradicts its own reason loses to the reason. Applied
        # HERE rather than by mutating `docs`, so the document a scene's attributes are
        # aggregated from stays exactly what the model returned; only the grouping
        # decision moves. See FALSE_SIDE_REASONS.
        if starts and _contradicts_itself(doc or {}):
            starts = False
        # `groups[-1]` guards against two consecutive opens producing an empty group.
        if not groups or (starts and groups[-1]):
            groups.append([])
        groups[-1].append(shot_id)

    # Checked on the RAW groups, before any merge. The ceiling is a statement about the
    # model's flags — "it answered 'new scene' every time" — and measuring it after
    # absorbing boundaries would let the merge hide exactly the degenerate answer this
    # exists to refuse.
    if len(groups) > MAX_SCENES:
        raise AssembleScenesError(
            f"the flags produced {len(groups)} scenes over {len(ordered_ids)} shots. "
            f"More than {MAX_SCENES} is boundary noise rather than structure — a scene "
            "per shot means the model answered 'new scene' every time."
        )

    absorbed_by_rule: dict[str, list[int]] = {rule: [] for rule in ABSORB_RULES}
    if merge_weak:
        groups, weak = merge_weak_boundaries(groups, docs)
        absorbed_by_rule["weak"] = sorted(shot for shots in weak.values() for shot in shots)
    if window_starts:
        groups, absorbed_by_rule["window_edge"] = merge_at_window_edges(
            groups, docs, ordered_ids, window_starts
        )
    if centroids and similarity_threshold > 0:
        groups, absorbed_by_rule["similarity"] = merge_similar_boundaries(
            groups,
            docs,
            centroids,
            threshold=similarity_threshold,
            lookback=similarity_lookback,
        )
    return groups, absorbed_by_rule


def build_scenes(
    groups: list[list[int]],
    docs: dict[int, dict[str, Any]],
    shots_by_id: dict[int, dict[str, Any]],
    *,
    absorbed: set[int] | frozenset[int] = frozenset(),
) -> list[dict[str, Any]]:
    """One scene record per group, with every attribute aggregated across its members.

    ``shots_by_id`` carries the authoritative times — the model is never asked when
    anything happened, only what it is, so every boundary time comes from the shot lane.
    ``absorbed`` is the set of shot ids whose declared boundary a rule overrode; each
    scene lists the ones it contains.
    """
    scenes: list[dict[str, Any]] = []
    for index, members in enumerate(groups):
        member_docs = [docs[s] for s in members if s in docs]
        first, last = shots_by_id[members[0]], shots_by_id[members[-1]]
        opener = docs.get(members[0]) or {}
        scenes.append(
            {
                "scene_index": index,
                # What the scene is CALLED. On the record rather than composed by
                # a consumer's template, because the only field a name wants is optional
                # and a template cannot be partly filled — see :func:`_scene_label`.
                "scene_label": _scene_label(index, _voted_setting(member_docs)),
                "start_shot_id": members[0],
                "end_shot_id": members[-1],
                "shot_ids": list(members),
                "shot_count": len(members),
                "start_time": first["start_time"],
                "end_time": last["end_time"],
                "boundary_reason": opener.get("boundary_reason"),
                # Majority vote across members, never the opener's answer.
                "setting": _voted_setting(member_docs),
                "time_of_day": _majority(member_docs, "time_of_day"),
                "sentiment": _majority(member_docs, "sentiment"),
                "notable": _union(member_docs, "notable"),
                "texts_on_screen": _union(member_docs, "texts_on_screen"),
                "brands": _union_named(member_docs, "brands"),
                "named_entities": _union_named(member_docs, "named_entities"),
                "shot_descriptions": [
                    {"shot_id": doc.get("shot_id"), "description": doc.get("description")}
                    for doc in member_docs
                    if doc.get("description")
                ],
                # The per-shot descriptions as ONE string, on the record.
                #
                # The join itself is not new — `lane_rows` has always computed it for
                # `payload.summary`. What is new is that it lives on the record, which is
                # the only shape a consumer reading `scene_records` can address: a dot-path
                # resolver walks `summary`, and `shot_descriptions` is a list of objects it
                # would hand over verbatim. `materialize-entity-graph` therefore had no
                # route to a scene's prose at all, and the episodic pipeline's attempt to
                # read `summary` off the record resolved to nothing silently — a missing
                # path and an absent value are indistinguishable there, so every scene
                # entity was published with no description and nothing said so.
                #
                # Computed ONCE and read by `lane_rows` rather than recomputed there, so
                # the lane row and the entity cannot drift into two different sentences
                # about one scene.
                "summary": _summarise(member_docs),
                # Shots inside the scene the model never reported. Recorded rather than
                # hidden: a scene assembled over a gap is still usable, but a reader
                # deciding whether to trust its attributes needs to know.
                "shots_gap": [s for s in members if s not in docs],
                # Shots where the model DID declare a scene boundary and this node
                # overrode it. Recorded for the same reason `shots_gap` is: the
                # override is a heuristic about grain, not a fact about the content, and
                # a reader comparing this lane against the model's own answer deserves
                # to see where the two differ rather than having to infer it. Node 1.2.0
                # adds the window-edge and similarity rules to the same list; which rule
                # absorbed which shot is in the output's `absorbed_boundaries_by_rule`.
                "absorbed_boundaries": [s for s in members if s in absorbed],
            }
        )
    return scenes


def correlate_people(
    scenes: list[dict[str, Any]],
    appearances: list[tuple[str, list[tuple[float, float]]]],
    *,
    min_overlap_seconds: float = DEFAULT_MIN_OVERLAP_SECONDS,
) -> dict[str, int]:
    """Attach `person_ids` to every scene by time overlap. Mutates ``scenes``.

    Identity is resolved upstream by face recognition; this only asks *when*. Each scene
    gets the resolved people whose presence overlaps it by at least
    ``min_overlap_seconds``, ordered by overlap descending then id — a stable order, so
    the lane row is byte-identical on a re-run.

    Each person now carries a LIST of intervals rather than one span, and the
    threshold is applied to the TOTAL a person accumulates in the scene rather than to
    each interval separately. That ordering is the point: real presence is fragmented —
    96 tracks merged to 69 intervals on the reference programme — so a person genuinely
    on screen for eight seconds of a scene can reach it in eleven visits of under a
    second each. Thresholding per interval would discard every one of them and report
    the scene as having nobody in it, which is precisely the answer the bounding span
    used to get right by accident and for the wrong reason.

    Returns counts for the journal.
    """
    matched = 0
    for scene in scenes:
        span = (float(scene["start_time"]), float(scene["end_time"]))
        totals: dict[str, float] = {}
        for person_id, intervals in appearances:
            seconds = sum(_overlap(span, interval) for interval in intervals)
            if seconds > 0.0:
                totals[person_id] = totals.get(person_id, 0.0) + seconds
        totals = {
            person_id: seconds
            for person_id, seconds in totals.items()
            if seconds >= min_overlap_seconds
        }
        ranked = sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
        scene["person_ids"] = [person_id for person_id, _ in ranked]
        scene["person_overlap_seconds"] = {
            person_id: round(seconds, 3) for person_id, seconds in ranked
        }
        # The same ranking as a list of OBJECTS, which is the shape an edge writer can
        # iterate. `materialize-entity-graph` resolves an edge's `each` to a list
        # and then walks `entityIdPath` INTO each element: over `person_ids` the elements
        # are bare strings, so the path resolves to nothing and the edge silently writes
        # no links. The scene -> person edge declared on the episodic pipeline was
        # configured `each: "people"` with `entityIdPath: "person_id"` and
        # `metadataPaths: {note: "seconds"}` — this is the list it was written against,
        # and without it that edge would have produced nothing the moment appearances
        # were finally wired.
        scene["people"] = [
            {"person_id": person_id, "seconds": round(seconds, 3)} for person_id, seconds in ranked
        ]
        matched += len(ranked)
    return {
        "appearances_considered": len(appearances),
        "scene_person_links": matched,
        "scenes_with_people": sum(1 for s in scenes if s["person_ids"]),
    }


def lane_rows(scenes: list[dict[str, Any]], *, source_fps: float) -> list[dict[str, Any]]:
    """Render scenes as `structure.scenes` lane rows.

    Times go back to FRAMES over the source rate, the same timebase `video.shots` uses.
    Converting to seconds here would lose exactness at 30000/1001 and put the scene lane
    on a different timebase from the shot lane it was built from, so a scene would no
    longer line up with its own first shot in the timeline.

    ``mood`` is deliberately NOT written even though `scene-segment-schema` declares it.
    The platform catalog defines `mood` as an ``enum`` with no allowed values, which
    compiles to ``{"type": "string", "enum": []}`` — a constraint NO value satisfies, so
    writing it would fail the whole batch wherever the namespace is pinned. Verified by
    compiling the field. The free-text equivalent travels as `summary`.

    Fields the schema does not declare (`sceneIndex`, `setting`, `sentiment`,
    `personIds`, …) are written anyway: the compiled segment schema is open, so they
    persist. What they do NOT get is indexing — unbound fields are not searchable,
    filterable or facetable. Making them so needs catalog field ids and a new schema
    version, which is a platform change rather than a node one.

    ``timeOfDay`` was one of those until `scene-segment-schema` 1.1.0 declared it as a
    closed enum, so it is written in that enum's vocabulary — see
    :data:`LANE_TIME_OF_DAY`.
    """
    rows: list[dict[str, Any]] = []
    for scene in scenes:
        start_frames = round(float(scene["start_time"]) * source_fps)
        end_frames = round(float(scene["end_time"]) * source_fps)
        payload: dict[str, Any] = {
            "sceneIndex": scene["scene_index"],
            "shotCount": scene["shot_count"],
            "startShotIndex": scene["start_shot_id"],
            "endShotIndex": scene["end_shot_id"],
        }
        # Every optional attribute is OMITTED when absent rather than written null. A null
        # setting would make "unknown" a selectable facet value, implying it means
        # something; absent means the vote reached no answer.
        for key, value in (
            ("label", scene.get("setting")),
            ("setting", scene.get("setting")),
            (
                "timeOfDay",
                LANE_TIME_OF_DAY.get(str(scene.get("time_of_day") or "").strip().lower()),
            ),
            ("sentiment", scene.get("sentiment")),
            ("boundaryReason", scene.get("boundary_reason")),
        ):
            if value:
                payload[key] = value
        # READ from the record rather than recomputed here. The join moved to
        # `assemble_scenes` so the entity could reach it at all; recomputing it here as
        # well would be two implementations of one sentence, free to drift the first time
        # either changes.
        summary = str(scene.get("summary") or "").strip()
        if summary:
            payload["summary"] = summary
        for key, value in (
            ("personIds", scene.get("person_ids")),
            ("notable", scene.get("notable")),
            ("textsOnScreen", scene.get("texts_on_screen")),
            ("shotsGap", scene.get("shots_gap")),
            # Carried onto the lane for the same reason `shotsGap` is: the row
            # is what a reviewer reads, and where this node overrode the model's own
            # boundary is part of judging the row.
            ("absorbedBoundaries", scene.get("absorbed_boundaries")),
        ):
            if value:
                payload[key] = value
        if scene.get("brands"):
            payload["brands"] = [b.get("name") for b in scene["brands"] if b.get("name")]
        rows.append(
            {
                "timeRange": {
                    "start_time": {"value": start_frames, "rate": source_fps},
                    "duration": {
                        "value": max(1, end_frames - start_frames),
                        "rate": source_fps,
                    },
                },
                "payload": payload,
            }
        )
    return rows


def _reference(value: Any, *, what: str) -> dict[str, Any]:
    """Coerce an artifact reference, accepting it bare, wrapped, or JSON-encoded."""
    if isinstance(value, str):
        text = value.strip()
        # An unresolved placeholder arrives as its own literal text. Saying so is the
        # difference between a one-line wiring fix and reading this node's source: the
        # generic JSON error names a column number and nothing else.
        if text.startswith("{{") and text.endswith("}}"):
            raise AssembleScenesError(
                f"{what} is the literal placeholder {text!r} — the expression did not "
                "resolve, so the node it names is absent from the pipeline, is spelled "
                "differently, or does not publish that output."
            )
        if text.startswith("{"):
            try:
                value = json.loads(text)
            except ValueError as exc:
                raise AssembleScenesError(f"{what} is not valid JSON ({exc})") from exc
    if not isinstance(value, dict):
        raise AssembleScenesError(
            f"{what} must be an artifact reference object, got {type(value).__name__}"
        )
    block = value.get("artifact") if "artifact" in value else value
    if not isinstance(block, dict) or not str(block.get("uri") or "").strip():
        raise AssembleScenesError(f"{what} carries no 'uri'")
    return block


def _flag(value: Any) -> bool:
    """A boolean parameter that may arrive as text.

    A pipeline variable arrives as a string, and ``bool("false")`` is True — which would
    silently enable a heuristic for anyone who tried to turn it off.
    """
    if isinstance(value, str):
        return value.strip().lower() not in {"false", "0", "no", "off", ""}
    return bool(value)


def _number(value: Any, *, name: str, low: float, high: float) -> float:
    """A numeric parameter in ``[low, high]``, refused by name rather than clamped."""
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise AssembleScenesError(f"{name} is not a number: {value!r}") from exc
    if not low <= number <= high:  # also refuses NaN, which compares false
        raise AssembleScenesError(f"{name} must be between {low:g} and {high:g}, got {number}")
    return number


@node_handler
def handler(ctx: NodeContext, node_input: NodeInput) -> NodeOutput:
    """Fold the fan-out, assemble the scenes, correlate the people, write the lane."""
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = node_input.data if isinstance(node_input.data, dict) else {}

    manifest_uri = str(
        config.get("mapManifestUri")
        or data.get("manifest_uri")
        or data.get("map_manifest_uri")
        or ""
    ).strip()
    if not manifest_uri:
        raise AssembleScenesError(
            "no mapManifestUri. assemble-scenes runs downstream of analyze-shot-window's "
            "fan-out and reads the map MANIFEST, because map-items keeps per-chunk "
            "outputs out of its own output."
        )

    shots_ref = _reference(config.get("shots") or data.get("shots"), what="shots")
    shot_rows = list(read_artifact(ctx.s3.client, shots_ref))
    shots_by_id, ordered_ids, source_fps = read_shot_lane(shot_rows)

    try:
        max_unread_percent = float(
            config.get("maxUnreadWindowPercent", DEFAULT_MAX_UNREAD_WINDOW_PERCENT)
        )
    except (TypeError, ValueError) as exc:
        raise AssembleScenesError(
            f"maxUnreadWindowPercent is not a number: {config.get('maxUnreadWindowPercent')!r}"
        ) from exc
    if not 0.0 <= max_unread_percent <= 100.0:
        raise AssembleScenesError(
            f"maxUnreadWindowPercent must be between 0 and 100, got {max_unread_percent}"
        )

    docs, fan_out = read_window_documents(ctx, manifest_uri, max_unread_percent=max_unread_percent)

    unplaceable = sorted(set(docs) - set(shots_by_id))
    if unplaceable:
        raise AssembleScenesError(
            f"the fan-out reported shot id(s) {unplaceable[:8]} that the shot lane does "
            "not contain. The analyzer and the planner were run against different shot "
            "lanes, so no scene's times can be trusted."
        )

    merge_weak = _flag(config.get("mergeWeakBoundaries", True))

    # The window-edge rule needs to know where each window began, which the
    # analyzer echoes. With no starts recorded it does not run, and says so.
    window_starts = set(fan_out["window_start_shot_ids"])
    edge_enabled = _flag(config.get("mergeAtWindowEdge", True))
    edge_ran = edge_enabled and bool(window_starts)

    # The similarity rule needs the shot centroids. Not wired means off,
    # exactly as before; wired but unresolved is a wiring fault and `_reference` says so.
    similarity_threshold = _number(
        config.get("similarityMergeThreshold", DEFAULT_SIMILARITY_MERGE_THRESHOLD),
        name="similarityMergeThreshold",
        low=0.0,
        high=1.0,
    )
    lookback = int(
        _number(
            config.get("similarityLookbackShots", DEFAULT_SIMILARITY_LOOKBACK_SHOTS),
            name="similarityLookbackShots",
            low=1.0,
            high=1000.0,
        )
    )
    centroids: dict[int, list[float]] = {}
    centroids_raw = config.get("centroids") or data.get("centroids")
    if centroids_raw:
        centroids = read_centroids(
            read_artifact(ctx.s3.client, _reference(centroids_raw, what="centroids"))
        )
        foreign = sorted(set(centroids) - set(shots_by_id))
        if foreign:
            raise AssembleScenesError(
                f"the centroids name shot id(s) {foreign[:8]} that the shot lane does not "
                "contain. They were computed for a different shot lane, so every "
                "similarity would compare the wrong shots."
            )
    similarity_ran = bool(centroids) and similarity_threshold > 0

    groups, absorbed_by_rule = group_shots(
        docs,
        ordered_ids,
        merge_weak=merge_weak,
        window_starts=window_starts if edge_ran else None,
        centroids=centroids if similarity_ran else None,
        similarity_threshold=similarity_threshold,
        similarity_lookback=lookback,
    )
    absorbed_ids = {shot for shots in absorbed_by_rule.values() for shot in shots}
    scenes = build_scenes(groups, docs, shots_by_id, absorbed=absorbed_ids)
    absorbed_total = len(absorbed_ids)
    repaired = pairing_repairs(docs)

    # Resolved here rather than at the lane write: the appearances lane is addressed per
    # asset, so the id is needed before the correlation and not only after it.
    asset_id = str(config.get("assetId") or data.get("asset_id") or "").strip()

    # Two routes, and the INLINE one is checked first. There is deliberately no
    # route here that reads `appearances.people` out of durable asset state: AR-5
    # reserves the scope owner's segment plane to the dedicated metadata nodes, and no
    # node in this repository reads a lane.
    #
    #   `namedClusters` + `entityLookup` — `face-name` 1.2.0's decided clusters joined to
    #   the Person entities `collect-entities` minted, both produced in this same
    #   execution. No artifact to open, no identity-overlay node, no
    #   `appearance-identify`. This is the route for a recognised public figure.
    #
    #   `appearances` — the appearance ARTIFACT, which carries `personId` only once an
    #   identity overlay has been joined onto it (`appearance-identify`). Still the route
    #   for material that went through the identity pipeline.
    #
    # Inline first because it is the more specific statement: a run that produced named
    # clusters in THIS execution knows who is on screen and when, while the artifact may
    # be an older lane whose rows predate presence intervals. Both empty means the scenes
    # are still correct and simply name nobody, which is the honest result for material
    # that has not been through either.
    appearances: list[tuple[str, list[tuple[float, float]]]] = []
    appearances_source = "none"
    span_fallbacks = 0
    named_counts: dict[str, int] = {}
    named_raw = config.get("namedClusters") or data.get("named_clusters")
    appearances_raw = config.get("appearances") or data.get("appearances")
    if named_raw:
        appearances_source = "named_clusters"
        appearances, named_counts = read_named_clusters(
            named_raw,
            config.get("entityLookup") or data.get("lookup"),
            lookup_key=str(config.get("entityLookupKey") or DEFAULT_ENTITY_LOOKUP_KEY),
            external_id_template=str(
                config.get("externalIdTemplate") or DEFAULT_CELEBRITY_EXTERNAL_ID_TEMPLATE
            ),
        )
    elif appearances_raw:
        appearances_source = "artifact"
        appearances, span_fallbacks = read_appearances(
            read_artifact(ctx.s3.client, _reference(appearances_raw, what="appearances"))
        )
    try:
        min_overlap = float(config.get("minOverlapSeconds", DEFAULT_MIN_OVERLAP_SECONDS))
    except (TypeError, ValueError) as exc:
        raise AssembleScenesError(
            f"minOverlapSeconds is not a number: {config.get('minOverlapSeconds')!r}"
        ) from exc
    correlation = correlate_people(scenes, appearances, min_overlap_seconds=min_overlap)

    rows = lane_rows(scenes, source_fps=source_fps)
    lane_artifact = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        # `segments`, with every other lane — a lane is a lane, and the artifact stage set
        # is closed precisely so a scene-specific value cannot write somewhere nothing
        # reads.
        stage="segments",
        items=rows,
        producer={
            "node_id": ctx.node_id,
            "version": ctx.version,
            "namespace": SCENES_NAMESPACE,
            "scene_count": len(scenes),
            "shot_count": len(ordered_ids),
            "source_fps": source_fps,
            "windows_read": fan_out["windows_read"],
        },
    )

    # An OPTIONAL bound on the record list, off unless an operator sets one (see
    # DEFAULT_MAX_INLINE_BYTES for why the old default was wrong and what it cost). The
    # list reaches the next node through this node's `output.json` on S3, not through Step
    # Functions state, so its size is not measured against the 256 KB state limit.
    try:
        max_inline = int(config.get("maxInlineBytes", DEFAULT_MAX_INLINE_BYTES))
    except (TypeError, ValueError) as exc:
        raise AssembleScenesError(
            f"maxInlineBytes is not an integer: {config.get('maxInlineBytes')!r}"
        ) from exc
    inline_bytes = len(json.dumps(scenes, separators=(",", ":")).encode("utf-8"))
    if max_inline > 0 and inline_bytes > max_inline:
        raise AssembleScenesError(
            f"the scene record list is {inline_bytes} bytes, over the configured "
            f"maxInlineBytes of {max_inline} ({len(scenes)} scenes). This is an operator "
            "bound, not a platform limit: the list travels through this node's output.json "
            "on S3 and the same mechanism carries multi-megabyte lists elsewhere in this "
            "pipeline. The lane artifact was written and holds every scene. Raise "
            "maxInlineBytes, or set it to 0 to remove the bound."
        )

    gaps = sum(len(scene["shots_gap"]) for scene in scenes)
    log.info(
        JOURNAL_SCENES_ASSEMBLED,
        extra={
            "journal_event": JOURNAL_SCENES_ASSEMBLED,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
            "asset_id": asset_id,
            "scene_count": len(scenes),
            "shot_count": len(ordered_ids),
            # How many boundaries the model declared and this node overrode, and
            # whether the heuristic was on at all. Reported so a run says which
            # grouping produced its lane rather than leaving a reader to diff it.
            "merge_weak_boundaries": merge_weak,
            "absorbed_boundary_count": absorbed_total,
            # Node 1.2.0: which of the two new rules ran, and how much each absorbed.
            "merge_at_window_edge": edge_ran,
            "similarity_merge": similarity_ran,
            "similarity_merge_threshold": similarity_threshold,
            "similarity_lookback_shots": lookback,
            "centroids_read": len(centroids),
            "window_start_count": len(window_starts),
            "window_edge_absorbed_count": len(absorbed_by_rule["window_edge"]),
            "similarity_absorbed_count": len(absorbed_by_rule["similarity"]),
            # Flags the model paired with a reason that denies them.
            "pairing_repair_count": len(repaired),
            "shots_gap": gaps,
            "windows_read": fan_out["windows_read"],
            "windows_planned": fan_out["windows_planned"],
            "documents_read": fan_out["documents_read"],
            "unread_window_count": fan_out["unread_window_count"],
            "unread_shot_count": len(fan_out["unread_shot_ids"]),
            "appearances_source": appearances_source,
            "appearance_span_fallbacks": span_fallbacks,
            **named_counts,
            **correlation,
        },
    )

    return NodeOutput(
        data={
            # The BARE artifact block, so the pipeline can address
            # `{{nodes.assemble_scenes.output.scenes.uri}}` for
            # update-asset-metadata's itemsSourceUri. Wrapping it as {"artifact": {...}}
            # leaves that placeholder unresolved and passes the literal string on.
            "scenes": lane_artifact.to_payload()["artifact"],
            "scene_records": scenes,
            "scene_count": len(scenes),
            "shot_count": len(ordered_ids),
            "merge_weak_boundaries": merge_weak,
            "absorbed_boundary_count": absorbed_total,
            # Node 1.2.0. Which rule absorbed which declared boundary, so a lane that
            # differs from the model's own answer says why at every place it differs,
            # and whether each new rule actually ran rather than only whether it was on.
            "absorbed_boundaries_by_rule": absorbed_by_rule,
            "merge_at_window_edge": edge_ran,
            "window_start_count": len(window_starts),
            "window_edge_absorbed_count": len(absorbed_by_rule["window_edge"]),
            "similarity_merge": similarity_ran,
            "similarity_merge_threshold": similarity_threshold,
            "similarity_lookback_shots": lookback,
            "centroids_read": len(centroids),
            "similarity_absorbed_count": len(absorbed_by_rule["similarity"]),
            "pairing_repair_count": len(repaired),
            "pairing_repairs": repaired,
            "shots_gap_count": gaps,
            "namespace": SCENES_NAMESPACE,
            "asset_id": asset_id,
            "source_fps": source_fps,
            "windows_read": fan_out["windows_read"],
            "windows_planned": fan_out["windows_planned"],
            "reported_missing_shot_ids": fan_out["reported_missing_shot_ids"],
            # A window the fan-out lost, accounted rather than refused. These
            # shots carry no document, so they are not flagged as scene openings and
            # appear in their scene's `shots_gap` — the same mechanism as a shot the
            # model declined to report. Three separate numbers on purpose: a shot the
            # analyzer skipped, a window that never answered, and a scene boundary the
            # model placed are different facts about the run.
            "unread_window_count": fan_out["unread_window_count"],
            "unread_shot_ids": fan_out["unread_shot_ids"],
            "unread_windows": fan_out["unread_windows"],
            # Which route the people came from, so a run that named nobody says WHY: no
            # source configured, an empty lane, or no overlap. Without it the three are
            # one indistinguishable zero. `named_clusters` is the inline join added in
            # 1.4.0; `artifact` is the appearance lane.
            "appearances_source": appearances_source,
            # How many artifact rows had NO `presenceIntervals` and were correlated on
            # their bounding span instead. Reported rather than only logged
            # because it is the difference between a measured answer and an inferred one,
            # and the inferred one overstates: on the reference programme the span route
            # produced 21 scene-person links where real presence produced 13. Zero on the
            # inline route, which carries intervals or nothing.
            "appearance_span_fallbacks": span_fallbacks,
            # Why an inline join came out smaller than the vote did. `unresolved` means
            # the lookup had no Person for that cluster's external id — usually a vote
            # with no provider id, or an `externalIdTemplate` that does not match the
            # pipeline's. A run where every cluster is unresolved is a wiring fault, and
            # it would otherwise look exactly like an asset with no celebrities in it.
            "named_clusters_unresolved": named_counts.get("named_clusters_unresolved", 0),
            "named_clusters_without_intervals": named_counts.get(
                "named_clusters_without_intervals", 0
            ),
            **correlation,
        }
    )
