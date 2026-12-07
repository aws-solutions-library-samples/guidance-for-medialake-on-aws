"""The two transcript documents disagree about ``word_id_range``, deliberately and measurably.

This exists because three docstrings asserted the opposite for as long as the field has
existed — ``split-sentences/1.0.0/src/sentences.py`` and both copies of
``build-diarization-output/*/src/transcript.py`` all claimed our half-open ``[first, last + 1)``
"matches the reference artefact". It does not. m2cv6 uses inclusive ``[first, last]``.

Nothing in the repository reads the field, so nothing failed. What the wrong claim DID cost was
a measurement: a review script read both documents with one convention, silently dropped each
m2cv6 sentence's last word, and reported a "+0.370 s sentence-end overhang" that does not
exist. A whole plan was written on top of it. That is the failure mode these tests guard —
not a crash, a confident wrong number.

The tests assert against the CHECKED-IN m2cv6 artefacts rather than synthetic fixtures, because
synthetic ranges are the reason the node's own tests could not catch this: a fixture like
``(i * 5, i * 5 + 5)`` satisfies either reading.

"""

from __future__ import annotations

import json
import pathlib
import re

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[3]
_REFERENCE = _REPO / "backend/tests/diarization/fixtures/m2c-v6-reference/parity-run"

_M2CV6 = ("m2cv6_transcript.json", "m2cv6_transcript_16k.json")
_NATIVE = ("native_transcript.json",)


def _load(name: str) -> dict:
    path = _REFERENCE / name
    if not path.is_file():
        pytest.skip(f"reference artefact {name} is not checked in at {path}")
    return json.loads(path.read_text())


def _sentences(doc: dict) -> list[dict]:
    return [s for s in doc["sentences"] if isinstance(s.get("word_id_range"), list)]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _seam_shape(sentences: list[dict]) -> tuple[int, int]:
    """``(sharing, abutting)`` — the structural signature of the two conventions."""
    sharing = abutting = 0
    for previous, current in zip(sentences, sentences[1:], strict=False):
        if current["word_id_range"][0] == previous["word_id_range"][1]:
            sharing += 1
        elif current["word_id_range"][0] == previous["word_id_range"][1] + 1:
            abutting += 1
    return sharing, abutting


class TestTheReferenceArtefactIsInclusive:
    """The claim the three docstrings got wrong."""

    @pytest.mark.parametrize("name", _M2CV6)
    def test_every_seam_abuts_rather_than_sharing_an_index(self, name):
        sentences = _sentences(_load(name))
        sharing, abutting = _seam_shape(sentences)

        assert abutting == len(sentences) - 1
        assert sharing == 0

    @pytest.mark.parametrize("name", _M2CV6)
    def test_a_sentence_end_equals_its_LAST_word_read_inclusively(self, name):
        """The timing semantics are consistently inclusive, which is what makes reading the
        range as half-open so damaging: it lands on the second-to-last word, and the gap to the
        real last word is a plausible-looking number that means nothing."""
        doc = _load(name)
        by_id = {w["id"]: w for w in doc["words"]}

        for sentence in _sentences(doc):
            last = sentence["word_id_range"][1]
            assert by_id[last]["end"] == pytest.approx(sentence["end"]), sentence["id"]

    @pytest.mark.parametrize("name", _M2CV6)
    def test_reading_it_as_half_open_would_land_on_the_wrong_word(self, name):
        """The specific mis-measurement, pinned so it cannot be made again silently.

        Not quite 100%, and the exception is informative: ``_16k`` sentence 12 has ids 99 and
        100 both holding the word "Oh." at *identical* start, end and probability — an m2cv6 ASR
        repetition, the same artefact as its "got We that, We that, all right." sentence. Where
        two adjacent words are duplicates, both readings coincide by accident.

        So the guard is "essentially every sentence", with the duplicate-word cases named rather
        than the threshold fudged.
        """
        doc = _load(name)
        by_id = {w["id"]: w for w in doc["words"]}
        sentences = _sentences(doc)

        wrong = duplicated = 0
        for sentence in sentences:
            last = sentence["word_id_range"][1]
            penultimate = last - 1
            if by_id[penultimate]["end"] != pytest.approx(sentence["end"]):
                wrong += 1
            elif by_id[penultimate]["word"] == by_id[last]["word"]:
                duplicated += 1

        assert wrong + duplicated == len(sentences)
        assert wrong >= len(sentences) - 1


class TestOurArtefactIsHalfOpenAndSelfConsistent:
    @pytest.mark.parametrize("name", _NATIVE)
    def test_every_seam_shares_an_index(self, name):
        sentences = _sentences(_load(name))
        sharing, abutting = _seam_shape(sentences)

        assert sharing == len(sentences) - 1
        assert abutting == 0

    @pytest.mark.parametrize("name", _NATIVE)
    def test_the_range_reconstructs_the_sentence_text_exactly(self, name):
        """This is why half-open is kept rather than switched to the reference's convention:
        ours round-trips, theirs does not (see the next test)."""
        doc = _load(name)
        by_id = {w["id"]: w for w in doc["words"]}

        for sentence in _sentences(doc):
            low, high = sentence["word_id_range"]
            words = [by_id[i]["word"] for i in range(low, high) if i in by_id]
            assert _norm(" ".join(words)) == _norm(sentence["text"]), sentence["id"]


class TestWhyTheReferenceConventionWasNotAdopted:
    """Artefact compatibility was the argument for switching. It does not survive measurement."""

    @pytest.mark.parametrize("name", _M2CV6)
    def test_the_references_own_range_does_not_round_trip_its_text(self, name):
        doc = _load(name)
        by_id = {w["id"]: w for w in doc["words"]}
        sentences = _sentences(doc)

        failures = []
        for sentence in sentences:
            low, high = sentence["word_id_range"]
            words = [by_id[i]["word"] for i in range(low, high + 1) if i in by_id]
            if _norm(" ".join(words)) != _norm(sentence["text"]):
                failures.append(sentence["id"])

        # Not zero, and not everything either — a handful of real off-by-ones in m2cv6's own
        # field, typically pulling in the next sentence's first word. Adopting the convention
        # for compatibility would mean adopting this.
        assert failures, "if the reference became self-consistent, revisit keeping half-open"
        assert len(failures) < len(sentences)
