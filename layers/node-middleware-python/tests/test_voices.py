"""Tests for the voice identity binding rules.

Voice binding is evidence-based, never biometric — there is no voiceprint anywhere in this
design — so every one of these rules exists to stop a *claim* from becoming a *fact* too
easily. The interesting cases are all refusals:

* the confidence floor, which applies in EVERY mode including attended;
* the required excerpt, because an unfalsifiable name is worse than none;
* the speaker-label agreement, without which "Sarah said the anchor's name" names Sarah;
* cross-speaker attribution, which may reach a reviewer and may never resolve alone;
* the recurrence gate, so a passer-by with one line is not minted as a person.

"""

from __future__ import annotations

import pytest
from medialake_node_core.faces import ROUTE_ACCEPT, ROUTE_EVIDENCE, ROUTE_REVIEW
from medialake_node_core.voices import (
    MIN_TURNS_FOR_RECURRENCE,
    NAME_SOURCE_TRANSCRIPT,
    PATTERN_ADDRESSED,
    PATTERN_ATTRIBUTION,
    PATTERN_SELF_INTRODUCTION,
    TRANSCRIPT_NAME_MIN_CONFIDENCE,
    TRANSCRIPT_PATTERNS,
    UNATTENDED_PATTERNS,
    evidence_problems,
    route_transcript_name,
    summarize_speakers,
    transcript_excerpt_limit,
)


def _evidence(**overrides) -> dict:
    block = {
        "inferred_name": "Sarah Chen",
        "pattern": PATTERN_SELF_INTRODUCTION,
        "excerpt": "Hi, I'm Sarah Chen and this is the evening news.",
        "excerpt_time_ms": 41200,
        "speaker_label": "speaker_0",
        "confidence": 0.94,
        "extractor": {"kind": "prompt", "ref": "prompts/speaker-name", "version": "1.0.0"},
    }
    block.update(overrides)
    return block


class TestTheConstants:
    def test_the_floor_is_high_because_extraction_is_unmeasured(self):
        # It ships restrictive and widens only on measurement.
        assert TRANSCRIPT_NAME_MIN_CONFIDENCE == 0.9

    def test_the_name_source_is_the_lane_agnostic_value(self):
        # The lane's closed vocabulary is shared, so this means the same thing anywhere.
        assert NAME_SOURCE_TRANSCRIPT == "transcript_inference"

    def test_attribution_is_a_known_pattern_but_never_an_unattended_one(self):
        assert PATTERN_ATTRIBUTION in TRANSCRIPT_PATTERNS
        assert PATTERN_ATTRIBUTION not in UNATTENDED_PATTERNS
        assert set(UNATTENDED_PATTERNS) == {PATTERN_SELF_INTRODUCTION, PATTERN_ADDRESSED}

    def test_a_speaker_needs_more_than_one_line_to_be_a_person(self):
        assert MIN_TURNS_FOR_RECURRENCE == 3


