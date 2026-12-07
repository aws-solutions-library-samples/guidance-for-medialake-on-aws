"""Joining words and mapping character spans back to times.

Every failure here is silent. A join that differs by one space shifts every offset SaT
returns, so each sentence starts one word late and the transcript still looks well formed.
A containment test instead of an overlap test drops the first word of any sentence SaT cut
mid-token. An interpolated time looks plausible and is wrong wherever the speech rate
varies. So these assert the arithmetic, not the shape.
"""

from __future__ import annotations

import pytest
from sentences import (
    JOIN,
    join_words,
    map_span_to_words,
    sentence_confidence,
    sentences_with_times,
    text_digest,
)


def _words(*tokens: str) -> list[dict[str, object]]:
    """One word per second, so a time reads directly as an index."""
    return [{"word": t, "start": float(i), "end": float(i) + 0.9} for i, t in enumerate(tokens)]


class TestJoinWords:
    def test_it_is_a_single_space_join(self) -> None:
        text, _ = join_words(_words("Live", "from", "Washington"))
        assert text == "Live from Washington"
        assert JOIN == " "

    def test_char_spans_index_the_joined_text_exactly(self) -> None:
        text, words = join_words(_words("Live", "from", "Washington"))
        for w in words:
            assert text[w.char_start : w.char_end] == w.text

    def test_the_first_word_starts_at_zero(self) -> None:
        _, words = join_words(_words("Live", "from"))
        assert words[0].char_start == 0

    def test_separators_are_counted_between_words_only(self) -> None:
        _, words = join_words(_words("ab", "cd"))
        assert (words[0].char_start, words[0].char_end) == (0, 2)
        assert (words[1].char_start, words[1].char_end) == (3, 5)

    def test_it_accepts_text_as_well_as_word(self) -> None:
        text, _ = join_words([{"text": "hi", "start": 0.0, "end": 1.0}])
        assert text == "hi"

    def test_tokens_are_stripped(self) -> None:
        """Whisper emits leading spaces on word tokens. Joining them unstripped would
        double every separator and shift every offset."""
        text, words = join_words(
            [
                {"word": " Live", "start": 0.0, "end": 1.0},
                {"word": " from", "start": 1.0, "end": 2.0},
            ]
        )
        assert text == "Live from"
        assert words[1].char_start == 5

    def test_an_empty_token_is_skipped_not_joined(self) -> None:
        """An empty token would contribute a separator and shift every later offset."""
        text, words = join_words(
            [
                {"word": "a", "start": 0.0, "end": 1.0},
                {"word": "   ", "start": 1.0, "end": 2.0},
                {"word": "b", "start": 2.0, "end": 3.0},
            ]
        )
        assert text == "a b"
        assert [w.text for w in words] == ["a", "b"]

    def test_the_original_index_is_preserved_across_a_skip(self) -> None:
        """word_id_range refers to the ASR list, not the filtered one."""
        _, words = join_words(
            [
                {"word": "a", "start": 0.0, "end": 1.0},
                {"word": "", "start": 1.0, "end": 2.0},
                {"word": "b", "start": 2.0, "end": 3.0},
            ]
        )
        assert [w.index for w in words] == [0, 2]

    def test_no_words_is_empty(self) -> None:
        assert join_words([]) == ("", [])

    def test_a_malformed_row_is_named(self) -> None:
        with pytest.raises(ValueError, match=r"words\[1\] is not an object"):
            join_words([{"word": "a", "start": 0.0, "end": 1.0}, "nope"])

    def test_a_word_without_times_is_refused(self) -> None:
        """Defaulting to zero would drag a sentence's start to the top of the asset."""
        with pytest.raises(ValueError, match=r"words\[0\] needs numeric"):
            join_words([{"word": "a"}])


class TestTextDigest:
    def test_it_is_stable(self) -> None:
        assert text_digest("abc") == text_digest("abc")

    def test_it_distinguishes_a_single_space(self) -> None:
        """The whole point: this is what catches a join that differs by one separator."""
        assert text_digest("a b") != text_digest("a  b")

    def test_it_is_sixty_four_hex_characters(self) -> None:
        digest = text_digest("abc")
        assert len(digest) == 64
        assert all(c in "0123456789abcdef" for c in digest)


