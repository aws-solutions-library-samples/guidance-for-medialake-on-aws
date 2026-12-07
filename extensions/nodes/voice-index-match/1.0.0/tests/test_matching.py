"""Aggregating voiceprint neighbours into per-speaker proposals.

Pure arithmetic over scores and counts, which is why it is exhaustively testable here — and
why it needs to be. Every mistake produces a plausible identity claim: a maximum instead of a
mean surfaces one lucky accident and hides twenty sentences that disagreed, a missing
self-exclusion makes a speaker match themselves with near-perfect confidence, and a
single-vote proposal is indistinguishable from a single-vote error.
"""

from __future__ import annotations

import pytest
from matching import (
    DEFAULT_MIN_SCORE,
    DEFAULT_MIN_VOTES,
    drop_self_hits,
    propose_matches,
)


def _hit(asset: str, speaker: str, score: float) -> dict:
    return {"score": score, "metadata": {"asset_id": asset, "speaker_id": speaker}}


class TestTheDefaults:
    def test_the_score_floor_matches_the_clustering(self) -> None:
        """m2cv6 treats a mean pairwise DISTANCE below 0.2 as one speaker, i.e. a similarity
        above 0.8. The same number on both sides of the index means 'the same voice' means
        one thing rather than two."""
        assert DEFAULT_MIN_SCORE == 0.8

    def test_corroboration_is_two_sentences_not_one(self) -> None:
        """One sentence agreeing is indistinguishable from one sentence being wrong, and a
        voiceprint from a short sentence lands close to the wrong person often enough to
        matter."""
        assert DEFAULT_MIN_VOTES == 2


class TestDropSelfHits:
    def test_the_asset_being_matched_is_removed(self) -> None:
        """A speaker's own sentences are the nearest thing to their own voiceprint and say
        nothing about who they are."""
        hits = [_hit("a-1", "SPEAKER_00", 0.99), _hit("a-2", "SPEAKER_01", 0.9)]
        assert [h["metadata"]["asset_id"] for h in drop_self_hits(hits, asset_id="a-1")] == ["a-2"]

    def test_other_assets_survive(self) -> None:
        hits = [_hit("a-2", "S", 0.9), _hit("a-3", "S", 0.9)]
        assert len(drop_self_hits(hits, asset_id="a-1")) == 2

    def test_malformed_hits_are_skipped(self) -> None:
        assert drop_self_hits(["nope", None, _hit("a-2", "S", 0.9)], asset_id="a-1") == [
            _hit("a-2", "S", 0.9)
        ]

    def test_a_hit_with_no_metadata_is_kept_for_the_caller_to_reject(self) -> None:
        """This function's job is self-exclusion only. Identity validation belongs to the
        aggregation, which has the reason string to explain a rejection."""
        assert len(drop_self_hits([{"score": 0.9}], asset_id="a-1")) == 1


