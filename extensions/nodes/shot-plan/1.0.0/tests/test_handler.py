"""Tests for shot-plan.

The batching arithmetic is where a mistake is expensive and invisible, so it is pure and
tested here without S3. Two things matter more than the rest:

**Frame ordering.** Every distance in this pipeline is between CONSECUTIVE frames, so a
misordering does not error — it invents boundaries where the sequence jumped and misses
the real ones. Lexicographic order is correct only while the zero-padding holds, and it
breaks silently at the 10,000th frame of a 4-padded sequence.

**The global first coarse index.** `map-items` makes no ordering promise, so each batch
has to carry where it belongs. Without it, reassembly downstream is positional and every
frame after the first gap lands on the wrong shot.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
_LAYER = (
    Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
)
for path in (str(_SRC), str(_LAYER)):
    if path not in sys.path:
        sys.path.insert(0, path)

os.environ.setdefault("MEDIALAKE_PIPELINE_BUCKET", "test-pipeline")

import handler as shot_plan  # noqa: E402
from medialake_node_core import shots  # noqa: E402


def _keys(count: int, *, width: int = 6, prefix: str = "runs/r1/frames") -> list[str]:
    return [f"{prefix}/frame_{i:0{width}d}.jpg" for i in range(count)]


class TestParsingThePrefix:
    def test_a_normal_uri_splits(self) -> None:
        assert shot_plan.parse_s3_uri("s3://bucket/runs/r1/frames/") == (
            "bucket",
            "runs/r1/frames/",
        )

    def test_a_bare_path_is_refused(self) -> None:
        """It would list nothing and report an empty asset, which reads as 'this video
        has no frames' rather than 'the wiring is wrong'."""
        with pytest.raises(shot_plan.ShotPlanError, match="must be an s3:// URI"):
            shot_plan.parse_s3_uri("/runs/r1/frames")

    def test_a_bucketless_uri_is_refused(self) -> None:
        with pytest.raises(shot_plan.ShotPlanError, match="no bucket"):
            shot_plan.parse_s3_uri("s3:///runs")


class TestFrameOrdinals:
    def test_a_frame_key_yields_its_ordinal(self) -> None:
        assert shot_plan.frame_ordinal("runs/r1/frames/frame_000042.jpg") == 42

    def test_jpeg_is_accepted_too(self) -> None:
        assert shot_plan.frame_ordinal("f_0007.jpeg") == 7

    def test_a_non_frame_object_returns_none_rather_than_raising(self) -> None:
        """A prefix that also holds a thumbnail or a manifest is perfectly analysable;
        failing an asset over one stray object would be the worse trade."""
        assert shot_plan.frame_ordinal("runs/r1/frames/manifest.json") is None
        assert shot_plan.frame_ordinal("runs/r1/thumb.png") is None

    def test_a_too_short_ordinal_is_not_a_frame(self) -> None:
        """Guards against matching an arbitrary number in an unrelated name."""
        assert shot_plan.frame_ordinal("clip_12.jpg") is None


class TestFrameOrdering:
    def test_it_orders_numerically_not_lexicographically(self) -> None:
        """The failure this prevents is silent: at the 10,000th frame of a 4-padded
        sequence, lexicographic order puts frame 10000 before frame 2, and every
        distance after that point is between unrelated frames."""
        ordered = shot_plan.sort_frames(["f10000.jpg", "f0002.jpg", "f0011.jpg"])
        assert [shot_plan.frame_ordinal(k) for k in ordered] == [2, 11, 10000]

    def test_a_consistent_sequence_is_unchanged(self) -> None:
        keys = _keys(5)
        assert shot_plan.sort_frames(list(reversed(keys))) == keys

    def test_it_is_stable_for_equal_ordinals(self) -> None:
        """Two keys with the same ordinal (two renditions in one prefix) must not
        reorder between runs, or the lane changes when nothing did."""
        first = shot_plan.sort_frames(["b/f0001.jpg", "a/f0001.jpg"])
        assert first == shot_plan.sort_frames(["b/f0001.jpg", "a/f0001.jpg"])


