"""Interval arithmetic for exclude_overlap.

Exhaustive on purpose. This is pure arithmetic whose errors are invisible downstream: a
voiceprint built over another speaker's words is still 256 finite numbers, it simply sits
between two people in cosine space, and the clustering then merges two speakers or splits
one. Nothing raises and nothing in the output says why.

The cases below are the shapes an overlap timeline actually takes against a sentence:
before it, after it, inside it, straddling either edge, covering it entirely, and
several at once — including abutting ones, which is why the timeline is merged first.
"""

from __future__ import annotations

import pytest
from spans import EPSILON, merge_intervals, subtract_intervals, total_duration


class TestMergeIntervals:
    def test_it_sorts(self) -> None:
        assert merge_intervals([(5.0, 6.0), (1.0, 2.0)]) == [(1.0, 2.0), (5.0, 6.0)]

    def test_it_coalesces_overlapping(self) -> None:
        assert merge_intervals([(1.0, 3.0), (2.0, 4.0)]) == [(1.0, 4.0)]

    def test_it_coalesces_abutting(self) -> None:
        """Two overlap regions that touch would otherwise be subtracted separately and
        leave a zero-width fragment between them, which reads as a real span."""
        assert merge_intervals([(1.0, 2.0), (2.0, 3.0)]) == [(1.0, 3.0)]

    def test_it_absorbs_a_contained_interval(self) -> None:
        assert merge_intervals([(1.0, 9.0), (3.0, 4.0)]) == [(1.0, 9.0)]

    def test_it_drops_zero_and_negative_width(self) -> None:
        assert merge_intervals([(1.0, 1.0), (3.0, 2.0)]) == []

    def test_empty_is_empty(self) -> None:
        assert merge_intervals([]) == []

    def test_it_accepts_lists_as_well_as_tuples(self) -> None:
        """The overlap timeline arrives as JSON, so its intervals are lists."""
        assert merge_intervals([[1.0, 2.0]]) == [(1.0, 2.0)]


class TestSubtractIntervals:
    def test_nothing_to_remove_returns_the_whole_span(self) -> None:
        assert subtract_intervals(0.0, 5.0, []) == [(0.0, 5.0)]

    def test_an_overlap_entirely_before_is_ignored(self) -> None:
        assert subtract_intervals(4.0, 6.0, [(0.0, 1.0)]) == [(4.0, 6.0)]

    def test_an_overlap_entirely_after_is_ignored(self) -> None:
        assert subtract_intervals(0.0, 2.0, [(8.0, 9.0)]) == [(0.0, 2.0)]

    def test_an_overlap_in_the_middle_splits_it(self) -> None:
        """The case that matters: a one-second interjection inside a five-second
        sentence. Measured, excluding it moves the voiceprint an order of magnitude
        closer to a clean reference of the same voice."""
        assert subtract_intervals(0.0, 5.0, [(2.0, 3.0)]) == [(0.0, 2.0), (3.0, 5.0)]

    def test_an_overlap_straddling_the_start_trims_it(self) -> None:
        assert subtract_intervals(2.0, 6.0, [(1.0, 3.0)]) == [(3.0, 6.0)]

    def test_an_overlap_straddling_the_end_trims_it(self) -> None:
        assert subtract_intervals(2.0, 6.0, [(5.0, 9.0)]) == [(2.0, 5.0)]

    def test_full_coverage_yields_nothing(self) -> None:
        """An utterance entirely inside an overlap. Empty is the honest answer — the
        caller labels it rather than papering over it, because the utterance still
        carries transcript text but has no clean audio to characterise a speaker from."""
        assert subtract_intervals(2.0, 4.0, [(1.0, 9.0)]) == []

    def test_exact_coverage_yields_nothing(self) -> None:
        assert subtract_intervals(2.0, 4.0, [(2.0, 4.0)]) == []

    def test_several_overlaps_leave_several_spans(self) -> None:
        assert subtract_intervals(0.0, 10.0, [(2.0, 3.0), (6.0, 7.0)]) == [
            (0.0, 2.0),
            (3.0, 6.0),
            (7.0, 10.0),
        ]

    def test_unsorted_overlaps_are_handled(self) -> None:
        assert subtract_intervals(0.0, 10.0, [(6.0, 7.0), (2.0, 3.0)]) == [
            (0.0, 2.0),
            (3.0, 6.0),
            (7.0, 10.0),
        ]

    def test_abutting_overlaps_do_not_leave_a_sliver(self) -> None:
        assert subtract_intervals(0.0, 6.0, [(1.0, 2.0), (2.0, 3.0)]) == [
            (0.0, 1.0),
            (3.0, 6.0),
        ]

    def test_a_sliver_narrower_than_epsilon_is_not_a_span(self) -> None:
        """Frame boundaries are multiples of 0.016875 s and round-trip through JSON, so
        an exact equality test would occasionally emit a zero-width span."""
        assert subtract_intervals(0.0, 5.0, [(EPSILON / 2, 5.0)]) == []

    def test_a_zero_width_utterance_yields_nothing(self) -> None:
        assert subtract_intervals(3.0, 3.0, []) == []

    def test_an_inverted_utterance_yields_nothing(self) -> None:
        assert subtract_intervals(5.0, 3.0, []) == []

    def test_spans_are_ordered_and_disjoint(self) -> None:
        spans = subtract_intervals(0.0, 20.0, [(1.0, 2.0), (5.0, 6.0), (11.0, 13.0)])
        assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:], strict=False))
        assert all(end > start for start, end in spans)

    def test_every_span_stays_inside_the_utterance(self) -> None:
        """An overlap wider than the utterance must not extend it."""
        spans = subtract_intervals(4.0, 6.0, [(0.0, 4.5)])
        assert all(start >= 4.0 and end <= 6.0 for start, end in spans)


class TestTotalDuration:
    def test_it_sums_the_retained_parts(self) -> None:
        assert total_duration([(0.0, 2.0), (3.0, 5.0)]) == pytest.approx(4.0)

    def test_it_is_not_the_wall_clock_span(self) -> None:
        """The whole point. A four-second sentence with three and a half seconds
        overlapped has half a second of usable voice, and treating it as four is how a
        voiceprint of two people gets built and believed."""
        spans = subtract_intervals(0.0, 4.0, [(0.25, 3.75)])
        assert total_duration(spans) == pytest.approx(0.5)
        assert total_duration(spans) < 4.0

    def test_empty_is_zero(self) -> None:
        assert total_duration([]) == 0.0

    def test_it_never_goes_negative(self) -> None:
        assert total_duration([(5.0, 3.0)]) == 0.0