class TestEvidenceValidation:
    def test_a_well_formed_block_has_no_problems(self):
        assert evidence_problems(_evidence(), speaker_label="speaker_0") == []

    def test_a_missing_excerpt_is_refused(self):
        problems = evidence_problems(_evidence(excerpt=""), speaker_label="speaker_0")
        # A reviewer cannot check it and an audit cannot revisit it.
        assert any("unfalsifiable" in problem for problem in problems)

    def test_an_oversized_excerpt_is_refused(self):
        problems = evidence_problems(
            _evidence(excerpt="x" * (transcript_excerpt_limit() + 1)),
            speaker_label="speaker_0",
        )
        # Otherwise a whole transcript rides into a field meant to hold one utterance.
        assert any("over the" in problem for problem in problems)

    def test_a_missing_name_is_refused(self):
        problems = evidence_problems(_evidence(inferred_name="  "), speaker_label="speaker_0")
        assert any("inferred_name" in problem for problem in problems)

    def test_an_unknown_pattern_is_refused_rather_than_treated_as_weakest(self):
        problems = evidence_problems(_evidence(pattern="vibes"), speaker_label="speaker_0")
        # A new extraction strategy needs a deliberate decision about whether it may
        # resolve; defaulting it to "evidence" would let it ship silently un-reviewed.
        assert any("deliberate decision" in problem for problem in problems)

    def test_the_speaker_label_must_match_the_turn_being_named(self):
        problems = evidence_problems(
            _evidence(speaker_label="speaker_1"), speaker_label="speaker_0"
        )
        assert any("ends up naming Sarah" in problem for problem in problems)

    def test_a_missing_speaker_label_is_refused(self):
        problems = evidence_problems(_evidence(speaker_label=""), speaker_label="speaker_0")
        assert any("speaker_label is required" in problem for problem in problems)

    @pytest.mark.parametrize("confidence", [None, "high", True, -0.1, 1.4])
    def test_confidence_must_be_a_number_in_range(self, confidence):
        problems = evidence_problems(_evidence(confidence=confidence), speaker_label="speaker_0")
        assert problems

    def test_the_extractor_reference_is_required(self):
        problems = evidence_problems(_evidence(extractor={}), speaker_label="speaker_0")
        # A name whose extractor is unknown cannot be re-judged when the prompt improves.
        assert any("extractor.ref" in problem for problem in problems)

    def test_a_non_object_block_is_reported_not_crashed_on(self):
        assert evidence_problems("Sarah", speaker_label="speaker_0")
        assert evidence_problems(None, speaker_label="speaker_0")

    def test_problems_are_returned_not_raised(self):
        """So a node can record a defective block as evidence-that-names-nobody instead of
        failing a whole asset over one bad utterance."""
        problems = evidence_problems(_evidence(excerpt="", confidence=2.0), speaker_label="s0")
        assert len(problems) >= 2


class TestRouting:
    def _route(self, *, mode="confidence", turns=5, **overrides) -> str:
        return route_transcript_name(
            _evidence(**overrides),
            speaker_label="speaker_0",
            review_mode=mode,
            turn_count=turns,
        )

    def test_a_confident_self_introduction_resolves_unattended(self):
        assert self._route() == ROUTE_ACCEPT

    def test_being_addressed_by_name_also_resolves(self):
        assert self._route(pattern=PATTERN_ADDRESSED) == ROUTE_ACCEPT

    def test_below_the_floor_is_evidence_in_every_mode(self):
        # An under-confident extraction should not even reach a reviewer as a proposal,
        # because a reviewer shown a name tends to confirm it.
        for mode in ("required", "confidence", "off"):
            assert self._route(mode=mode, confidence=0.89) == ROUTE_EVIDENCE

    def test_defective_evidence_names_nobody_whatever_its_confidence_claims(self):
        assert self._route(excerpt="", confidence=1.0) == ROUTE_EVIDENCE
        assert self._route(speaker_label="speaker_9", confidence=1.0) == ROUTE_EVIDENCE

    def test_a_speaker_who_barely_speaks_is_not_an_identity(self):
        # A passer-by who says one line does not become a person in the graph.
        assert self._route(turns=MIN_TURNS_FOR_RECURRENCE - 1) == ROUTE_EVIDENCE
        assert self._route(turns=MIN_TURNS_FOR_RECURRENCE) == ROUTE_ACCEPT

    def test_attribution_becomes_a_review_never_a_resolution(self):
        assert self._route(pattern=PATTERN_ATTRIBUTION) == ROUTE_REVIEW

    def test_attribution_stays_evidence_where_no_reviews_exist(self):
        # With reviews off it is not promoted to an acceptance it did not earn.
        assert self._route(mode="off", pattern=PATTERN_ATTRIBUTION) == ROUTE_EVIDENCE

    def test_required_mode_reviews_even_a_perfect_self_introduction(self):
        assert self._route(mode="required", confidence=1.0) == ROUTE_REVIEW

    def test_an_unknown_review_mode_raises(self):
        with pytest.raises(ValueError, match="unknown review_mode"):
            self._route(mode="whenever")

    def test_the_route_vocabulary_is_the_same_as_the_face_paths(self):
        """A caller handling both modalities handles one set of outcomes."""
        assert {ROUTE_ACCEPT, ROUTE_REVIEW, ROUTE_EVIDENCE} == {"accept", "review", "evidence"}


