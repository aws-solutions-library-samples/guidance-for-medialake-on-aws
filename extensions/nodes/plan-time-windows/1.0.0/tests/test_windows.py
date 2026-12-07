"""Window planning arithmetic.

The properties that matter are COVERAGE (no timeline is lost), the BUDGET (no window exceeds
it except where that is unavoidable and reported), and — in ``regions`` mode — that a unit is
never split, since a consumer handed half a unit returns a plausible wrong answer instead of
an error.
"""

from __future__ import annotations

import pytest
import windows as win


class TestNormalizeRegions:
    def test_it_orders_and_merges_overlaps(self) -> None:
        """Overlaps are coalesced because a window's EXTENT is first-start to last-end;
        counting an overlap twice would under-fill every window."""
        out = win.normalize_regions(
            [{"start": 10, "end": 20}, {"start": 0, "end": 5}, {"start": 15, "end": 25}]
        )

        assert out == [{"start": 0.0, "end": 5.0}, {"start": 10.0, "end": 25.0}]

    def test_it_accepts_milliseconds(self) -> None:
        """Both spellings are already in use across this repo's nodes; accepting one would
        make every caller convert for nothing."""
        assert win.normalize_regions([{"startMs": 1500, "endMs": 3000}]) == [
            {"start": 1.5, "end": 3.0}
        ]

    def test_a_zero_length_region_is_dropped_not_fatal(self) -> None:
        """A segmenter's last region can round to zero length; failing the asset over it
        would be disproportionate."""
        assert win.normalize_regions([{"start": 5, "end": 5}, {"start": 6, "end": 7}]) == [
            {"start": 6.0, "end": 7.0}
        ]

    def test_touching_regions_merge(self) -> None:
        assert win.normalize_regions([{"start": 0, "end": 5}, {"start": 5, "end": 9}]) == [
            {"start": 0.0, "end": 9.0}
        ]

    def test_a_malformed_row_is_refused(self) -> None:
        for bad in ([{"begin": 0, "finish": 1}], [{"start": "x", "end": 1}], ["nope"], "no"):
            with pytest.raises(win.WindowPlanError):
                win.normalize_regions(bad)


class TestPlanFixed:
    def test_it_covers_the_whole_timeline_with_no_gap(self) -> None:
        plan = win.plan_fixed(1000.0, window_sec=360.0)

        assert plan[0]["start"] == 0.0
        assert plan[-1]["end"] == 1000.0
        for earlier, later in zip(plan, plan[1:], strict=False):
            assert earlier["end"] == later["start"], "a gap would lose timeline silently"

    def test_the_last_window_is_clamped_not_padded(self) -> None:
        """No window may describe time the asset does not have."""
        plan = win.plan_fixed(800.0, window_sec=360.0)

        assert len(plan) == 3
        assert plan[-1]["end"] == 800.0
        assert plan[-1]["extent_sec"] == pytest.approx(80.0)

    def test_a_timeline_shorter_than_the_window_is_one_window(self) -> None:
        plan = win.plan_fixed(120.0, window_sec=360.0)

        assert len(plan) == 1
        assert plan[0]["end"] == 120.0

    def test_no_window_exceeds_the_budget_without_overlap(self) -> None:
        for duration in (100.0, 360.0, 361.0, 5000.0):
            for item in win.plan_fixed(duration, window_sec=360.0):
                assert item["extent_sec"] <= 360.0 + 1e-9

    def test_overlap_extends_the_end_so_windows_share_timeline(self) -> None:
        plan = win.plan_fixed(1000.0, window_sec=360.0, overlap_sec=10.0)

        assert plan[0]["end"] == pytest.approx(370.0)
        assert plan[1]["start"] == pytest.approx(360.0)

    def test_an_overlap_at_or_beyond_the_window_is_refused(self) -> None:
        """Consecutive windows would never advance."""
        with pytest.raises(win.WindowPlanError, match="never advance"):
            win.plan_fixed(1000.0, window_sec=100.0, overlap_sec=100.0)

    def test_a_non_positive_duration_or_window_is_refused(self) -> None:
        with pytest.raises(win.WindowPlanError, match="duration must be positive"):
            win.plan_fixed(0.0, window_sec=10.0)
        with pytest.raises(win.WindowPlanError, match="windowSeconds must be positive"):
            win.plan_fixed(10.0, window_sec=0.0)


