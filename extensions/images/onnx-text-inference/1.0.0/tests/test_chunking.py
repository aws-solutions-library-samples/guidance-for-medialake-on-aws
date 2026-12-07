"""Windowing, stitching and sentence assembly.

These are the parts with no runtime symptom. A window that leaves a token uncovered, a
stitch that prefers an edge estimate, a sentence assembled from tokens instead of char
offsets — none of them raises, and each one moves sentence boundaries. Boundaries are
the clustering units downstream, so a moved boundary becomes a different speaker label
several nodes later, where nothing can attribute it back to here.

The 512-token limit these are built around was measured against the pinned export: 512
runs, 513 raises ``indices element out of data bounds`` from the position-embedding
Gather.
"""

from __future__ import annotations

import pytest
from chunking import (
    DEFAULT_STRIDE_TOKENS,
    MAX_SEQUENCE_TOKENS,
    ChunkingError,
    TokenWindow,
    plan_token_windows,
    sentences_from_boundaries,
    stitch_probabilities,
)


class TestTheWindowPlan:
    def test_the_limit_is_the_measured_one(self) -> None:
        """Not ``max_position_embeddings`` (514) — RoBERTa reserves two."""
        assert MAX_SEQUENCE_TOKENS == 512
        assert DEFAULT_STRIDE_TOKENS == 256

    @pytest.mark.parametrize("count", [1, 10, 511, 512])
    def test_a_sequence_within_the_limit_is_one_window(self, count: int) -> None:
        windows = plan_token_windows(count)
        assert len(windows) == 1
        assert (windows[0].start, windows[0].end) == (0, count)

    @pytest.mark.parametrize("count", [513, 662, 1000, 5000])
    def test_every_token_is_covered(self, count: int) -> None:
        """An uncovered token is a boundary the model never had a chance to predict."""
        covered = [False] * count
        for window in plan_token_windows(count):
            for i in range(window.start, window.end):
                covered[i] = True
        assert all(covered)

    @pytest.mark.parametrize("count", [513, 662, 1000, 5000])
    def test_no_window_exceeds_the_graphs_limit(self, count: int) -> None:
        """513 tokens does not merely degrade — the graph raises."""
        assert all(w.length <= MAX_SEQUENCE_TOKENS for w in plan_token_windows(count))

    def test_the_final_window_is_anchored_not_truncated(self) -> None:
        """A short trailing window has less context than every other, and the end of a
        transcript is where the closing sentence lives."""
        windows = plan_token_windows(662)
        assert windows[-1].end == 662
        assert windows[-1].length == MAX_SEQUENCE_TOKENS
        assert windows[-1].start == 662 - MAX_SEQUENCE_TOKENS

    def test_the_measured_662_token_case(self) -> None:
        """The length a 20x repetition of the sample transcript actually tokenises to."""
        windows = plan_token_windows(662)
        assert [(w.start, w.end) for w in windows] == [(0, 512), (150, 662)]

    def test_empty_is_no_windows(self) -> None:
        assert plan_token_windows(0) == []

    def test_a_stride_wider_than_the_window_is_refused(self) -> None:
        with pytest.raises(ChunkingError, match="no window covers"):
            plan_token_windows(2000, max_tokens=512, stride=513)

    @pytest.mark.parametrize(("max_tokens", "stride"), [(0, 1), (512, 0), (-1, 1)])
    def test_nonsense_geometry_is_refused(self, max_tokens: int, stride: int) -> None:
        with pytest.raises(ChunkingError, match="at least 1"):
            plan_token_windows(1000, max_tokens=max_tokens, stride=stride)


class TestTheStitch:
    def test_a_single_window_passes_through(self) -> None:
        windows = [TokenWindow(0, 0, 3)]
        assert stitch_probabilities([[0.1, 0.2, 0.3]], windows, 3) == [0.1, 0.2, 0.3]

    def test_the_best_contexted_estimate_wins(self) -> None:
        """Token 3 is the LAST token of window 0 (no right context) and the middle of
        window 1 (context both sides). The middle estimate must win — averaging would
        drag a good estimate toward a systematically worse one."""
        windows = [TokenWindow(0, 0, 4), TokenWindow(1, 2, 6)]
        stitched = stitch_probabilities([[0.0, 0.0, 0.0, 0.99], [0.0, 0.11, 0.0, 0.0]], windows, 6)
        assert stitched[3] == pytest.approx(0.11)

    def test_it_is_not_an_average(self) -> None:
        windows = [TokenWindow(0, 0, 4), TokenWindow(1, 2, 6)]
        stitched = stitch_probabilities([[0.0, 0.0, 0.5, 0.5], [0.9, 0.9, 0.0, 0.0]], windows, 6)
        assert stitched[2] in (0.5, 0.9)
        assert stitched[2] != pytest.approx(0.7)

    def test_a_tie_goes_to_the_earlier_window(self) -> None:
        """Deterministic, so a re-run splits identically. Unstable boundaries mean
        unstable speaker labels."""
        windows = [TokenWindow(0, 0, 3), TokenWindow(1, 0, 3)]
        stitched = stitch_probabilities([[0.1, 0.2, 0.3], [0.7, 0.8, 0.9]], windows, 3)
        assert stitched == [0.1, 0.2, 0.3]

    def test_it_is_order_independent(self) -> None:
        windows = [TokenWindow(0, 0, 4), TokenWindow(1, 2, 6)]
        rows = [[0.0, 0.0, 0.0, 0.99], [0.0, 0.11, 0.0, 0.0]]
        forward = stitch_probabilities(rows, windows, 6)
        # Same pairing, presented in the other order.
        backward = stitch_probabilities(rows[::-1], windows[::-1], 6)
        assert forward == backward

    def test_a_row_of_the_wrong_length_is_refused(self) -> None:
        """The windows and the model output disagreeing would shift every boundary after
        the discrepancy."""
        with pytest.raises(ChunkingError, match="covers 4 tokens but produced 3"):
            stitch_probabilities([[0.1, 0.2, 0.3]], [TokenWindow(0, 0, 4)], 4)

    def test_a_row_count_mismatch_is_refused(self) -> None:
        with pytest.raises(ChunkingError, match="1 probability rows for 2 windows"):
            stitch_probabilities([[0.1]], [TokenWindow(0, 0, 1), TokenWindow(1, 0, 1)], 1)

    def test_an_uncovered_token_is_refused(self) -> None:
        with pytest.raises(ChunkingError, match="received no probability"):
            stitch_probabilities([[0.1, 0.2]], [TokenWindow(0, 0, 2)], 5)

    def test_the_real_two_window_geometry_covers_everything(self) -> None:
        windows = plan_token_windows(662)
        rows = [[0.5] * w.length for w in windows]
        assert len(stitch_probabilities(rows, windows, 662)) == 662