class TestCoarseSelection:
    def test_it_takes_every_nth_frame(self) -> None:
        selected, stride = shot_plan.select_coarse_frames(_keys(100), source_fps=32.0)
        assert stride == 8
        assert len(selected) == 13

    def test_a_source_at_the_coarse_rate_selects_everything(self) -> None:
        """A 4 fps source IS its own coarse grid — correct, not a special case."""
        selected, stride = shot_plan.select_coarse_frames(_keys(10), source_fps=4.0)
        assert stride == 1
        assert len(selected) == 10

    def test_a_source_below_the_coarse_rate_selects_everything(self) -> None:
        """A fractional stride would either duplicate frames or skip backwards."""
        _selected, stride = shot_plan.select_coarse_frames(_keys(10), source_fps=1.0)
        assert stride == 1

    def test_the_stride_is_returned_not_just_applied(self) -> None:
        """shot-detect needs it to map coarse indices back to source frames, and
        re-deriving it there would be a second computation of the same fact — which is
        where an off-by-one lives."""
        _selected, stride = shot_plan.select_coarse_frames(_keys(50), source_fps=29.97)
        assert stride == shots.coarse_frame_stride(29.97)

    def test_selection_preserves_order(self) -> None:
        selected, _stride = shot_plan.select_coarse_frames(_keys(40), source_fps=24.0)
        assert selected == sorted(selected)


class TestBuildPlan:
    def test_it_reports_both_frame_counts(self) -> None:
        plan = shot_plan.build_plan(_keys(1000), bucket="b", source_fps=30.0)
        assert plan["frame_count"] == 1000
        assert plan["coarse_frame_count"] == 125

    def test_batches_respect_the_published_cap(self) -> None:
        """Windowed here rather than left for the route to reject: the cap is a catalog
        fact, and discovering it by 413 costs a round trip."""
        plan = shot_plan.build_plan(_keys(30_000), bucket="b", source_fps=4.0)
        assert all(b["item_count"] <= shots.MAX_EMBED_BATCH for b in plan["batches"])
        assert plan["batches"][0]["item_count"] == shots.MAX_EMBED_BATCH

    def test_every_batch_carries_its_global_first_index(self) -> None:
        """The property that makes an unordered fan-out reassemblable."""
        plan = shot_plan.build_plan(_keys(4000), bucket="b", source_fps=4.0)
        for batch in plan["batches"]:
            assert (
                batch["first_coarse_index"]
                == batch["batch_index"] * shots.MAX_EMBED_BATCH
            )

    def test_the_indices_are_contiguous_across_batches(self) -> None:
        plan = shot_plan.build_plan(_keys(1200), bucket="b", source_fps=4.0)
        cursor = 0
        for batch in plan["batches"]:
            assert batch["first_coarse_index"] == cursor
            cursor += batch["item_count"]
        assert cursor == plan["coarse_frame_count"]

    def test_the_frames_are_all_accounted_for_exactly_once(self) -> None:
        plan = shot_plan.build_plan(_keys(700), bucket="b", source_fps=4.0)
        flat = [k for b in plan["batches"] for k in b["frame_keys"]]
        assert len(flat) == len(set(flat)) == plan["coarse_frame_count"]

    def test_the_plan_carries_the_stride_and_rate(self) -> None:
        plan = shot_plan.build_plan(_keys(100), bucket="b", source_fps=25.0)
        assert plan["frame_stride"] == 6
        assert plan["source_fps"] == 25.0
        assert plan["coarse_fps"] == shots.COARSE_FPS

    def test_an_empty_frame_set_is_refused(self) -> None:
        """An empty plan produces no embeddings, no distances and no shots — a
        silently empty lane that looks like a video with one shot."""
        with pytest.raises(shot_plan.ShotPlanError, match="no frames to plan"):
            shot_plan.build_plan([], bucket="b", source_fps=25.0)

    def test_the_empty_refusal_names_both_likely_causes(self) -> None:
        with pytest.raises(shot_plan.ShotPlanError, match="do not match the expected"):
            shot_plan.build_plan([], bucket="b", source_fps=25.0)

    def test_an_implausibly_large_frame_set_is_refused(self) -> None:
        """Almost always a prefix holding more than one asset."""
        with pytest.raises(shot_plan.ShotPlanError, match="planning guard"):
            shot_plan.build_plan(
                _keys(shot_plan.MAX_PLANNED_FRAMES + 1, width=7),
                bucket="b",
                source_fps=4.0,
            )

    def test_a_single_frame_plans_one_batch(self) -> None:
        """A still image is a one-frame timeline and a legitimate asset."""
        plan = shot_plan.build_plan(_keys(1), bucket="b", source_fps=25.0)
        assert plan["batch_count"] == 1
        assert plan["batches"][0]["item_count"] == 1

    def test_a_bad_source_rate_is_refused(self) -> None:
        # The gate runs before the stride computation now, so the message comes from
        # `assert_grid_calibrated` rather than from `coarse_frame_stride`.
        with pytest.raises(ValueError, match="must be positive"):
            shot_plan.build_plan(_keys(10), bucket="b", source_fps=0)


