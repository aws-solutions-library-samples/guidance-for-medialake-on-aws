"""Tests for the WER module and the baseline corpus.

WHAT THESE EXIST TO CATCH

The dangerous failure here is not an arithmetic bug, it is a **category error**: reporting
the model's agreement with its own output as a word error rate. That number would look
plausible, would be near zero, and would satisfy the quality gate while measuring nothing.
So the first block below is about the refusal, not the maths.

* **A machine pin reported as a WER.** `evaluate()` must return `word_error_rate is None`
  for `MACHINE_PIN`. A caller wanting to publish a WER then has to have supplied ground
  truth, and one publishing `distance_rate` as a WER is doing it visibly.
* **A cross-platform pin comparison read as a regression.** int8 greedy decode is not
  portable: 29 cues on Lambda arm64, 33 on macOS arm64, same artifacts. A pin taken on the
  wrong platform differs for a reason that is not a regression.
* **The three edit operations collapsed into one distance.** For ASR the split is
  diagnostic: a run of insertions is this model's decode-loop signature on sung audio, and
  deletions are dropped audio — a decoding fault versus a cropping fault.
* **Apostrophe and punctuation noise.** The tokeniser emits `’` where a human reference
  carries `'`. Unnormalised, every contraction scores as a substitution and inflates the
  whole corpus by a few points for nothing.
* **A corpus that quietly loses its platform stamp or its kind**, which is what would make
  the first two failures possible again.

"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import wer as wer_mod

BASELINE = Path(__file__).resolve().parents[1] / "baseline" / "corpus.json"


# ── The refusal ───────────────────────────────────────────────────────


class TestAMachinePinIsNotAWordErrorRate:
    """The category error this module exists to make impossible."""

    def test_a_machine_pin_yields_no_word_error_rate(self):
        e = wer_mod.evaluate(
            reference="make it a little longer",
            hypothesis="make it a little longer",
            reference_kind=wer_mod.ReferenceKind.MACHINE_PIN,
            platform="lambda-arm64",
            reference_platform="lambda-arm64",
        )
        assert e.word_error_rate is None
        # The distance is still available — it is the regression signal, just not a WER.
        assert e.distance_rate == 0.0

    def test_ground_truth_does_yield_one(self):
        e = wer_mod.evaluate(
            reference="make it a little longer",
            hypothesis="make it a little shorter",
            reference_kind=wer_mod.ReferenceKind.GROUND_TRUTH,
            platform="lambda-arm64",
            reference_platform="lambda-arm64",
        )
        assert e.word_error_rate == pytest.approx(1 / 5)
        assert e.word_error_rate == e.distance_rate

    def test_a_pin_difference_on_the_same_platform_is_a_regression(self):
        e = wer_mod.evaluate(
            reference="bye bye bye",
            hypothesis="bye bye",
            reference_kind=wer_mod.ReferenceKind.MACHINE_PIN,
            platform="lambda-arm64",
            reference_platform="lambda-arm64",
        )
        assert e.is_regression is True

    def test_a_pin_difference_across_platforms_is_NOT_a_regression(self):
        """29 cues on Lambda arm64 against 33 on macOS arm64, same artifacts and code.

        Quantised kernels differ and greedy decoding amplifies a tie-break into a different
        sentence. Calling that a regression would send someone hunting a decode bug that is
        not there.
        """
        e = wer_mod.evaluate(
            reference="bye bye bye",
            hypothesis="bye bye",
            reference_kind=wer_mod.ReferenceKind.MACHINE_PIN,
            platform="macos-arm64",
            reference_platform="lambda-arm64",
        )
        assert e.platform_matches is False
        assert e.is_regression is False
        assert e.counts.total > 0  # the difference is still reported, just not as a fault

    def test_ground_truth_is_never_a_regression_however_wrong(self):
        """A bad WER is a quality result, not a drift alarm. Conflating them would make
        every genuinely hard song look like a broken build."""
        e = wer_mod.evaluate(
            reference="the quick brown fox",
            hypothesis="totally different words entirely",
            reference_kind=wer_mod.ReferenceKind.GROUND_TRUTH,
            platform="lambda-arm64",
            reference_platform="lambda-arm64",
        )
        assert e.word_error_rate == 1.0
        assert e.is_regression is False


# ── The three operations ──────────────────────────────────────────────


class TestTheEditOperationsStaySeparate:
    def test_a_substitution(self):
        c = wer_mod.word_edit_counts("make it longer", "make it shorter")
        assert (c.substitutions, c.insertions, c.deletions) == (1, 0, 0)

    def test_a_deletion_is_dropped_audio(self):
        c = wer_mod.word_edit_counts("make it a little longer", "make it longer")
        assert c.deletions == 2
        assert c.substitutions == 0 and c.insertions == 0

    def test_a_run_of_insertions_is_the_decode_loop_signature(self):
        """What this model actually does on sung audio — `probableLoop`, 'Bye!' eight
        times. Reported as insertions rather than folded into a total, because a loop and
        dropped audio need different investigations."""
        c = wer_mod.word_edit_counts("bye", "bye bye bye bye bye")
        assert c.insertions == 4
        assert c.substitutions == 0 and c.deletions == 0
        # Rate above 1 is meaningful here and must not be clamped.
        assert c.rate == pytest.approx(4.0)

    def test_identical_transcripts_score_zero(self):
        c = wer_mod.word_edit_counts("bye bye bye", "bye bye bye")
        assert c.total == 0 and c.rate == 0.0

    def test_two_empty_transcripts_agree_rather_than_dividing_by_zero(self):
        assert wer_mod.wer("", "") == 0.0

    def test_an_empty_reference_with_output_is_one_not_infinity(self):
        """An infinity is not comparable to anything, and this case is real: it is what an
        instrumental track scored against a hallucinating model looks like."""
        assert wer_mod.wer("", "bye bye") == 1.0

    def test_everything_deleted_is_a_rate_of_one(self):
        assert wer_mod.wer("make it a little longer", "") == 1.0


# ── Normalisation ─────────────────────────────────────────────────────


class TestNormalisationRemovesNoiseNotSignal:
    def test_typographic_and_ascii_apostrophes_are_the_same_word(self):
        """True, but NOT because of NFKC — the punctuation strip removes both apostrophe
        forms, so they agree before any Unicode folding happens.

        This test originally carried a docstring crediting NFKC, and it passed with NFKC
        deleted. Kept because the behaviour is worth pinning; the credit moved to the test
        below, which is the one NFKC actually earns.
        """
        assert wer_mod.wer("i'll never cross your lines", "i\u2019ll never cross your lines") == 0.0

    def test_nfkc_folds_compatibility_forms_the_punctuation_strip_cannot(self):
        """What NFKC is actually for: forms that ARE word characters, so stripping cannot
        reach them.

        The `ﬁ` ligature and full-width Latin both survive punctuation removal intact and
        score as substitutions against an ASCII reference. Both are real for a corpus that
        is not all English — full-width text appears wherever CJK-locale tooling has been
        near it. Deleting the NFKC call fails HERE, which is what the apostrophe test
        above only appeared to do.
        """
        assert wer_mod.wer("fine lines", "\ufb01ne lines") == 0.0
        assert wer_mod.wer("make it longer", "\uff4d\uff41\uff4b\uff45 it longer") == 0.0

    def test_case_is_ignored(self):
        assert wer_mod.wer("Make It Longer", "make it longer") == 0.0

    def test_punctuation_is_not_a_token(self):
        """Whisper's comma placement in sung text is not a transcription fact, and scoring
        it would move the baseline on changes nobody cares about."""
        assert wer_mod.wer("bye, bye. bye!", "bye bye bye") == 0.0

    def test_collapsed_whitespace(self):
        assert wer_mod.normalise("  make   it \n longer ") == ["make", "it", "longer"]

    def test_a_real_substitution_still_counts(self):
        """The over-normalisation guard: if punctuation stripping also merged words, this
        would pass for the wrong reason."""
        assert wer_mod.wer("bye bye", "bye hello") == pytest.approx(0.5)


# ── The committed corpus ──────────────────────────────────────────────


class TestTheBaselineCorpusStaysHonest:
    @pytest.fixture(scope="class")
    def corpus(self) -> dict:
        return json.loads(BASELINE.read_text())

    def test_it_is_labelled_with_what_it_measured(self, corpus: dict) -> None:
        """The MM-ALT gate is a WER advantage over THIS baseline. An unlabelled figure
        cannot say whether it beat int8 greedy or fp32 beam search."""
        assert corpus["label"] == "whisper-small int8 greedy"
        assert corpus["model"]["quantisation"] == "int8"
        assert corpus["model"]["decoding"] == "greedy"
        assert corpus["model"]["beams"] == 1

    def test_every_entry_declares_its_kind_and_platform(self, corpus: dict) -> None:
        """Losing either field is what would let a machine pin be read as a WER, or a
        cross-platform difference be read as a regression."""
        assert corpus["entries"]
        for entry in corpus["entries"]:
            assert entry["referenceKind"] in {k.value for k in wer_mod.ReferenceKind}
            assert entry["platform"], entry["id"]
            assert entry["language"], "language is required — the runner refuses without it"

    def test_no_entry_claims_ground_truth_it_does_not_have(self, corpus: dict) -> None:
        """The load-bearing assertion. This flips the day a human transcript lands, and
        flipping it should be a deliberate edit with the transcript attached — not
        something that happens because a field was copied from a neighbouring entry."""
        ground_truth = [
            e
            for e in corpus["entries"]
            if e["referenceKind"] == wer_mod.ReferenceKind.GROUND_TRUTH.value
        ]
        assert not ground_truth, (
            f"{[e['id'] for e in ground_truth]} claim ground_truth. This repo has no human "
            "transcripts; if one has genuinely been obtained, cite its source here and "
            "delete this assertion deliberately."
        )

    def test_the_pin_matches_its_own_recorded_text(self, corpus: dict) -> None:
        """Self-consistency: cueCount and characterCount must describe the text beside
        them, or a hand-edited pin passes while describing something else."""
        for entry in corpus["entries"]:
            expected = entry["expected"]
            assert len(expected["text"]) == expected["characterCount"], entry["id"]
            e = wer_mod.evaluate(
                reference=expected["text"],
                hypothesis=expected["text"],
                reference_kind=wer_mod.ReferenceKind(entry["referenceKind"]),
                platform=entry["platform"],
                reference_platform=entry["platform"],
            )
            assert e.counts.total == 0
            assert e.is_regression is False

    def test_the_loop_in_the_pin_is_preserved_deliberately(self, corpus: dict) -> None:
        """The pinned transcript contains a genuine decode loop, and that repetition is
        part of what is pinned. A future tidy-up would silently change what drifts get
        detected, so the caveat and the artifact are asserted together."""
        entry = next(e for e in corpus["entries"] if e["id"] == "music-clip-120s")
        assert entry["expected"]["quality"]["probableLoop"] is True
        assert entry["expected"]["text"].count("Bye!") >= 5
        assert "do not tidy it" in entry["caveat"].lower()