class TestSentenceAssembly:
    #: "ab cd ef" with one token per word.
    TEXT = "ab cd ef"
    OFFSETS = [(0, 0), (0, 2), (3, 5), (6, 8), (0, 0)]  # <s>, ab, cd, ef, </s>

    def test_it_cuts_after_a_token_over_the_threshold(self) -> None:
        spans = sentences_from_boundaries(
            self.TEXT, self.OFFSETS, [0.0, 0.9, 0.0, 0.9, 0.0], threshold=0.5
        )
        assert [(s.start, s.end, s.text) for s in spans] == [
            (0, 2, "ab"),
            (3, 8, "cd ef"),
        ]

    def test_spans_index_the_original_text_exactly(self) -> None:
        """Reconstructing text from tokens has to undo the metaspace marker and guess
        where whitespace was, and it corrupts any text whose normalisation was not the
        identity. Char spans cannot."""
        spans = sentences_from_boundaries(
            self.TEXT, self.OFFSETS, [0.0, 0.9, 0.0, 0.0, 0.0], threshold=0.5
        )
        assert all(s.text == self.TEXT[s.start : s.end].strip() for s in spans)

    def test_the_tail_is_emitted_without_a_closing_boundary(self) -> None:
        """ASR output routinely ends mid-thought. Dropping the tail loses real
        transcript text, which is the one failure here that loses data."""
        spans = sentences_from_boundaries(
            self.TEXT, self.OFFSETS, [0.0, 0.0, 0.0, 0.0, 0.0], threshold=0.5
        )
        assert len(spans) == 1
        assert spans[0].text == "ab cd ef"

    def test_specials_with_empty_spans_are_skipped(self) -> None:
        """``<s>`` and ``</s>`` report ``(0, 0)``; treated as tokens they would emit
        zero-length sentences."""
        spans = sentences_from_boundaries(
            self.TEXT, self.OFFSETS, [0.9, 0.9, 0.0, 0.0, 0.9], threshold=0.5
        )
        assert all(s.end > s.start for s in spans)
        assert [s.text for s in spans] == ["ab", "cd ef"]

    def test_indices_are_sequential(self) -> None:
        spans = sentences_from_boundaries(
            self.TEXT, self.OFFSETS, [0.0, 0.9, 0.9, 0.9, 0.0], threshold=0.5
        )
        assert [s.index for s in spans] == list(range(len(spans)))

    def test_spans_do_not_overlap_and_are_ordered(self) -> None:
        spans = sentences_from_boundaries(
            self.TEXT, self.OFFSETS, [0.0, 0.9, 0.9, 0.9, 0.0], threshold=0.5
        )
        assert all(a.end <= b.start for a, b in zip(spans, spans[1:], strict=False))

    def test_the_threshold_is_exclusive(self) -> None:
        """A probability exactly at the threshold does not cut — so the documented
        default behaves identically whichever side rounding lands on."""
        assert (
            len(
                sentences_from_boundaries(
                    self.TEXT, self.OFFSETS, [0.0, 0.5, 0.0, 0.0, 0.0], threshold=0.5
                )
            )
            == 1
        )

    def test_whitespace_only_content_is_not_a_sentence(self) -> None:
        spans = sentences_from_boundaries(
            "  ", [(0, 0), (0, 2), (0, 0)], [0.0, 0.9, 0.0], threshold=0.5
        )
        assert spans == []

    def test_a_length_mismatch_is_refused(self) -> None:
        with pytest.raises(ChunkingError, match="offsets against"):
            sentences_from_boundaries(self.TEXT, self.OFFSETS, [0.1, 0.2])