class TestSpeakerSummaries:
    def _turn(self, label: str, start: float, duration: float) -> dict:
        return {
            "timeRange": {
                "start_time": {"value": start, "rate": 1.0},
                "duration": {"value": duration, "rate": 1.0},
            },
            "payload": {"speaker": label},
        }

    def test_turns_fold_per_label(self):
        summaries = summarize_speakers(
            [
                self._turn("speaker_0", 0.0, 4.0),
                self._turn("speaker_0", 10.0, 6.0),
                self._turn("speaker_1", 20.0, 2.0),
            ]
        )
        by_label = {entry.speaker_label: entry for entry in summaries}
        assert by_label["speaker_0"].turn_count == 2
        assert by_label["speaker_0"].total_duration_ms == 10_000
        assert by_label["speaker_0"].first_start_ms == 0
        assert by_label["speaker_0"].last_end_ms == 16_000

    def test_the_order_is_speaking_time_descending_and_stable(self):
        summaries = summarize_speakers(
            [
                self._turn("speaker_1", 0.0, 2.0),
                self._turn("speaker_0", 5.0, 30.0),
            ]
        )
        # The anchor before the two-line contributor, and the same order on every read.
        assert [entry.speaker_label for entry in summaries] == ["speaker_0", "speaker_1"]

    def test_ties_break_on_the_label_so_the_order_never_reshuffles(self):
        summaries = summarize_speakers(
            [self._turn("speaker_b", 0.0, 5.0), self._turn("speaker_a", 6.0, 5.0)]
        )
        assert [entry.speaker_label for entry in summaries] == ["speaker_a", "speaker_b"]

    def test_an_unattributed_turn_does_not_invent_a_speaker(self):
        # Diarization that could not attribute a stretch of audio produced a turn, not a
        # person; folding it under an empty label would mint one out of the remainder.
        summaries = summarize_speakers(
            [self._turn("", 0.0, 5.0), self._turn("speaker_0", 6.0, 5.0)]
        )
        assert [entry.speaker_label for entry in summaries] == ["speaker_0"]

    def test_recurring_follows_the_turn_count(self):
        turns = [
            self._turn("speaker_0", float(index), 1.0) for index in range(MIN_TURNS_FOR_RECURRENCE)
        ]
        assert summarize_speakers(turns)[0].recurring is True
        assert summarize_speakers(turns[:-1])[0].recurring is False

    def test_flat_millisecond_turns_are_accepted_too(self):
        """The lane is written in OTIO seconds, but an upstream node's own output often
        carries plain milliseconds — accepting both keeps this usable on either side of the
        lane write."""
        summaries = summarize_speakers(
            [{"payload": {"speaker": "speaker_0", "timeStartMs": 1000, "timeEndMs": 4000}}]
        )
        assert summaries[0].total_duration_ms == 3000

    def test_malformed_rows_are_skipped_rather_than_fatal(self):
        assert summarize_speakers([None, "x", {}, {"payload": {}}]) == []

    def test_no_turns_yields_no_speakers(self):
        assert summarize_speakers([]) == []
        assert summarize_speakers(None) == []


