"""Turn per-sentence voiceprint neighbours into per-speaker match proposals.

WHAT THIS ANSWERS

"This asset's SPEAKER_00 — whose voice is it, among the voices already indexed?" The index
holds one vector per sentence, so a naive answer is one nearest neighbour per sentence, which
is dozens of unranked opinions about the same person. This aggregates them into one proposal
per speaker, with the evidence attached.

WHY VOTES AND NOT THE SINGLE BEST HIT

The single best neighbour across a speaker's sentences is the most confident answer and the
least reliable one. A voiceprint built from one short sentence can land very close to the
wrong person by accident, and taking a maximum is exactly the operation that surfaces such an
accident and hides the twenty sentences that disagreed with it. So a candidate's standing is
how many of this speaker's sentences chose it, and its score is the MEAN similarity over
those sentences — a candidate that wins narrowly but consistently beats one that wins once by
a wide margin.

WHY THE SAME ASSET IS EXCLUDED IN PYTHON

The point is cross-asset recognition, so a speaker's own sentences are not evidence about who
they are. S3 Vectors metadata filtering has no negation and no `in` operator — the store's own
comment records that a multi-asset restriction is "applied after the fact rather than pushed
down" — so this cannot be a filter and has to be a client-side drop. That costs part of the k
budget on self-hits, which is why the caller asks for more neighbours than it needs.

WHAT IT DELIBERATELY DOES NOT DECIDE

Whether a proposal becomes a link. Every result is a PROPOSAL with its evidence, and the
threshold is a floor on what is worth proposing rather than a verdict. Binding a voice to an
identity is the entities domain's decision; a pipeline that wrote the link itself would make a
guess indistinguishable from a confirmation.

"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "DEFAULT_MIN_SCORE",
    "DEFAULT_MIN_VOTES",
    "Candidate",
    "SpeakerMatch",
    "drop_self_hits",
    "propose_matches",
]

#: Cosine similarity floor for a candidate worth proposing at all.
#:
#: m2cv6's own clustering treats a mean pairwise distance below 0.2 as one speaker
#: (`single_speaker_threshold`), i.e. a similarity above 0.8. This is deliberately the same
#: number, so "the same voice" means one thing on both sides of the index rather than two.
DEFAULT_MIN_SCORE = 0.8

#: How many of a speaker's sentences must choose a candidate before it is proposed.
#:
#: Two, not one. One sentence agreeing is indistinguishable from one sentence being wrong,
#: and a voiceprint from a short sentence lands close to the wrong person often enough to
#: matter. A speaker with only one usable sentence therefore yields no proposal, which is the
#: honest outcome — there is no corroboration to be had.
DEFAULT_MIN_VOTES = 2


@dataclass
class Candidate:
    """One indexed identity a speaker's sentences pointed at."""

    asset_id: str
    speaker_id: str
    votes: int = 0
    #: Every similarity that voted for this candidate, so the mean is auditable.
    scores: list[float] = field(default_factory=list)

    @property
    def mean_score(self) -> float:
        return sum(self.scores) / len(self.scores) if self.scores else 0.0

    @property
    def best_score(self) -> float:
        return max(self.scores) if self.scores else 0.0

    @property
    def key(self) -> tuple[str, str]:
        return (self.asset_id, self.speaker_id)


@dataclass
class SpeakerMatch:
    """The proposal for one of this asset's speakers."""

    speaker_id: str
    sentences_considered: int
    matched: bool
    candidate: Candidate | None = None
    #: Runners-up, so a reviewer can see whether the winner was close-run.
    alternatives: list[Candidate] = field(default_factory=list)
    reason: str = ""


def drop_self_hits(hits: Iterable[dict[str, Any]], *, asset_id: str) -> list[dict[str, Any]]:
    """Remove neighbours from the asset being matched.

    A speaker's own sentences are the nearest thing to their own voiceprint and say nothing
    about who they are. Done here rather than as a query filter because S3 Vectors metadata
    filtering has no negation — see the module docstring.
    """
    kept: list[dict[str, Any]] = []
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        metadata = hit.get("metadata") if isinstance(hit.get("metadata"), dict) else {}
        if str(metadata.get("asset_id") or "") == asset_id:
            continue
        kept.append(hit)
    return kept


