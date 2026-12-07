"""Region coercion and decode-window planning.

The pure half of the node, and the part whose defaults are load-bearing: each one was
measured on a live clip and two of them were changed and changed back. The docstrings carry
the numbers so a future reader does not repeat the experiment.
"""

from __future__ import annotations

import pytest
import windows as w


class TestRegionsAreSecondsAndOnlySeconds:
    """The contract this node exists to state rather than infer.

    The lyrics node it replaced accepted both milliseconds and seconds and guessed which
    from the shape, then gated the window widening on that guess. Either way round is a
    silent, plausible-looking wrong answer: a music span widened transcribes speech either
    side of a song, and a speech turn left alone hands the decoder a 0.5 s fragment.
    """

    def test_seconds_become_milliseconds(self):
        assert w.coerce_regions([{"start": 1.839375, "end": 13.9725}]) == [
            {"startMs": 1839, "endMs": 13973}
        ]

    def test_the_start_floors_and_the_end_ceils(self):
        """A region is a crop. Rounding both to nearest loses up to half a millisecond at
        each edge — 13.9725 s rounds to 13972 and clips the end of the last word — and
        widening by under a millisecond cannot drop speech."""
        out = w.coerce_regions([{"start": 1.8399, "end": 13.9721}])

        assert out == [{"startMs": 1839, "endMs": 13973}]

    def test_a_millisecond_region_is_refused_not_guessed(self):
        with pytest.raises(w.RegionError, match="no 'start' in seconds"):
            w.coerce_regions([{"startMs": 1839, "endMs": 13973}])

    def test_the_refusal_explains_why_defaulting_would_be_worse(self):
        """A region coercing to {startMs: 0, endMs: 0} does not mean 'unknown', it means THE
        WHOLE FILE — so a list in the wrong unit became a request to transcribe the entire
        asset once per region, reported as success. That happened."""
        with pytest.raises(w.RegionError, match="whole file"):
            w.coerce_regions([{"begin": 1.0}])

    def test_a_missing_end_is_open_ended_not_an_error(self):
        assert w.coerce_regions([{"start": 5.0}]) == [{"startMs": 5000, "endMs": 0}]

    def test_none_and_empty_are_no_regions(self):
        assert w.coerce_regions(None) == []
        assert w.coerce_regions([]) == []

    def test_a_non_list_is_refused(self):
        with pytest.raises(w.RegionError, match="must be a list"):
            w.coerce_regions({"start": 1.0})

    def test_a_negative_start_is_refused(self):
        with pytest.raises(w.RegionError, match="before zero"):
            w.coerce_regions([{"start": -1.0, "end": 2.0}])

    def test_an_inverted_region_is_refused(self):
        with pytest.raises(w.RegionError, match="at or before its start"):
            w.coerce_regions([{"start": 5.0, "end": 4.0}])

    def test_a_non_numeric_time_is_refused(self):
        with pytest.raises(w.RegionError, match="non-numeric"):
            w.coerce_regions([{"start": "soon", "end": 2.0}])


class TestWindowsAreBigEnoughToDecode:
    #: The eight regions ``diarize-segment`` produced on the live 65 s clip, copied from a
    #: real execution's resolved-config rather than from the segmenter's speech groups. The
    #: two differ — a group is 33.379–35.280 where the region is 33.379–34.341.
    LIVE = [
        {"start": 1.839375, "end": 13.9725},
        {"start": 16.605, "end": 28.940625},
        {"start": 33.37875, "end": 34.340625},
        {"start": 36.585, "end": 38.120625},
        {"start": 44.2125, "end": 44.938125},
        {"start": 46.591875, "end": 53.679375},
        {"start": 55.0125, "end": 56.784375},
        {"start": 58.708125, "end": 59.484375},
    ]

    def _plan(self, regions, **kwargs):
        options = {"merge_gap_ms": 2000, "min_window_ms": 5000, "pad_ms": 500}
        options.update(kwargs)
        return w.plan_windows(w.coerce_regions(regions), **options)

    def test_the_live_regions_become_five_windows(self):
        out = self._plan(self.LIVE)

        assert len(out) == 5
        assert min(x["endMs"] - x["startMs"] for x in out) >= 5000

    def test_no_window_is_ever_below_the_floor(self):
        out = self._plan([{"start": 10.0, "end": 10.4}])

        assert out[0]["endMs"] - out[0]["startMs"] >= 5000

    def test_widening_never_loses_a_region(self):
        """The safety argument for applying merge and pad unconditionally: the operation is
        monotone, so it cannot drop speech the segmenter found."""
        out = self._plan(self.LIVE)

        for region in w.coerce_regions(self.LIVE):
            assert any(
                x["startMs"] <= region["startMs"] and x["endMs"] >= region["endMs"] for x in out
            ), f"{region} is covered by no window"

    def test_a_wide_gap_is_not_merged(self):
        """Merging joins CONTIGUOUS spans; a window covers the silence inside it, so a
        needlessly wide one decodes silence."""
        out = self._plan([{"start": 1.0, "end": 8.0}, {"start": 60.0, "end": 68.0}])

        assert len(out) == 2

    def test_every_window_is_padded_even_one_past_the_floor(self):
        """Pinned because it looks wrong and is not. Making the pad conditional on a
        shortfall was deployed and measured: the sentence count went from 21/21/17 across
        three runs to 10/10, and the speech missing from the head of each window moved 0.5 s
        LATER rather than coming back. The head loss had a different cause — an inverted
        boolean in the ASR image's timestamp rule."""
        out = self._plan([{"start": 1.839375, "end": 13.9725}])

        assert out == [{"startMs": 1339, "endMs": 14473}]

    def test_padding_may_leave_windows_overlapping(self):
        """Also deliberate. The ASR crops per window and rebases cues into asset time, so an
        overlap decodes a little audio twice rather than misplacing it; coalescing them was
        measured as part of a change that took the sentence count from 21 to 10."""
        out = self._plan(
            [{"start": 33.37875, "end": 34.340625}, {"start": 36.585, "end": 38.120625}]
        )

        assert len(out) == 2
        assert out[1]["startMs"] < out[0]["endMs"]

    def test_an_open_ended_region_passes_through_and_stops_merging(self):
        """Its length is unknown here, so it can be neither measured nor safely joined."""
        out = self._plan([{"start": 5.0}, {"start": 6.0, "end": 7.0}])

        assert out[0] == {"startMs": 5000, "endMs": 0}
        assert len(out) == 2

    def test_a_window_never_starts_before_zero(self):
        out = self._plan([{"start": 0.05, "end": 0.4}])

        assert out[0]["startMs"] == 0

    def test_no_regions_is_no_windows(self):
        assert w.plan_windows([], merge_gap_ms=2000, min_window_ms=5000, pad_ms=500) == []