class TestProposeMatches:
    def test_a_corroborated_candidate_is_proposed(self) -> None:
        hits = [_hit("a-2", "SPEAKER_01", 0.9)]
        matches = propose_matches([("SPEAKER_00", hits), ("SPEAKER_00", hits)], asset_id="a-1")
        assert len(matches) == 1
        assert matches[0].matched
        assert matches[0].candidate.asset_id == "a-2"
        assert matches[0].candidate.speaker_id == "SPEAKER_01"
        assert matches[0].candidate.votes == 2

    def test_a_single_vote_is_not_enough(self) -> None:
        matches = propose_matches(
            [("SPEAKER_00", [_hit("a-2", "SPEAKER_01", 0.99)])], asset_id="a-1"
        )
        assert not matches[0].matched
        assert "corroboration floor" in matches[0].reason

    def test_votes_outrank_a_single_high_score(self) -> None:
        """THE ranking decision. A candidate that wins narrowly but consistently beats one
        that wins once by a wide margin — taking a maximum is exactly the operation that
        surfaces a lucky accident and hides the sentences that disagreed."""
        matches = propose_matches(
            [
                ("SPEAKER_00", [_hit("a-2", "CONSISTENT", 0.85), _hit("a-3", "LUCKY", 0.99)]),
                ("SPEAKER_00", [_hit("a-2", "CONSISTENT", 0.86)]),
                ("SPEAKER_00", [_hit("a-2", "CONSISTENT", 0.84)]),
            ],
            asset_id="a-1",
        )
        assert matches[0].candidate.speaker_id == "CONSISTENT"
        assert matches[0].candidate.votes == 3

    def test_the_score_reported_is_the_mean_not_the_best(self) -> None:
        matches = propose_matches(
            [
                ("SPEAKER_00", [_hit("a-2", "X", 0.8)]),
                ("SPEAKER_00", [_hit("a-2", "X", 1.0)]),
            ],
            asset_id="a-1",
        )
        assert matches[0].candidate.mean_score == pytest.approx(0.9)
        assert matches[0].candidate.best_score == pytest.approx(1.0)

    def test_a_hit_below_the_floor_does_not_vote(self) -> None:
        """A weak hit is not weak evidence for a candidate — it is evidence about a
        different voice."""
        matches = propose_matches(
            [
                ("SPEAKER_00", [_hit("a-2", "X", 0.5)]),
                ("SPEAKER_00", [_hit("a-2", "X", 0.5)]),
            ],
            asset_id="a-1",
        )
        assert not matches[0].matched
        assert "at or above 0.8" in matches[0].reason

    def test_self_hits_do_not_vote(self) -> None:
        matches = propose_matches(
            [
                ("SPEAKER_00", [_hit("a-1", "SPEAKER_00", 1.0)]),
                ("SPEAKER_00", [_hit("a-1", "SPEAKER_00", 1.0)]),
            ],
            asset_id="a-1",
        )
        assert not matches[0].matched

    def test_an_unmatched_speaker_is_reported_not_omitted(self) -> None:
        """'No voice in the index resembles this one' is a real answer, and omitting it is
        indistinguishable from never having asked."""
        matches = propose_matches([("SPEAKER_00", [])], asset_id="a-1")
        assert len(matches) == 1
        assert not matches[0].matched
        assert matches[0].reason

    def test_every_speaker_gets_exactly_one_proposal(self) -> None:
        hits = [_hit("a-2", "X", 0.9)]
        matches = propose_matches(
            [("SPEAKER_00", hits), ("SPEAKER_00", hits), ("SPEAKER_01", hits)],
            asset_id="a-1",
        )
        assert [m.speaker_id for m in matches] == ["SPEAKER_00", "SPEAKER_01"]

    def test_sentences_considered_is_reported(self) -> None:
        hits = [_hit("a-2", "X", 0.9)]
        matches = propose_matches([("SPEAKER_00", hits)] * 5, asset_id="a-1")
        assert matches[0].sentences_considered == 5

    def test_alternatives_are_carried_so_a_close_run_is_visible(self) -> None:
        matches = propose_matches(
            [
                ("SPEAKER_00", [_hit("a-2", "A", 0.9), _hit("a-3", "B", 0.89)]),
                ("SPEAKER_00", [_hit("a-2", "A", 0.9), _hit("a-3", "B", 0.89)]),
            ],
            asset_id="a-1",
        )
        assert matches[0].candidate.speaker_id == "A"
        assert [c.speaker_id for c in matches[0].alternatives] == ["B"]

    def test_near_misses_are_carried_on_a_rejection_too(self) -> None:
        matches = propose_matches([("SPEAKER_00", [_hit("a-2", "NEAR", 0.95)])], asset_id="a-1")
        assert not matches[0].matched
        assert [c.speaker_id for c in matches[0].alternatives] == ["NEAR"]

    def test_a_hit_without_identity_metadata_cannot_be_proposed(self) -> None:
        """These exist only if something wrote a vector without the metadata
        voice-index-write guarantees. Skipped rather than made into a nameless match."""
        bare = [{"score": 0.99, "metadata": {}}]
        matches = propose_matches([("SPEAKER_00", bare), ("SPEAKER_00", bare)], asset_id="a-1")
        assert not matches[0].matched

    def test_a_non_numeric_score_is_skipped(self) -> None:
        bad = [{"score": "high", "metadata": {"asset_id": "a-2", "speaker_id": "X"}}]
        matches = propose_matches([("SPEAKER_00", bad)] * 3, asset_id="a-1")
        assert not matches[0].matched

    def test_ordering_is_deterministic_across_identical_evidence(self) -> None:
        """A re-run over the same evidence must propose the same thing: an identity that
        changed between runs would look like a new person."""
        hits = [_hit("a-2", "A", 0.9), _hit("a-3", "B", 0.9)]
        first = propose_matches([("S", hits), ("S", hits)], asset_id="a-1")
        second = propose_matches([("S", hits), ("S", hits)], asset_id="a-1")
        assert first[0].candidate.key == second[0].candidate.key

    def test_the_thresholds_are_configurable(self) -> None:
        matches = propose_matches(
            [("SPEAKER_00", [_hit("a-2", "X", 0.6)])],
            asset_id="a-1",
            min_score=0.5,
            min_votes=1,
        )
        assert matches[0].matched

    def test_no_input_is_no_proposals(self) -> None:
        assert propose_matches([], asset_id="a-1") == []