def propose_matches(
    sentence_hits: Sequence[tuple[str, list[dict[str, Any]]]],
    *,
    asset_id: str,
    min_score: float = DEFAULT_MIN_SCORE,
    min_votes: int = DEFAULT_MIN_VOTES,
) -> list[SpeakerMatch]:
    """Aggregate per-sentence neighbours into one proposal per speaker.

    Args:
        sentence_hits: ``(speaker_id, hits)`` per queried sentence. The same speaker appears
            once per sentence queried; that repetition is the evidence.
        asset_id: The asset being matched, whose own hits are dropped.
        min_score: Similarity floor. A hit below it does not vote at all — a weak hit is not
            weak evidence for a candidate, it is evidence about a different voice.
        min_votes: Corroborating sentences required before a candidate is proposed.

    Returns:
        One :class:`SpeakerMatch` per distinct speaker, ordered by speaker id so a re-run
        reports in the same order. Unmatched speakers are included WITH A REASON rather than
        omitted: "no voice in the index resembles this one" is a real and useful answer, and
        omitting it is indistinguishable from never having asked.
    """
    per_speaker: dict[str, dict[tuple[str, str], Candidate]] = {}
    considered: dict[str, int] = {}

    for speaker_id, hits in sentence_hits:
        speaker = str(speaker_id)
        considered[speaker] = considered.get(speaker, 0) + 1
        bucket = per_speaker.setdefault(speaker, {})

        for hit in drop_self_hits(hits, asset_id=asset_id):
            metadata = hit.get("metadata") if isinstance(hit.get("metadata"), dict) else {}
            other_speaker = str(metadata.get("speaker_id") or "")
            other_asset = str(metadata.get("asset_id") or "")
            if not other_speaker or not other_asset:
                # A row with no identity cannot be proposed as one. These exist only if
                # something wrote a vector without the metadata `voice-index-write`
                # guarantees, so they are skipped rather than made into a nameless match.
                continue
            try:
                score = float(hit.get("score"))
            except (TypeError, ValueError):
                continue
            if score < min_score:
                continue

            key = (other_asset, other_speaker)
            candidate = bucket.get(key)
            if candidate is None:
                candidate = Candidate(asset_id=other_asset, speaker_id=other_speaker)
                bucket[key] = candidate
            candidate.votes += 1
            candidate.scores.append(score)

    matches: list[SpeakerMatch] = []
    for speaker in sorted(considered):
        ranked = sorted(
            per_speaker.get(speaker, {}).values(),
            # Votes first, then mean similarity: a candidate that wins narrowly but
            # consistently beats one that wins once by a wide margin. The id breaks ties so
            # a re-run over identical evidence reports identically.
            key=lambda c: (-c.votes, -c.mean_score, c.asset_id, c.speaker_id),
        )
        qualified = [c for c in ranked if c.votes >= min_votes]

        if not qualified:
            near = ranked[0] if ranked else None
            if near is not None:
                reason = (
                    f"best candidate {near.asset_id}:{near.speaker_id} was chosen by "
                    f"{near.votes} of {considered[speaker]} sentences, below the "
                    f"{min_votes}-sentence corroboration floor"
                )
            elif considered[speaker]:
                reason = (
                    f"no indexed voice scored at or above {min_score} across "
                    f"{considered[speaker]} sentence(s)"
                )
            else:
                reason = "no sentences were queryable for this speaker"
            matches.append(
                SpeakerMatch(
                    speaker_id=speaker,
                    sentences_considered=considered[speaker],
                    matched=False,
                    alternatives=ranked[:3],
                    reason=reason,
                )
            )
            continue

        matches.append(
            SpeakerMatch(
                speaker_id=speaker,
                sentences_considered=considered[speaker],
                matched=True,
                candidate=qualified[0],
                alternatives=qualified[1:4],
            )
        )
    return matches