class TestMapSpanToWords:
    def test_it_covers_the_words_inside_a_span(self) -> None:
        _, words = join_words(_words("aa", "bb", "cc"))
        assert [w.text for w in map_span_to_words(words, 0, 5)] == ["aa", "bb"]

    def test_a_word_the_boundary_lands_inside_is_covered(self) -> None:
        """Overlap, not containment. SaT cuts mid-token, and containment would drop the
        first word of such a sentence — moving its start to the second, silently."""
        _, words = join_words(_words("hello", "world"))
        assert [w.text for w in map_span_to_words(words, 2, 8)] == ["hello", "world"]

    def test_a_span_covering_nothing_is_empty(self) -> None:
        _, words = join_words(_words("aa"))
        assert map_span_to_words(words, 50, 60) == []

    def test_a_zero_width_span_covers_nothing(self) -> None:
        _, words = join_words(_words("aa", "bb"))
        assert map_span_to_words(words, 3, 3) == []

    def test_the_separator_belongs_to_no_word(self) -> None:
        _, words = join_words(_words("aa", "bb"))
        assert map_span_to_words(words, 2, 3) == []


class TestSentencesWithTimes:
    def _fixture(self):
        # "Live from Washington this is the BBC", one word per second.
        return join_words(_words("Live", "from", "Washington", "this", "is", "the", "BBC"))

    def test_times_come_from_the_first_and_last_covered_word(self) -> None:
        text, words = self._fixture()
        cut = text.index("this")
        timed, untimed = sentences_with_times(
            [
                {"start": 0, "end": cut - 1, "text": "Live from Washington"},
                {"start": cut, "end": len(text), "text": "this is the BBC"},
            ],
            words,
        )
        assert untimed == []
        assert (timed[0]["start"], timed[0]["end"]) == (0.0, 2.9)
        assert (timed[1]["start"], timed[1]["end"]) == (3.0, 6.9)

    def test_it_does_not_interpolate(self) -> None:
        """A time scaled from a character offset looks plausible and is wrong wherever the
        speech rate varies. Here word 3 starts at 3.0 regardless of where it sits in the
        string."""
        text, words = self._fixture()
        cut = text.index("this")
        timed, _ = sentences_with_times([{"start": cut, "end": len(text)}], words)
        assert timed[0]["start"] == 3.0

    def test_word_id_range_is_half_open_over_the_asr_indices(self) -> None:
        text, words = self._fixture()
        timed, _ = sentences_with_times([{"start": 0, "end": text.index("this") - 1}], words)
        assert timed[0]["word_id_range"] == [0, 3]

    def test_the_range_reconstructs_the_sentences_own_text(self) -> None:
        """The assertion the convention actually needs, and the one that was missing.

        Pinning ``[0, 3]`` says the arithmetic is half-open; it does not say the range SELECTS
        the right words. The docstring claimed the shape matched m2cv6's and was wrong for two
        years' worth of documents, and no test could have noticed — a synthetic ``(i*5, i*5+5)``
        range is consistent with either reading.

        Measured on the checked-in artefacts, this reconstruction passes 22 of 22 native
        sentences and only 10 of 12 and 17 of 21 m2cv6 ones, which is why half-open is kept
        rather than switched to m2cv6's inclusive convention.
        """
        text, words = self._fixture()
        cut = text.index("this")
        timed, _ = sentences_with_times(
            [
                {"start": 0, "end": cut - 1, "text": "Live from Washington"},
                {"start": cut, "end": len(text), "text": "this is the BBC"},
            ],
            words,
        )

        for sentence in timed:
            low, high = sentence["word_id_range"]
            selected = " ".join(words[i].text for i in range(low, high))
            assert selected == sentence["text"], sentence

    def test_consecutive_ranges_share_exactly_one_index(self) -> None:
        """The structural signature of half-open, and what distinguishes our documents from
        m2cv6's at a glance: ours share the seam index, theirs abut. On the checked-in pair all
        244 of our seams share and all 214 of theirs abut, with no exceptions either way — so a
        consumer can detect the convention instead of assuming it."""
        text, words = self._fixture()
        cut = text.index("this")
        timed, _ = sentences_with_times(
            [{"start": 0, "end": cut - 1}, {"start": cut, "end": len(text)}], words
        )

        first, second = timed[0]["word_id_range"], timed[1]["word_id_range"]
        assert first[1] == second[0]

    def test_the_range_covers_every_word_with_no_gap_between_sentences(self) -> None:
        """A consumer concatenating all the ranges must get the word list back exactly — no
        word dropped at a seam, none counted twice."""
        text, words = self._fixture()
        cut = text.index("this")
        timed, _ = sentences_with_times(
            [{"start": 0, "end": cut - 1}, {"start": cut, "end": len(text)}], words
        )

        covered: list[int] = []
        for sentence in timed:
            low, high = sentence["word_id_range"]
            covered.extend(range(low, high))
        assert covered == list(range(len(words)))