class TestPlanRegions:
    @staticmethod
    def _regions(spec: list[tuple[float, float]]) -> list[dict[str, float]]:
        return win.normalize_regions([{"start": s, "end": e} for s, e in spec])

    def test_it_never_splits_a_region(self) -> None:
        """THE property. A decoder handed half an utterance returns fluent text for the half
        it heard — a plausible wrong answer, not an error."""
        regions = self._regions([(0, 100), (110, 250), (260, 400), (410, 500)])

        plan = win.plan_regions(regions, window_sec=360.0)

        planned = [tuple(r.values()) for item in plan for r in item["regions"]]
        assert planned == [(0.0, 100.0), (110.0, 250.0), (260.0, 400.0), (410.0, 500.0)]

    def test_every_region_appears_exactly_once(self) -> None:
        regions = self._regions([(i * 30.0, i * 30.0 + 20.0) for i in range(40)])

        plan = win.plan_regions(regions, window_sec=360.0)

        flat = [(r["start"], r["end"]) for item in plan for r in item["regions"]]
        assert flat == [(r["start"], r["end"]) for r in regions]

    def test_the_budget_is_measured_on_EXTENT_not_summed_duration(self) -> None:
        """40 regions of 1 s spread over 1200 s is 40 s of content and 1200 s of extent. A
        summed-duration budget would put them all in one window and the consumer would then
        have to load 20 minutes of timeline."""
        regions = self._regions([(i * 30.0, i * 30.0 + 1.0) for i in range(40)])

        plan = win.plan_regions(regions, window_sec=360.0)

        assert len(plan) > 1
        for item in plan:
            assert item["extent_sec"] <= 360.0 + 1e-9
        assert sum(item["content_sec"] for item in plan) == pytest.approx(40.0)

    def test_content_seconds_is_reported_separately_from_extent(self) -> None:
        """Extent predicts what has to be loaded; content predicts a decoder's cost, because
        it skips the silence between regions."""
        plan = win.plan_regions(self._regions([(0, 10), (100, 110)]), window_sec=360.0)

        assert plan[0]["extent_sec"] == pytest.approx(110.0)
        assert plan[0]["content_sec"] == pytest.approx(20.0)

    def test_a_region_longer_than_the_budget_becomes_its_own_window(self) -> None:
        """There is no boundary inside it this mode may invent, and truncating would drop
        content silently. The consumer's own limit is where that should fail loudly."""
        regions = self._regions([(0, 500), (510, 520)])

        plan = win.plan_regions(regions, window_sec=360.0)

        assert plan[0]["regions"] == [{"start": 0.0, "end": 500.0}]
        assert plan[0]["extent_sec"] == pytest.approx(500.0)
        assert plan[1]["regions"] == [{"start": 510.0, "end": 520.0}]

    def test_windows_are_indexed_from_zero_in_time_order(self) -> None:
        plan = win.plan_regions(
            self._regions([(i * 100.0, i * 100.0 + 50.0) for i in range(12)]),
            window_sec=360.0,
        )

        assert [item["index"] for item in plan] == list(range(len(plan)))
        for earlier, later in zip(plan, plan[1:], strict=False):
            assert earlier["end"] <= later["start"]

    def test_no_regions_plans_nothing(self) -> None:
        assert win.plan_regions([], window_sec=360.0) == []

    def test_a_non_positive_budget_is_refused(self) -> None:
        with pytest.raises(win.WindowPlanError, match="windowSeconds must be positive"):
            win.plan_regions(self._regions([(0, 1)]), window_sec=0.0)