class TestResolvingInputs:
    def test_the_prefix_comes_from_config_first(self) -> None:
        assert (
            shot_plan._resolve_frames_prefix(
                {"framesPrefix": "s3://a/x"}, {"frames_prefix": "s3://b/y"}
            )
            == "s3://a/x"
        )

    def test_it_falls_back_to_the_upstream_output(self) -> None:
        assert (
            shot_plan._resolve_frames_prefix({}, {"frames_prefix": "s3://b/y"})
            == "s3://b/y"
        )

    def test_a_nested_detail_shape_is_accepted(self) -> None:
        assert (
            shot_plan._resolve_frames_prefix(
                {}, {"detail": {"frames_prefix": "s3://c/z"}}
            )
            == "s3://c/z"
        )

    def test_a_missing_prefix_is_refused_rather_than_guessed(self) -> None:
        with pytest.raises(shot_plan.ShotPlanError, match="no default"):
            shot_plan._resolve_frames_prefix({}, {})

    def test_the_rate_comes_from_config_or_upstream(self) -> None:
        assert shot_plan._resolve_source_fps({"sourceFps": 25}, {}) == 25.0
        assert shot_plan._resolve_source_fps({}, {"source_fps": 30}) == 30.0
        assert shot_plan._resolve_source_fps(
            {}, {"frame_rate": "23.976"}
        ) == pytest.approx(23.976)

    def test_a_missing_rate_is_refused_rather_than_defaulted(self) -> None:
        """A wrong rate does not error — it changes the grid density, and every
        threshold was calibrated at 4 fps."""
        with pytest.raises(shot_plan.ShotPlanError, match="no sourceFps"):
            shot_plan._resolve_source_fps({}, {})

    def test_a_zero_or_unparseable_rate_is_treated_as_absent(self) -> None:
        with pytest.raises(shot_plan.ShotPlanError, match="no sourceFps"):
            shot_plan._resolve_source_fps({"sourceFps": 0}, {})
        with pytest.raises(shot_plan.ShotPlanError, match="no sourceFps"):
            shot_plan._resolve_source_fps({"sourceFps": "fast"}, {})