class TestABoundaryInsideAWordBelongsToOneSentenceOnly:
    """SaT cuts at a subword token's `char_end`, which can land inside a word.

    `map_span_to_words` is generous on purpose — containment would drop a word a boundary lands
    inside — but applying that generosity to BOTH sides handed the same word to two sentences.
    Everything that broke was silent: sentence N+1 starting before sentence N ended, the word's
    probability entering two confidence means, and its index appearing in two `word_id_range`
    pairs. Absent from all three real programmes measured (0 of 212 sentences), so this is a net
    rather than a behaviour change — but `DEFAULT_THRESHOLD = 0.025` makes mid-word cuts likelier,
    and the m2cv6 reference artefacts do contain overlapping sentence pairs.
    """

    def _fixture(self):
        return join_words(_words("Live", "from", "Washington", "this", "is", "the", "BBC"))

    def _cut_inside(self, text: str) -> int:
        """A character offset strictly inside "Washington"."""
        return text.index("Washington") + 4

    def test_the_shared_word_goes_to_the_span_covering_more_of_it(self) -> None:
        text, words = self._fixture()
        cut = self._cut_inside(text)

        timed, _ = sentences_with_times(
            [{"start": 0, "end": cut}, {"start": cut, "end": len(text)}], words
        )

        first, second = timed[0]["word_id_range"], timed[1]["word_id_range"]
        # "Washington" is word 2. Only 4 of its 10 characters fall in the first span, so it
        # belongs to the second — and appears in exactly one range.
        assert first[1] == second[0]
        assert list(range(first[0], first[1])) == [0, 1]
        assert second[0] == 2

    def test_the_sentences_do_not_overlap_in_time(self) -> None:
        text, words = self._fixture()
        cut = self._cut_inside(text)

        timed, _ = sentences_with_times(
            [{"start": 0, "end": cut}, {"start": cut, "end": len(text)}], words
        )

        assert timed[1]["start"] >= timed[0]["end"]

    def test_no_word_is_counted_twice_and_none_is_dropped(self) -> None:
        text, words = self._fixture()
        cut = self._cut_inside(text)

        timed, _ = sentences_with_times(
            [{"start": 0, "end": cut}, {"start": cut, "end": len(text)}], words
        )

        covered: list[int] = []
        for sentence in timed:
            low, high = sentence["word_id_range"]
            covered.extend(range(low, high))
        assert covered == list(range(len(words)))

    def test_a_tie_goes_to_the_earlier_span(self) -> None:
        """Deterministic, and the continuation reading: a word split evenly stays with the
        sentence it started in."""
        text, words = self._fixture()
        target = next(w for w in words if w.text == "Washington")
        cut = target.char_start + (target.char_end - target.char_start) // 2

        timed, _ = sentences_with_times(
            [{"start": 0, "end": cut}, {"start": cut, "end": len(text)}], words
        )

        assert timed[0]["word_id_range"][1] == 3, "'Washington' (word 2) stays with the first"

    def test_ids_are_sequential_over_the_TIMED_sentences(self) -> None:
        _, words = self._fixture()
        timed, _ = sentences_with_times(
            [
                {"start": 0, "end": 4},
                {"start": 900, "end": 999},  # covers nothing
                {"start": 5, "end": 9},
            ],
            words,
        )
        assert [s["id"] for s in timed] == [0, 1]

    def test_a_span_covering_no_word_is_reported_not_dropped(self) -> None:
        """A guess would misplace the sentence; a drop would lose transcript text."""
        _, words = self._fixture()
        timed, untimed = sentences_with_times([{"start": 900, "end": 999, "text": "orphan"}], words)
        assert timed == []
        assert untimed[0]["text"] == "orphan"
        assert "no ASR word overlaps" in untimed[0]["reason"]

    def test_the_character_span_rides_along(self) -> None:
        _, words = self._fixture()
        timed, _ = sentences_with_times([{"start": 0, "end": 4}], words)
        assert (timed[0]["char_start"], timed[0]["char_end"]) == (0, 4)

    def test_a_malformed_span_is_named(self) -> None:
        _, words = self._fixture()
        with pytest.raises(ValueError, match=r"sentences\[0\] is not an object"):
            sentences_with_times(["nope"], words)

    def test_non_integer_offsets_are_refused(self) -> None:
        _, words = self._fixture()
        with pytest.raises(ValueError, match="integer character offsets"):
            sentences_with_times([{"start": "a", "end": 4}], words)

    def test_no_spans_is_empty(self) -> None:
        _, words = self._fixture()
        assert sentences_with_times([], words) == ([], [])