class TestTheMeasuredCaseThisNodeExistsFor:
    """The 900 s Lambda wall at an ASR real-time factor of 1.121 fits ~803 s of audio."""

    WALL_SECONDS = 900.0
    ASR_RTF = 1.121

    def test_a_thirty_minute_asset_splits_into_decodable_windows(self) -> None:
        # 30 minutes of conversation: 80 s of speech then a 10 s pause, twenty times. The
        # PAUSES matter — contiguous regions merge into one and cannot be grouped, which is
        # what `test_continuous_content_needs_split_oversized` covers.
        regions = win.normalize_regions(
            [{"start": i * 90.0, "end": i * 90.0 + 80.0} for i in range(20)]
        )

        plan = win.plan_regions(regions, window_sec=360.0)

        assert len(plan) > 1
        for item in plan:
            decode_seconds = item["content_sec"] * self.ASR_RTF
            assert decode_seconds < self.WALL_SECONDS, (
                f"window {item['index']} needs {decode_seconds:.0f}s of decode, over the "
                f"{self.WALL_SECONDS:.0f}s wall — the window budget does not solve the "
                "problem it exists for"
            )

    def test_the_whole_asset_is_still_covered(self) -> None:
        regions = win.normalize_regions(
            [{"start": i * 90.0, "end": i * 90.0 + 80.0} for i in range(20)]
        )

        plan = win.plan_regions(regions, window_sec=360.0)

        assert plan[0]["start"] == 0.0
        assert plan[-1]["end"] == pytest.approx(regions[-1]["end"])
        assert sum(i["content_sec"] for i in plan) == pytest.approx(20 * 80.0)

    def test_continuous_content_needs_split_oversized(self) -> None:
        """The dead end grouping cannot solve, and the escape hatch for it.

        A 30-minute monologue with no pause the segmenter can see is ONE region. No amount of
        grouping bounds it, so region mode alone returns a single 1800 s window that the
        consumer will then fail on. `split_oversized` trades a mid-content seam for a
        decodable plan, and the plan says which windows carry the seam.
        """
        regions = win.normalize_regions([{"start": 0.0, "end": 1800.0}])

        unsplit = win.plan_regions(regions, window_sec=360.0)
        assert len(unsplit) == 1
        assert unsplit[0]["extent_sec"] == pytest.approx(1800.0)
        assert unsplit[0]["has_split_seam"] is False

        split = win.plan_regions(regions, window_sec=360.0, split_oversized=True)
        assert len(split) == 5
        assert all(item["has_split_seam"] for item in split)
        assert split[0]["start"] == 0.0
        assert split[-1]["end"] == pytest.approx(1800.0)
        for item in split:
            assert item["content_sec"] * self.ASR_RTF < self.WALL_SECONDS

    def test_a_split_covers_the_region_with_no_gap(self) -> None:
        """A gap would drop content, which is worse than the seam being accepted."""
        split = win.plan_regions(
            win.normalize_regions([{"start": 0.0, "end": 1000.0}]),
            window_sec=360.0,
            split_oversized=True,
        )

        flat = [(r["start"], r["end"]) for item in split for r in item["regions"]]
        assert flat[0][0] == 0.0
        assert flat[-1][1] == pytest.approx(1000.0)
        for earlier, later in zip(flat, flat[1:], strict=False):
            assert later[0] <= earlier[1]

    def test_a_split_with_overlap_gives_context_past_the_seam(self) -> None:
        split = win.plan_regions(
            win.normalize_regions([{"start": 0.0, "end": 1000.0}]),
            window_sec=360.0,
            split_oversized=True,
            overlap_sec=5.0,
        )

        assert split[0]["end"] == pytest.approx(365.0)

    def test_splitting_is_off_by_default(self) -> None:
        """The cut is the thing region mode exists to avoid, so it is never implicit."""
        plan = win.plan_regions(
            win.normalize_regions([{"start": 0.0, "end": 1800.0}]), window_sec=360.0
        )
        assert len(plan) == 1