class TestTheOtioTimebaseIsHonoured:
    """An OTIO ``RationalTime`` is ``value`` ticks at ``rate`` per second.

    Every other test in this file uses ``rate: 1.0``, where ``value`` and seconds coincide —
    which is exactly why ignoring the rate was invisible. `transcribe-audio._range_bounds`
    divides by rate on the way in and re-multiplies on the way out, so a provider reporting
    any other timebase reaches these helpers with ticks, not seconds.
    """

    def _turn(self, label: str, start: float, duration: float, rate: float) -> dict:
        # Ticks, as a provider on this timebase would report them.
        return {
            "timeRange": {
                "start_time": {"value": start * rate, "rate": rate},
                "duration": {"value": duration * rate, "rate": rate},
            },
            "payload": {"speaker": label},
        }

    def test_a_millisecond_timebase_is_not_a_thousand_times_longer(self):
        """The failure this guards is silent, not loud.

        At ``rate: 1000`` an unscaled read makes every turn 1000x longer: minimum-turn
        thresholds pass trivially and `total_duration_ms` ranks a speaker who said two
        words above one who spoke for a minute.
        """
        (summary,) = summarize_speakers([self._turn("speaker_0", 1.5, 4.0, 1000.0)])
        assert summary.total_duration_ms == 4000
        assert summary.first_start_ms == 1500
        assert summary.last_end_ms == 5500

    def test_every_timebase_agrees_on_the_same_wall_clock_span(self):
        """The whole point of carrying a rate: the same speech, described three ways."""
        spans = [
            summarize_speakers([self._turn("speaker_0", 2.0, 3.0, rate)])[0]
            for rate in (1.0, 24.0, 1000.0)
        ]
        assert {s.total_duration_ms for s in spans} == {3000}
        assert {s.first_start_ms for s in spans} == {2000}

    def test_a_non_integral_video_rate_survives(self):
        """29.97 fps is 30000/1001, and it is what real material is delivered at."""
        (summary,) = summarize_speakers([self._turn("speaker_0", 0.0, 1.0, 30000.0 / 1001.0)])
        assert summary.total_duration_ms == 1000

    def test_a_zero_rate_is_read_as_seconds_rather_than_dividing_by_zero(self):
        """A malformed range should not fail a whole run over one cue."""
        turn = {
            "timeRange": {
                "start_time": {"value": 1.0, "rate": 0},
                "duration": {"value": 2.0, "rate": 0},
            },
            "payload": {"speaker": "speaker_0"},
        }
        (summary,) = summarize_speakers([turn])
        assert summary.total_duration_ms == 2000

    def test_a_bare_number_is_still_seconds(self):
        """The segment plane writes plain float seconds — `shot-detect.lane_rows` does.

        There is no rate to apply to a bare number, and treating it as ticks would break
        every lane row written through the segment protocol.
        """
        turn = {
            "timeRange": {"start_time": 2.0, "duration": 3.0},
            "payload": {"speaker": "speaker_0"},
        }
        (summary,) = summarize_speakers([turn])
        assert summary.first_start_ms == 2000
        assert summary.total_duration_ms == 3000

    def test_transcribe_audio_cue_items_fold_directly(self):
        """The shape `transcribe-audio` emits IS a usable turn set.

        It carries `payload.speaker` verbatim when the provider diarizes, in OTIO ticks at
        the provider's own rate — so a native transcript can feed `speaker-identify` with no
        adapter, which is what makes a fully native voice pipeline possible.
        """
        rate = 1000.0
        cues = [
            {
                "timeRange": {
                    "start_time": {"value": 0.0 * rate, "rate": rate},
                    "duration": {"value": 2.0 * rate, "rate": rate},
                },
                "payload": {"label": "Hello, I am Sarah.", "speaker": "speaker_0"},
            },
            {
                "timeRange": {
                    "start_time": {"value": 2.0 * rate, "rate": rate},
                    "duration": {"value": 3.0 * rate, "rate": rate},
                },
                "payload": {"label": "Good to meet you.", "speaker": "speaker_1"},
            },
        ]
        summaries = {s.speaker_label: s for s in summarize_speakers(cues)}
        assert summaries["speaker_0"].total_duration_ms == 2000
        assert summaries["speaker_1"].total_duration_ms == 3000