class TestSentenceConfidence:
    """m2cv6's rule: the mean of the sentence's word probabilities.

    Every sentence this pipeline emitted carried 0.0 before this existed, against m2cv6's
    0.987 on the same audio — not lost in transit, never computed.
    """

    @staticmethod
    def _scored(*pairs: tuple[str, float | None]) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        for index, (token, probability) in enumerate(pairs):
            row: dict[str, object] = {
                "word": token,
                "start": float(index),
                "end": float(index) + 0.9,
            }
            if probability is not None:
                row["probability"] = probability
            rows.append(row)
        return rows

    def test_it_is_the_plain_mean_rounded_to_three(self) -> None:
        _, words = join_words(self._scored(("Live", 0.9), ("from", 0.8), ("DC", 0.7)))
        assert sentence_confidence(words) == 0.8

    def test_a_word_with_no_probability_is_excluded_not_counted_as_zero(self) -> None:
        """Counting it would make a sentence look badly decoded in proportion to how many
        of its words the aligner declined to score — the opposite of the truth."""
        _, words = join_words(self._scored(("Live", 0.9), ("from", None), ("DC", 0.7)))
        assert sentence_confidence(words) == 0.8

    def test_a_sentence_nothing_scored_is_zero(self) -> None:
        _, words = join_words(self._scored(("Live", None), ("from", None)))
        assert sentence_confidence(words) == 0.0

    def test_no_words_is_zero_rather_than_a_division(self) -> None:
        assert sentence_confidence([]) == 0.0

    def test_a_probability_outside_zero_to_one_is_ignored(self) -> None:
        _, words = join_words(self._scored(("Live", 1.4), ("from", 0.6), ("DC", -0.2)))
        assert sentence_confidence(words) == 0.6

    def test_a_boolean_is_not_a_probability(self) -> None:
        """`True` is an int in Python and would silently become 1.0."""
        rows = self._scored(("Live", 0.5))
        rows[0]["probability"] = True
        _, words = join_words(rows)
        assert words[0].probability is None

    def test_every_timed_sentence_carries_its_own_confidence(self) -> None:
        text, words = join_words(
            self._scored(("Live", 0.9), ("from", 0.9), ("DC.", 0.9), ("Next", 0.3), ("up.", 0.5))
        )
        first = text.index("Next")
        timed, untimed = sentences_with_times(
            [
                {"start": 0, "end": first, "text": "Live from DC."},
                {"start": first, "end": len(text), "text": "Next up."},
            ],
            words,
        )
        assert untimed == []
        assert [s["confidence"] for s in timed] == [0.9, 0.4]