class TestTheGridDensityGate:
    """The constraint this repo actually has, and the only honest way to handle it.

    Every distance threshold in the algorithm was measured on frames **0.25 s apart**
    (COARSE_FPS = 4). This repo's managed `mediaconvert-submit` frame-sequence output takes
    an integer `frame_interval_seconds` with **min 1** — verified in its node manifest — so
    the shipped extraction path tops out at 1 fps and *cannot* produce the calibrated grid.

    A sparser grid does not fail. It OVER-CUTS: the same cosine threshold is applied to four
    times as much content change per pair, with no error and nothing visible in the output.
    So the gate refuses by default and takes an explicit acknowledgement — an escape hatch
    rather than an absolute bar, because unlike the geometry (where every caller can send
    `letterbox`) there is no alternative extraction here, and a hard refusal would make shot
    detection unreachable instead of merely uncalibrated.
    """

    def test_the_calibrated_rate_passes(self) -> None:
        plan = shot_plan.build_plan(_keys(40), bucket="b", source_fps=4.0)
        assert plan["grid_is_calibrated"] is True

    def test_a_denser_rate_passes_too(self) -> None:
        """Denser than calibrated is fine — the stride simply thins it back to 4 fps."""
        plan = shot_plan.build_plan(_keys(400), bucket="b", source_fps=30.0)
        assert plan["grid_is_calibrated"] is True
        assert plan["frame_stride"] == 8

    def test_one_fps_is_refused_by_default(self) -> None:
        """Which is exactly what the shipped extraction path delivers."""
        with pytest.raises(ValueError, match="cannot carry the grid"):
            shot_plan.build_plan(_keys(40), bucket="b", source_fps=1.0)

    def test_the_refusal_explains_the_failure_mode(self) -> None:
        """OVER-CUT, not 'inaccurate' — a reader has to know which direction it fails."""
        with pytest.raises(ValueError, match="OVER-CUT"):
            shot_plan.build_plan(_keys(40), bucket="b", source_fps=1.0)

    def test_the_refusal_names_the_repo_constraint(self) -> None:
        """So nobody spends time looking for a denser managed extraction that is not
        there."""
        with pytest.raises(ValueError, match="floors at 1 fps"):
            shot_plan.build_plan(_keys(40), bucket="b", source_fps=1.0)

    def test_an_acknowledged_grid_proceeds(self) -> None:
        plan = shot_plan.build_plan(
            _keys(40), bucket="b", source_fps=1.0, acknowledge_uncalibrated_grid=True
        )
        assert plan["batch_count"] == 1

    def test_an_acknowledged_grid_is_still_reported_as_uncalibrated(self) -> None:
        """The acknowledgement buys permission, not a clean bill of health — an operator
        reading the run must still be able to see that the boundaries are uncalibrated."""
        plan = shot_plan.build_plan(
            _keys(40), bucket="b", source_fps=1.0, acknowledge_uncalibrated_grid=True
        )
        assert plan["grid_is_calibrated"] is False

    def test_the_shared_predicate_agrees_with_the_plan(self) -> None:
        for rate in (0.5, 1.0, 4.0, 30.0):
            expected = shots.grid_is_calibrated(rate)
            plan = shot_plan.build_plan(
                _keys(40),
                bucket="b",
                source_fps=rate,
                acknowledge_uncalibrated_grid=True,
            )
            assert plan["grid_is_calibrated"] is expected


class TestEveryBatchIsASelfContainedMapItem:
    """`shot-embed` receives ONE batch dict and never the plan around it.

    So anything it needs must be on the batch. The bucket was only at the plan's top level,
    and every fan-out invocation failed with "the batch carries no bucket. shot-plan emits it
    on every batch" — a message asserting a contract this planner did not keep. Found on a
    live run of `shot-detection-pipeline`, after the extraction fan-out and shot-plan itself
    were already working.
    """

    def _plan(self, frames: int = 12, **kwargs):
        keys = [f"frames/frame_{i:06d}.jpg" for i in range(1, frames + 1)]
        return shot_plan.build_plan(
            keys, bucket="frames-bucket", source_fps=4.0, coarse_fps=4.0, **kwargs
        )

    def test_every_batch_carries_the_bucket(self):
        plan = self._plan()
        assert plan["batches"], "no batches planned"
        for batch in plan["batches"]:
            assert batch["bucket"] == "frames-bucket", batch

    def test_a_batch_alone_is_enough_for_shot_embed(self):
        """The real contract: the batch dict on its own must satisfy the consumer."""
        batch = self._plan()["batches"][0]
        assert {"frame_keys", "first_coarse_index", "bucket"} <= set(batch)

    def test_the_plan_still_carries_the_bucket_at_the_top_level(self):
        """Kept for the non-fanned-out reader; the per-batch copy is additive."""
        assert self._plan()["bucket"] == "frames-bucket"
