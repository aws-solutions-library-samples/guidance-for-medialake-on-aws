"""Voice identity binding — the pure rules.

Binding a name to a voice is **evidence-based, never biometric**. No voiceprint is
computed, stored or compared anywhere in this design (non-goals), so there is no
collection, no vector and no similarity score here. What there is instead is a claim
lifted from the transcript — "I'm Sarah Chen", "thanks, Sarah" — and the whole job of this
module is to be conservative about when such a claim is allowed to name a person.

It is deliberately more restrictive than the face path, because the two have different
measurement. A face match carries a similarity produced by a model with a published
version; a name extracted from a transcript carries an extractor's own confidence and no
external calibration at all. So:

* **A floor of 0.9**, above which a name may resolve, and below which the evidence is
  retained and names nobody in any mode, attended or not.
* **The excerpt is required.** A name with no quotable utterance is unfalsifiable — a
  reviewer cannot check it and an audit cannot revisit it — and unfalsifiable is worse
  than absent.
* **The speaker label must agree.** The utterance has to belong to the turn being named,
  or "Sarah said the anchor's name" names Sarah.
* **Cross-speaker attribution never resolves unattended.** Deciding which of two labels a
  third-person name belongs to is exactly the part this phase has no measurement for, so
  it is evidence for a human and nothing more.

Kept pure (no clock, no I/O, no AWS) for the same reason ``faces.py`` is: these thresholds
ARE the policy, and asserting them should not require a pipeline.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "ATTRIBUTION",
    "MIN_TURNS_FOR_RECURRENCE",
    "NAME_SOURCE_TRANSCRIPT",
    "PATTERN_ADDRESSED",
    "PATTERN_ATTRIBUTION",
    "PATTERN_SELF_INTRODUCTION",
    "TRANSCRIPT_NAME_MIN_CONFIDENCE",
    "TRANSCRIPT_PATTERNS",
    "UNATTENDED_PATTERNS",
    "SpeakerSummary",
    "evidence_problems",
    "route_transcript_name",
    "summarize_speakers",
    "transcript_excerpt_limit",
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: The lane ``nameSource`` value a transcript-derived binding writes. Shares the
#: lane-agnostic closed vocabulary, so it means the same thing on any lane.
NAME_SOURCE_TRANSCRIPT = "transcript_inference"

#: Below this the block is evidence on the candidate and nothing more: it never names an
#: identity in any mode, attended or not. Deliberately high because extraction quality is
#: unmeasured here — it ships restrictive and widens only on measurement.
TRANSCRIPT_NAME_MIN_CONFIDENCE = 0.9

PATTERN_SELF_INTRODUCTION = "self_introduction"
PATTERN_ADDRESSED = "addressed_by_name"
PATTERN_ATTRIBUTION = "attribution"

#: The closed pattern set. An unknown pattern is refused rather than treated as the
#: weakest, because a new extraction strategy needs a deliberate decision about whether it
#: may resolve — defaulting it to "evidence" would let it ship silently un-reviewed.
TRANSCRIPT_PATTERNS = (PATTERN_SELF_INTRODUCTION, PATTERN_ADDRESSED, PATTERN_ATTRIBUTION)

#: Patterns that may resolve without a human. ``attribution`` — one speaker naming another
#: — is excluded: binding the name to the RIGHT label is the part this phase cannot
#: measure, so it is evidence for a reviewer and never an unattended resolution.
UNATTENDED_PATTERNS = (PATTERN_SELF_INTRODUCTION, PATTERN_ADDRESSED)

#: Alias kept for readability at call sites that only care about the excluded pattern.
ATTRIBUTION = PATTERN_ATTRIBUTION

#: How many turns a speaker label must hold before it is a candidate identity at all.
#: Mirrors the face path's ``MIN_APPEARANCES`` and for the same reason: a single utterance
#: is not a person worth minting, and minting on one is how a library accumulates
#: thousands of unlinked drafts.
MIN_TURNS_FOR_RECURRENCE = 3

#: Excerpts are bounded before they are stored. An unbounded excerpt would let a whole
#: transcript ride into a DynamoDB item through a field meant to hold one utterance.
_EXCERPT_MAX_CHARS = 500


def transcript_excerpt_limit() -> int:
    """The excerpt cap, exposed so a node trims rather than being rejected at the write."""
    return _EXCERPT_MAX_CHARS


# ---------------------------------------------------------------------------
# Evidence validation
# ---------------------------------------------------------------------------


def evidence_problems(evidence: Any, *, speaker_label: str) -> list[str]:
    """Everything wrong with a ``transcript_evidence`` block, as messages.

    Returns a LIST rather than raising, so a node can record a defective block as
    evidence-that-names-nobody instead of failing a whole asset over one bad utterance.
    The caller decides which of those two it wants; this decides what is wrong.

    ``speaker_label`` is the label of the turn being named. The check that the excerpt
    belongs to it is the most important one here and the easiest to leave out.
    """
    problems: list[str] = []
    if not isinstance(evidence, dict):
        return [f"transcript_evidence must be an object, got {type(evidence).__name__}"]

    name = str(evidence.get("inferred_name") or "").strip()
    if not name:
        problems.append("inferred_name is required: a binding with no name binds nothing")

    pattern = str(evidence.get("pattern") or "").strip()
    if pattern not in TRANSCRIPT_PATTERNS:
        problems.append(
            f"pattern {pattern!r} is not one of {', '.join(TRANSCRIPT_PATTERNS)}; an "
            "unknown extraction strategy needs a deliberate decision about whether it may "
            "resolve, so it is refused rather than assumed weakest"
        )

    excerpt = str(evidence.get("excerpt") or "").strip()
    if not excerpt:
        problems.append(
            "excerpt is required: a transcript-derived name with no quotable utterance is "
            "unfalsifiable, which is worse than no name at all"
        )
    elif len(excerpt) > _EXCERPT_MAX_CHARS:
        problems.append(
            f"excerpt is {len(excerpt)} characters, over the {_EXCERPT_MAX_CHARS} cap; "
            "trim it at the extractor rather than letting a transcript ride into a field "
            "meant to hold one utterance"
        )

    confidence = evidence.get("confidence")
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
        problems.append("confidence is required and must be a number between 0 and 1")
    elif not 0.0 <= float(confidence) <= 1.0:
        problems.append(f"confidence {confidence} is outside 0..1")

    evidence_label = str(evidence.get("speaker_label") or "").strip()
    if not evidence_label:
        problems.append(
            "speaker_label is required: without it there is no way to check that the "
            "utterance belongs to the turn being named"
        )
    elif speaker_label and evidence_label != speaker_label:
        problems.append(
            f"the excerpt belongs to {evidence_label!r} but the turn being named is "
            f"{speaker_label!r}; binding across labels is how 'Sarah said the anchor's "
            "name' ends up naming Sarah"
        )

    extractor = evidence.get("extractor")
    if not isinstance(extractor, dict) or not str(extractor.get("ref") or "").strip():
        problems.append(
            "extractor.ref is required so a prompt change is visible in provenance; a name "
            "whose extractor is unknown cannot be re-judged when the prompt improves"
        )

    return problems


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------


def route_transcript_name(
    evidence: Any,
    *,
    speaker_label: str,
    review_mode: str,
    turn_count: int,
    review_floor: float = TRANSCRIPT_NAME_MIN_CONFIDENCE,
) -> str:
    """What happens to a transcript-derived name: evidence, review, or accept.

    Deliberately simpler than the face path's three bands, because there is nothing here
    to band ON. A similarity is a calibrated distance between two vectors; an extractor's
    confidence is a number it reports about itself. So there is ONE gate, not a graduated
    scale, and everything that clears it is still subject to the review mode.

    The order of the checks is the policy:

    1. **Defective evidence is evidence.** A block that fails validation cannot name
       anybody, whatever its confidence claims.
    2. **A speaker who barely speaks is not an identity.** Below
       ``MIN_TURNS_FOR_RECURRENCE`` the name is retained and binds nothing, so a passer-by
       who says one line does not become a person in the graph.
    3. **Below the floor is evidence.** In every mode, attended included: an under-confident
       extraction should not even reach a reviewer as a proposal, because a reviewer
       shown a name tends to confirm it.
    4. **Attribution never resolves unattended.** It may become a review; it may not
       become a resolution.
    5. Then the mode decides, exactly as it does for faces.

    Returns one of ``evidence`` / ``review`` / ``accept`` — the same vocabulary
    ``faces.route_collection_match`` returns, so a caller handling both modalities handles
    one set of outcomes.
    """
    from medialake_node_core.faces import (
        REVIEW_MODE_CONFIDENCE,
        REVIEW_MODE_OFF,
        REVIEW_MODE_REQUIRED,
        ROUTE_ACCEPT,
        ROUTE_EVIDENCE,
        ROUTE_REVIEW,
    )

    if review_mode not in (REVIEW_MODE_REQUIRED, REVIEW_MODE_CONFIDENCE, REVIEW_MODE_OFF):
        raise ValueError(
            f"unknown review_mode {review_mode!r}; expected one of "
            f"{REVIEW_MODE_REQUIRED}, {REVIEW_MODE_CONFIDENCE}, {REVIEW_MODE_OFF}"
        )

    if evidence_problems(evidence, speaker_label=speaker_label):
        return ROUTE_EVIDENCE
    if turn_count < MIN_TURNS_FOR_RECURRENCE:
        return ROUTE_EVIDENCE
    if float(evidence.get("confidence") or 0.0) < review_floor:
        return ROUTE_EVIDENCE

    pattern = str(evidence.get("pattern") or "")
    if review_mode == REVIEW_MODE_REQUIRED:
        return ROUTE_REVIEW
    if pattern not in UNATTENDED_PATTERNS:
        # A human may still decide it — but only where reviews exist. With reviews off it
        # stays evidence rather than being promoted to an acceptance it did not earn.
        return ROUTE_REVIEW if review_mode == REVIEW_MODE_CONFIDENCE else ROUTE_EVIDENCE
    return ROUTE_ACCEPT


# ---------------------------------------------------------------------------
# Speaker aggregation
# ---------------------------------------------------------------------------


@dataclass
class SpeakerSummary:
    """One diarized speaker label, folded over the turns it holds."""

    speaker_label: str
    turn_count: int = 0
    total_duration_ms: int = 0
    first_start_ms: int = 0
    last_end_ms: int = 0
    excerpts: list[str] = field(default_factory=list)

    @property
    def recurring(self) -> bool:
        """Whether this label speaks often enough to be a candidate identity."""
        return self.turn_count >= MIN_TURNS_FOR_RECURRENCE


def summarize_speakers(turns: Any) -> list[SpeakerSummary]:
    """Fold speaker-turn rows into one summary per provider label.

    Ordered by total speaking time descending, then by label, so the anchor comes before
    the two-line contributor and the order is stable across runs. An unstable order would
    make a candidate list reshuffle between reads for no reason a user can see.

    Turns with no ``speaker`` label are skipped: diarization that could not attribute a
    stretch of audio has produced a turn, not a speaker, and folding it under an empty
    label would invent a person out of the unattributed remainder.
    """
    summaries: dict[str, SpeakerSummary] = {}
    for turn in turns or []:
        if not isinstance(turn, dict):
            continue
        payload = turn.get("payload") if isinstance(turn.get("payload"), dict) else turn
        label = str(payload.get("speaker") or "").strip()
        if not label:
            continue
        start_ms, end_ms = _turn_bounds(turn)
        summary = summaries.setdefault(label, SpeakerSummary(speaker_label=label))
        if summary.turn_count == 0:
            summary.first_start_ms = start_ms
        summary.turn_count += 1
        summary.total_duration_ms += max(0, end_ms - start_ms)
        summary.first_start_ms = min(summary.first_start_ms, start_ms)
        summary.last_end_ms = max(summary.last_end_ms, end_ms)
    return sorted(
        summaries.values(),
        key=lambda entry: (-entry.total_duration_ms, entry.speaker_label),
    )


def _turn_bounds(turn: dict[str, Any]) -> tuple[int, int]:
    """Milliseconds a turn spans, from an OTIO time range or flat millisecond fields.

    Two shapes because the lane is written through the segment protocol (an OTIO
    ``timeRange`` in seconds) while an upstream node's own output often carries plain
    milliseconds. Accepting both keeps this usable on either side of the lane write.
    """
    time_range = turn.get("timeRange") or turn.get("time_range")
    if isinstance(time_range, dict):
        start = _otio_seconds(time_range.get("start_time"))
        duration = _otio_seconds(time_range.get("duration"))
        return round(start * 1000), round((start + duration) * 1000)
    payload = turn.get("payload") if isinstance(turn.get("payload"), dict) else turn
    start_ms = int(payload.get("time_start_ms") or payload.get("timeStartMs") or 0)
    end_ms = int(payload.get("time_end_ms") or payload.get("timeEndMs") or start_ms)
    return start_ms, end_ms


def _otio_seconds(value: Any) -> float:
    """Seconds from an OTIO ``RationalTime``-shaped dict, or a bare number.

    An OTIO ``RationalTime`` is ``value`` TICKS at ``rate`` ticks per second, so the
    seconds it denotes are ``value / rate``. Ignoring the rate silently multiplies every
    duration by it: a provider reporting a millisecond timebase (``rate: 1000``) would make
    each turn appear 1000x longer, which does not fail — it makes `MIN_SPEAKER_TURNS`-style
    thresholds pass trivially and makes `total_duration_ms` rank a speaker who said two
    words above one who spoke for a minute. `transcribe-audio._range_bounds` divides by rate
    on the way in and re-multiplies on the way out, so this is the same convention read from
    the other side, not a new one.

    A bare number is taken as seconds already, which is what the segment plane writes
    (`shot-detect.lane_rows` emits plain float seconds) — there is no rate to apply.
    """
    if isinstance(value, dict):
        try:
            ticks = float(value.get("value") or 0.0)
        except (TypeError, ValueError):
            return 0.0
        try:
            # `or 1.0` twice: absent, and explicitly zero. A zero rate is unusable and
            # dividing by it would raise; treating it as 1 keeps a malformed range readable
            # as seconds instead of failing a whole run over one cue.
            rate = float(value.get("rate") or 1.0) or 1.0
        except (TypeError, ValueError):
            rate = 1.0
        return ticks / rate
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
