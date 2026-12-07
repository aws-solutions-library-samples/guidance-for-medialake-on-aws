"""What this node has to get right, and what would be invisible if it did not.

Three classes of thing are pinned here:

* **Parity with the planner this is ported from.** The window packing came from
  `shot-metadata-enrichment-on-aws/lib/windowing.py`, where the tier and the budget
  pairing were settled against real assets. A port that drifts is worse than no port: it
  looks right and segments differently. Where that source is present, the two are compared
  on the real Meridian shot lane, shot for shot.
* **The frame address arithmetic.** `extract-frames` writes a 1-based GLOBAL ordinal, and
  the grid is PIECEWISE — `frame-extract-plan` reserves spare ordinals at the end of each
  extraction window's block, so the numbering jumps at every boundary. 1.0.0 addressed it
  as one unbroken ruler and lost a run to a frame that was never written; the windows that
  did resolve read pictures seconds away from the shot they were labelled as. Getting this
  wrong mostly does not error — it hands the model a picture from somewhere else in the
  programme and the boundary answer looks plausible — so parity is asserted against the
  producer's own `build_windows` rather than restated here.
* **The refusals.** Every one of them exists because the alternative is a silent wrong
  answer: a budget past what the prompt holds would have its tail dropped, a guessed fps
  addresses the wrong pictures, and a shot that cannot fit beside its context would be
  judged with no context at all.

* **The transcript slice (2.1.0).** Same class of failure as the frame addressing: a window
  carrying the wrong cues is exactly as well-formed as one carrying the right ones, and the
  model will answer either way. So the two spellings of a time, the cue that straddles a
  cut, and the marking of the context shot's dialogue are asserted rather than assumed.
"""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import Any

import handler as handler_module
import pytest
from handler import (
    FRAME_TIER,
    MAX_TRANSCRIPT_CUES,
    MAX_WINDOW_TRANSCRIPT_BYTES,
    PROMPT_FRAME_CEILING,
    ShotWindowPlanError,
    cues_in_span,
    frame_key,
    frame_ordinal,
    frames_for_shot,
    handler,
    lane_shots,
    parse_seconds,
    plan_windows,
    render_transcript,
    sample_times,
    transcript_cues,
)
from node_middleware import NodeContext, NodeInput

PREFIX = "s3://bucket/frames/asset-1"

#: The planner this node is ported from, and the real shot lane it was settled against.
#: Both live in `scenepipeline/`, which is a working copy of the microservices rather than
#: a dependency — so the parity test skips rather than fails when it is absent.
#: tests/ -> 1.0.0 -> shot-window-plan -> nodes -> extensions -> repo root.
_SME = Path(__file__).resolve().parents[5] / "scenepipeline" / "shot-metadata-enrichment-on-aws"
_FIXTURE = _SME / "test" / "fixtures" / "meridian_shots.json"


def make_shot(shot_id: int, start: float, end: float) -> dict[str, Any]:
    return {
        "shot_id": shot_id,
        "start_time": start,
        "end_time": end,
        "start_timecode": "00:00:00:00",
        "end_timecode": "00:00:01:00",
    }


def even_shots(count: int, duration: float = 2.0) -> list[dict[str, Any]]:
    return [make_shot(i, i * duration, (i + 1) * duration) for i in range(count)]


def _ctx(config: dict[str, Any]) -> NodeContext:
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="shot-window-plan",
        instance_id="inst-1",
        version="1.0.0",
        config=config,
        http=None,
        logger=logging.getLogger("test"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


#: The grid every test addresses against unless it says otherwise — the production values, so
#: an expectation written here is an expectation about a real run.
GRID = {"extractedFps": 4, "extractWindowSeconds": 300, "ordinalMargin": 8}


def run(shots: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:
    config = {"framesPrefix": PREFIX, **GRID, **overrides}
    out = handler.__wrapped__(_ctx(config), NodeInput(data={"shots": shots}))
    return out.data


# ---------------------------------------------------------------------------
# The lane-artifact path
# ---------------------------------------------------------------------------

#: `shot-detect` writes frames over the SOURCE rate, and 30000/1001 is the rate that makes
#: a seconds value a repeating decimal — which is why it writes frames in the first place.
SOURCE_FPS = 30000 / 1001


class FakeS3Client:
    """Enough of boto3's S3 for `read_artifact` to resolve a one-part artifact."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        self.objects[(kwargs["Bucket"], kwargs["Key"])] = kwargs["Body"]
        return {}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        key = (kwargs["Bucket"], kwargs["Key"])
        if key not in self.objects:
            raise KeyError(f"no such object: {key}")

        class _Body:
            def __init__(self, data: bytes) -> None:
                self._data = data

            def read(self) -> bytes:
                return self._data

        return {"Body": _Body(self.objects[key])}


class FakeS3:
    def __init__(self) -> None:
        self.client = FakeS3Client()


def lane_row(
    shot_id: int, start_frame: int, frames: int, *, rate: float = SOURCE_FPS
) -> dict[str, Any]:
    """A `video.shots` row as shot-detect writes it: shotIndex plus frames over the rate."""
    return {
        "timeRange": {
            "start_time": {"value": start_frame, "rate": rate},
            "duration": {"value": frames, "rate": rate},
        },
        "payload": {"shotIndex": shot_id, "shotType": "content"},
    }


def even_lane_rows(count: int, *, seconds: float = 2.0) -> list[dict[str, Any]]:
    frames = round(seconds * SOURCE_FPS)
    return [lane_row(i, i * frames, frames) for i in range(count)]


def put_artifact(s3: FakeS3, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Put a minimal single-part artifact on the fake S3 and return its reference."""
    import gzip
    import hashlib

    prefix = "tenants/t-1/runs/run-shots/artifacts/segments/"
    body = b"".join(
        json.dumps(row, sort_keys=True, separators=(",", ":")).encode() + b"\n" for row in rows
    )
    part = gzip.compress(body)
    s3.client.put_object(Bucket="bucket-1", Key=f"{prefix}part-00000.jsonl.gz", Body=part)
    manifest_body = json.dumps(
        {
            "schema_version": 1,
            "stage": "segments",
            "run_id": "run-shots",
            "tenant_id": "t-1",
            "producer": {},
            "parts": [
                {
                    "name": "part-00000.jsonl.gz",
                    "items": len(rows),
                    "sha256": hashlib.sha256(part).hexdigest(),
                    "bytes": len(part),
                }
            ],
            "total_items": len(rows),
            "created_at": "2026-10-02T00:00:00+00:00",
        },
        sort_keys=True,
    ).encode()
    s3.client.put_object(Bucket="bucket-1", Key=f"{prefix}manifest.json", Body=manifest_body)
    return {
        "uri": f"s3://bucket-1/{prefix}manifest.json",
        "schema_version": 1,
        "total_items": len(rows),
        "parts": 1,
        "sha256": hashlib.sha256(manifest_body).hexdigest(),
    }


def run_lane(rows: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:
    """Plan over a lane ARTIFACT rather than an inline list."""
    s3 = FakeS3()
    config = {
        "framesPrefix": PREFIX,
        **GRID,
        "shots": put_artifact(s3, rows),
        **overrides,
    }
    ctx = _ctx(config)
    ctx.s3 = s3
    return handler.__wrapped__(ctx, NodeInput(data={})).data


class TestFrameTier:
    @pytest.mark.parametrize(
        ("duration", "expected"),
        [(0.5, 1), (3.9, 1), (4.0, 2), (11.9, 2), (12.0, 3), (60.0, 3)],
    )
    def test_the_tier_boundaries_are_exact(self, duration: float, expected: int) -> None:
        """The boundaries are `<`, not `<=` — 4.0s is the second tier, not the first."""
        assert frames_for_shot(make_shot(0, 0.0, duration)) == expected

    def test_the_tier_covers_every_duration(self) -> None:
        """An unbounded last tier: a `next()` with no match raises StopIteration, which
        would surface as an opaque crash on a long shot rather than a plan."""
        assert FRAME_TIER[-1][0] == math.inf


def ordinal(seconds: float, **overrides: Any) -> int:
    """``frame_ordinal`` on the production grid unless a test overrides part of it."""
    grid = {"fps": 4.0, "window_seconds": 300.0, "ordinal_margin": 8, **overrides}
    return frame_ordinal(
        seconds,
        grid["fps"],
        window_seconds=grid["window_seconds"],
        ordinal_margin=grid["ordinal_margin"],
    )


class TestFrameAddressing:
    def test_time_becomes_an_ordinal_one_based(self) -> None:
        assert ordinal(0.0) == 1
        assert ordinal(0.25) == 2
        assert ordinal(10.0) == 41

    def test_it_floors_to_the_frame_that_was_showing(self) -> None:
        """The producer floors, so flooring here is what makes the two sides agree. It is
        also the frame whose own timestamp is at or before the sample time — the picture
        actually on screen then, rather than the next one."""
        assert ordinal(10.1) == 41
        assert ordinal(10.24) == 41
        assert ordinal(10.25) == 42

    def test_the_key_is_six_digits_zero_padded(self) -> None:
        """Must match `extract-frames._ORDINAL_DIGITS`. A mismatch addresses nothing."""
        assert frame_key(PREFIX, 1) == f"{PREFIX}/frame_000001.jpg"
        assert frame_key(PREFIX, 123456) == f"{PREFIX}/frame_123456.jpg"

    def test_a_trailing_slash_does_not_double(self) -> None:
        assert frame_key(PREFIX + "/", 7) == f"{PREFIX}/frame_000007.jpg"

    def test_a_zero_ordinal_is_refused(self) -> None:
        with pytest.raises(ShotWindowPlanError):
            frame_key(PREFIX, 0)

    def test_a_non_positive_fps_is_refused(self) -> None:
        with pytest.raises(ShotWindowPlanError, match="extractedFps"):
            ordinal(1.0, fps=0)

    def test_a_non_positive_pitch_is_refused(self) -> None:
        with pytest.raises(ShotWindowPlanError, match="extractWindowSeconds"):
            ordinal(1.0, window_seconds=0)

    def test_a_negative_margin_is_refused(self) -> None:
        with pytest.raises(ShotWindowPlanError, match="ordinalMargin"):
            ordinal(1.0, ordinal_margin=-1)


class TestTheGridIsPiecewiseNotARuler:
    """The 1.0.0 defect, which cost a run and invalidated a scene-grain measurement.

    `frame-extract-plan` reserves ``ordinal_margin`` ordinals at the end of every
    extraction window's block so an extra frame at a keyframe-seek boundary cannot
    overwrite the next window's first picture. Reserved ordinals are never written, so
    the numbering jumps by the margin at every window boundary and a flat
    ``round(t * fps) + 1`` is short by ``window_index * margin`` from the second window on.
    """

    def test_the_first_window_is_where_the_two_agree(self) -> None:
        """Which is why the bug was invisible on short assets: under the pitch there is no
        boundary to be wrong about, and every unit test of a 30-second lane passes."""
        for seconds in (0.0, 1.0, 12.5, 299.0):
            assert ordinal(seconds) == int(seconds * 4) + 1

    def test_every_later_window_is_offset_by_its_margins(self) -> None:
        flat = lambda t: int(t * 4) + 1  # noqa: E731 - what 1.0.0 computed
        assert ordinal(300.0) - flat(300.0) == 8
        assert ordinal(600.0) - flat(600.0) == 16
        assert ordinal(2100.0) - flat(2100.0) == 56

    def test_the_drift_is_two_seconds_of_programme_per_boundary(self) -> None:
        """The quiet half of the defect. When the shortfall lands on a written frame the
        window does not fail — it reads a picture from earlier in the programme, and a
        boundary judged on the wrong evidence is indistinguishable from a correct one."""
        assert (ordinal(3000.0) - (int(3000.0 * 4) + 1)) / 4 == 20.0

    def test_a_window_boundary_is_the_first_ordinal_after_the_gap(self) -> None:
        """Window 1 starts at 1209, not 1201: 1201-1208 is the reserved gap."""
        assert ordinal(299.75) == 1200
        assert ordinal(300.0) == 1209

    def test_the_last_frame_of_a_window_is_addressable(self) -> None:
        """And the one past it is not askable, which is what flooring buys. Rounding would
        turn 299.99 into offset 1200 and request a 1,201st picture in a 1,200-frame
        window."""
        assert ordinal(299.99) == 1200

    def test_a_zero_margin_producer_is_an_unbroken_ruler(self) -> None:
        """The degenerate case, which is why the margin is a value rather than a constant:
        a producer that reserves nothing is legitimate and must not be corrected."""
        for seconds in (0.0, 300.0, 1234.5):
            assert ordinal(seconds, ordinal_margin=0) == int(seconds * 4) + 1

    def test_the_pitch_decides_which_block_a_time_is_in(self) -> None:
        """Reconstructing against the wrong pitch mis-addresses everything after the first
        window, which is why it is required rather than defaulted to 300."""
        assert ordinal(300.0, window_seconds=120.0) != ordinal(300.0)
        assert ordinal(300.0, window_seconds=120.0) == 1201 + 2 * 8


class TestParityWithTheProducer:
    """The coupling that broke, asserted against the producer itself rather than restated.

    Two nodes own one numbering: `frame-extract-plan` writes the blocks and
    `extract-frames` turns a block into ``-start_number``. If either changes, this fails
    here rather than as a missing frame in a $17 run.
    """

    @staticmethod
    def _build_windows():
        import importlib.util

        path = (
            Path(__file__).resolve().parents[3]
            / "frame-extract-plan"
            / "1.1.0"
            / "src"
            / "handler.py"
        )
        if not path.is_file():
            pytest.skip(f"frame-extract-plan 1.1.0 not present at {path}")
        spec = importlib.util.spec_from_file_location("_fep_1_1_0", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    @pytest.mark.parametrize(
        ("duration", "fps", "pitch"),
        [
            (3300.0, 4.0, 300.0),  # the screener, as it actually ran
            (1000.0, 4.0, 300.0),
            (1000.0, 4.0, 120.0),
            (600.0, 1.0, 300.0),
            (600.0, 2.5, 90.0),  # a fractional rate and a pitch that is not a multiple
            (250.0, 4.0, 300.0),  # shorter than one window
        ],
    )
    def test_the_first_frame_of_every_window_resolves_to_that_window(
        self, duration: float, fps: float, pitch: float
    ) -> None:
        module = self._build_windows()
        windows = module.build_windows(duration, fps=fps, window_seconds=pitch)
        for window in windows:
            expected = window["first_frame_index"] + 1  # ffmpeg's -start_number
            assert (
                ordinal(
                    window["start_seconds"],
                    fps=fps,
                    window_seconds=pitch,
                    ordinal_margin=module.ORDINAL_MARGIN,
                )
                == expected
            )

    def test_no_sample_time_can_address_a_frame_that_was_never_written(self) -> None:
        """The property that actually failed. Walk the whole programme on a fine step and
        assert every ordinal the planner could produce is one ffmpeg wrote."""
        module = self._build_windows()
        duration, fps, pitch = 3300.0, 4.0, 300.0
        windows = module.build_windows(duration, fps=fps, window_seconds=pitch)
        written: set[int] = set()
        for window in windows:
            first = window["first_frame_index"] + 1
            written.update(range(first, first + window["expected_frame_count"]))

        step = 1.0 / (fps * 4)  # four probes per frame interval
        at = 0.0
        while at < duration:
            assert (
                ordinal(at, fps=fps, window_seconds=pitch, ordinal_margin=module.ORDINAL_MARGIN)
                in written
            )
            at += step

    def test_the_screener_ordinal_that_killed_the_run_is_now_unreachable(self) -> None:
        """`Failed to download .../frame_007248.jpg`. 7248 is the last ordinal of the sixth
        reserved gap, so the only way to request it is to address without the margin."""
        module = self._build_windows()
        asked = {
            ordinal(at, ordinal_margin=module.ORDINAL_MARGIN)
            for at in (1800.0, 1799.9, 1800.1, 1812.0)
        }
        assert 7248 not in asked
        # And it is exactly what the flat ruler asked for at the top of window 6.
        assert int(1800.0 * 4) + 1 + 6 * module.ORDINAL_MARGIN - 1 == 7248


class TestSampleTimes:
    def test_samples_are_inset_from_both_cuts(self) -> None:
        """A frame on the cut can land on the adjacent shot or mid-dissolve."""
        times = sample_times(make_shot(0, 10.0, 22.0), 3)
        assert len(times) == 3
        assert times[0] > 10.0
        assert times[-1] < 22.0

    def test_samples_are_ordered_and_spread(self) -> None:
        times = sample_times(make_shot(0, 0.0, 30.0), 3)
        assert times == sorted(times)
        assert times[1] - times[0] == pytest.approx(times[2] - times[1])

    def test_a_single_frame_takes_the_midpoint(self) -> None:
        assert sample_times(make_shot(0, 4.0, 6.0), 1) == [5.0]

    def test_a_sub_frame_shot_still_yields_one_time(self) -> None:
        """A 40 ms shot is legal in the lane and must not produce an empty frame list."""
        assert len(sample_times(make_shot(0, 1.0, 1.04), 3)) == 1


class TestWindowPacking:
    def test_coverage_is_total_and_ordered(self) -> None:
        shots = even_shots(40)
        windows = plan_windows(shots, shot_target=16, image_budget=36)
        covered = [sid for w in windows for sid in w["shot_ids"]]
        assert covered == [s["shot_id"] for s in shots]

    def test_the_context_is_the_previous_windows_last_shot(self) -> None:
        windows = plan_windows(even_shots(40), shot_target=16, image_budget=36)
        assert windows[0]["context_shot_id"] is None
        # Not strict: the pairing is deliberately n-1 long.
        for previous, window in zip(windows, windows[1:], strict=False):
            assert window["context_shot_id"] == previous["shot_ids"][-1]
            # And it must carry frames: a frameless context gives the first required shot
            # nothing to judge against, which is the whole reason it is there.
            assert window["frames"][window["context_shot_id"]] > 0

    def test_the_shot_count_never_exceeds_the_target(self) -> None:
        windows = plan_windows(even_shots(50), shot_target=10, image_budget=36)
        assert all(len(w["shot_ids"]) <= 10 for w in windows)

    def test_the_budget_binds_before_the_target_on_long_shots(self) -> None:
        """All-3-frame shots cannot fit 16 to a window inside 36 blocks."""
        shots = [make_shot(i, i * 20.0, (i + 1) * 20.0) for i in range(20)]
        windows = plan_windows(shots, shot_target=16, image_budget=36)
        assert all(len(w["shot_ids"]) < 16 for w in windows)
        for window in windows:
            assert sum(window["frames"].values()) <= 36

    def test_a_shot_that_cannot_fit_beside_its_context_refuses_loudly(self) -> None:
        """A config error, and the alternative is a boundary judged with no context."""
        shots = [make_shot(0, 0.0, 30.0), make_shot(1, 30.0, 60.0)]
        with pytest.raises(ShotWindowPlanError, match="cannot fit"):
            plan_windows(shots, shot_target=10, image_budget=4)

    def test_one_shot_is_one_window(self) -> None:
        windows = plan_windows(even_shots(1), shot_target=16, image_budget=36)
        assert len(windows) == 1
        assert windows[0]["context_shot_id"] is None


@pytest.mark.skipif(
    not _FIXTURE.is_file(),
    reason="the source planner and its Meridian fixture are not in this checkout",
)
class TestParityWithTheSourcePlanner:
    """The port must segment identically to the planner it came from.

    A drifted port is worse than none: it looks right and draws different windows, so
    every boundary downstream moves for a reason nobody can see.
    """

    @staticmethod
    def _source_windows(shots: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
        import sys

        sys.path.insert(0, str(_SME / "lib"))
        import sme_common  # noqa: PLC0415
        import windowing  # noqa: PLC0415

        return windowing.plan_windows(shots, tier=sme_common.FRAME_TIER, **kwargs)

    @staticmethod
    def _meridian() -> list[dict[str, Any]]:
        with open(_FIXTURE, encoding="utf-8") as handle:
            return sorted(json.load(handle)["shots"], key=lambda s: s["shot_id"])

    @pytest.mark.parametrize(
        ("shot_target", "image_budget"),
        [(10, 20), (16, 36), (8, 24), (16, 40)],
    )
    def test_the_windows_match_shot_for_shot(self, shot_target: int, image_budget: int) -> None:
        shots = self._meridian()
        mine = plan_windows(shots, shot_target=shot_target, image_budget=image_budget)
        theirs = self._source_windows(shots, shot_target=shot_target, image_budget=image_budget)
        assert [w["shot_ids"] for w in mine] == [w["shot_ids"] for w in theirs]
        assert [w["context_shot_id"] for w in mine] == [w["context_shot_id"] for w in theirs]

    def test_the_frame_counts_match_per_shot(self) -> None:
        shots = self._meridian()
        mine = plan_windows(shots, shot_target=16, image_budget=36)
        theirs = self._source_windows(shots, shot_target=16, image_budget=36)
        # strict: a different WINDOW COUNT is itself a parity failure, and a lenient zip
        # would compare the common prefix and pass.
        for mine_window, their_window in zip(mine, theirs, strict=True):
            assert mine_window["frames"] == their_window["frames"]

    def test_the_tier_matches_the_source(self) -> None:
        import sys

        sys.path.insert(0, str(_SME / "lib"))
        import sme_common  # noqa: PLC0415

        assert tuple(tuple(pair) for pair in sme_common.FRAME_TIER) == FRAME_TIER


class TestReadingTheShotLaneArtifact:
    """What `lane_shots` has to translate, and what is silent if it does not.

    This is the adapter that would otherwise be its own node. Both of its translations
    fail quietly: a renumbered id makes every document land on the wrong shot, and a frame
    count read as seconds changes the tier, the packing and every sample time at once.
    """

    def test_frames_over_the_source_rate_become_seconds(self) -> None:
        """A 2-second shot at 30000/1001 is 60 frames. Reading the frame number as a
        second would make it a 60-SECOND shot — tier 3 instead of tier 1."""
        shots = lane_shots(even_lane_rows(3, seconds=2.0))
        assert [s["shot_id"] for s in shots] == [0, 1, 2]
        assert shots[0]["end_time"] == pytest.approx(2.0, abs=0.02)
        assert shots[1]["start_time"] == pytest.approx(2.0, abs=0.02)
        assert frames_for_shot(shots[0]) == 1

    def test_reading_the_frame_number_as_a_second_would_change_the_tier(self) -> None:
        """Pins WHY the conversion matters rather than only that it happens."""
        row = even_lane_rows(1, seconds=2.0)[0]
        raw_frames = row["timeRange"]["duration"]["value"]
        assert raw_frames > 12.0, raw_frames
        assert frames_for_shot(lane_shots([row])[0]) == 1
        assert frames_for_shot({"start_time": 0.0, "end_time": raw_frames}) == 3

    def test_the_id_is_payload_shot_index(self) -> None:
        rows = even_lane_rows(2)
        rows[0]["payload"]["shotIndex"] = 7
        rows[1]["payload"]["shotIndex"] = 3
        assert [s["shot_id"] for s in lane_shots(rows)] == [3, 7]

    def test_a_row_without_a_shot_index_is_refused_not_renumbered(self) -> None:
        rows = even_lane_rows(2)
        del rows[1]["payload"]["shotIndex"]
        with pytest.raises(ShotWindowPlanError, match="no payload.shotIndex"):
            lane_shots(rows)

    def test_a_duplicate_shot_index_is_refused(self) -> None:
        rows = even_lane_rows(2)
        rows[1]["payload"]["shotIndex"] = 0
        with pytest.raises(ShotWindowPlanError, match="twice"):
            lane_shots(rows)

    def test_rows_that_disagree_about_the_rate_are_refused(self) -> None:
        rows = even_lane_rows(2)
        rows[1]["timeRange"]["start_time"]["rate"] = 25.0
        rows[1]["timeRange"]["duration"]["rate"] = 25.0
        with pytest.raises(ShotWindowPlanError, match="disagree about the source rate"):
            lane_shots(rows)

    def test_a_row_with_no_rate_is_refused(self) -> None:
        """The layer's `range_bounds` coerces an absent rate to 1.0 — right for one
        transcript cue, wrong for a frame count."""
        rows = even_lane_rows(1)
        del rows[0]["timeRange"]["start_time"]["rate"]
        with pytest.raises(ShotWindowPlanError, match="no positive rate"):
            lane_shots(rows)

    def test_a_row_with_no_time_range_is_refused(self) -> None:
        rows = even_lane_rows(1)
        del rows[0]["timeRange"]
        with pytest.raises(ShotWindowPlanError, match="no usable OTIO timeRange"):
            lane_shots(rows)

    def test_an_empty_lane_is_refused(self) -> None:
        with pytest.raises(ShotWindowPlanError, match="no rows"):
            lane_shots([])


class TestChoosingBetweenTheArtifactAndTheInlineList:
    def test_the_artifact_path_plans_the_same_windows_as_the_inline_one(self) -> None:
        """The conversion is the only difference. If the two paths disagreed, the pipeline
        would draw different windows from the ones every test above pins."""
        inline = run(even_shots(20, duration=2.0), shotTarget=5, imageBudget=12)
        lane = run_lane(even_lane_rows(20, seconds=2.0), shotTarget=5, imageBudget=12)
        assert [w["shot_ids"] for w in lane["windows"]] == [
            w["shot_ids"] for w in inline["windows"]
        ]
        assert [w["context_shot_id"] for w in lane["windows"]] == [
            w["context_shot_id"] for w in inline["windows"]
        ]

    def test_the_artifact_wins_when_both_are_set(self) -> None:
        """shotsPath has a DEFAULT, so it would otherwise shadow an explicit reference —
        and the plan would silently be built over whatever happened to be on the input."""
        s3 = FakeS3()
        ctx = _ctx(
            {
                "framesPrefix": PREFIX,
                **GRID,
                "shots": put_artifact(s3, even_lane_rows(3)),
            }
        )
        ctx.s3 = s3
        data = handler.__wrapped__(ctx, NodeInput(data={"shots": even_shots(99)})).data
        assert data["shot_count"] == 3

    def test_neither_names_both_routes(self) -> None:
        with pytest.raises(ShotWindowPlanError, match="no 'shots' artifact reference"):
            handler.__wrapped__(_ctx({"framesPrefix": PREFIX, **GRID}), NodeInput(data={}))

    def test_an_unresolved_placeholder_is_reported_as_one(self) -> None:
        """The literal text is the whole diagnosis: the node it names is absent, spelled
        differently, or does not publish that output."""
        with pytest.raises(ShotWindowPlanError, match="literal placeholder"):
            handler.__wrapped__(
                _ctx(
                    {
                        "framesPrefix": PREFIX,
                        **GRID,
                        "shots": "{{nodes.shot_detect.output.shots}}",
                    }
                ),
                NodeInput(data={}),
            )

    def test_a_reference_without_a_uri_is_refused(self) -> None:
        with pytest.raises(ShotWindowPlanError, match="no 'uri'"):
            handler.__wrapped__(
                _ctx({"framesPrefix": PREFIX, **GRID, "shots": {"total_items": 9}}),
                NodeInput(data={}),
            )

    def test_a_json_encoded_reference_is_accepted(self) -> None:
        """A `{{...}}` substitution into a text field arrives JSON-encoded, not as a
        dict."""
        s3 = FakeS3()
        reference = put_artifact(s3, even_lane_rows(4))
        ctx = _ctx({"framesPrefix": PREFIX, **GRID, "shots": json.dumps(reference)})
        ctx.s3 = s3
        assert handler.__wrapped__(ctx, NodeInput(data={})).data["shot_count"] == 4


class TestHandlerOutput:
    def test_slots_are_contiguous_and_in_window_order(self) -> None:
        """The slot keys are the prompt's `frames.fN`, and the labels depend on the order.
        A gap or a repeat misattributes every image after it."""
        data = run(even_shots(20), shotTarget=5, imageBudget=12)
        for window in data["windows"]:
            slots = [frame["slot"] for frame in window["frames"]]
            assert slots == [f"f{i}" for i in range(len(slots))]

    def test_the_context_frames_come_first_and_are_labelled_context(self) -> None:
        data = run(even_shots(20), shotTarget=5, imageBudget=12)
        second = data["windows"][1]
        assert second["frames"][0]["role"] == "CONTEXT"
        assert second["frames"][0]["shot_id"] == second["context_shot_id"]
        assert "[CONTEXT]" in second["frames"][0]["label"]
        assert all(f["role"] == "REQUIRED" for f in second["frames"][1:])

    def test_the_first_window_has_no_context_frames(self) -> None:
        data = run(even_shots(20), shotTarget=5, imageBudget=12)
        first = data["windows"][0]
        assert first["context_shot_id"] is None
        assert all(frame["role"] == "REQUIRED" for frame in first["frames"])

    def test_every_frame_carries_an_addressable_uri(self) -> None:
        data = run(even_shots(8))
        for window in data["windows"]:
            for frame in window["frames"]:
                assert frame["s3_uri"].startswith(PREFIX + "/frame_")
                assert frame["s3_uri"].endswith(".jpg")
                assert frame["frame_ordinal"] >= 1

    def test_required_shot_ids_is_the_exact_set_the_prompt_must_report(self) -> None:
        data = run(even_shots(20), shotTarget=5, imageBudget=12)
        for window in data["windows"]:
            assert window["required_shot_ids"] == ",".join(str(s) for s in window["shot_ids"])

    def test_the_label_names_its_own_shot(self) -> None:
        data = run(even_shots(6))
        for frame in data["windows"][0]["frames"]:
            assert f"shot_id {frame['shot_id']} " in frame["label"]

    def test_totals_are_reported(self) -> None:
        data = run(even_shots(30), shotTarget=10, imageBudget=30)
        assert data["shot_count"] == 30
        assert data["window_count"] == len(data["windows"])
        assert data["frame_total"] == sum(len(w["frames"]) for w in data["windows"])

    def test_shots_are_sorted_before_planning(self) -> None:
        """A lane arriving out of order would otherwise produce windows of
        non-consecutive shots, and a context shot that did not precede anything."""
        shots = even_shots(6)
        data = run(list(reversed(shots)))
        covered = [sid for w in data["windows"] for sid in w["shot_ids"]]
        assert covered == [0, 1, 2, 3, 4, 5]


class TestRefusals:
    def test_a_budget_past_the_prompt_ceiling_is_refused(self) -> None:
        """The prompt declares 40 frame slots. Refused here, not truncated there."""
        with pytest.raises(ShotWindowPlanError, match=str(PROMPT_FRAME_CEILING)):
            run(even_shots(4), imageBudget=PROMPT_FRAME_CEILING + 1)

    def test_a_missing_frames_prefix_is_refused(self) -> None:
        with pytest.raises(ShotWindowPlanError, match="framesPrefix"):
            handler.__wrapped__(
                _ctx({"framesPrefix": "", "extractedFps": 4}),
                NodeInput(data={"shots": even_shots(2)}),
            )

    def test_a_non_s3_frames_prefix_is_refused(self) -> None:
        with pytest.raises(ShotWindowPlanError, match="s3://"):
            handler.__wrapped__(
                _ctx({"framesPrefix": "/tmp/frames", "extractedFps": 4}),
                NodeInput(data={"shots": even_shots(2)}),
            )

    def test_a_missing_fps_is_refused_rather_than_defaulted(self) -> None:
        """Guessing the grid addresses the wrong pictures, and the answer still looks
        plausible — which is why this cannot have a default."""
        with pytest.raises(ShotWindowPlanError, match="extractedFps"):
            handler.__wrapped__(
                _ctx({"framesPrefix": PREFIX, "extractedFps": 0}),
                NodeInput(data={"shots": even_shots(2)}),
            )

    def test_the_pitch_is_required_rather_than_defaulted(self) -> None:
        """A default of 300 would be right for most runs and wrong without saying so for
        the rest, which is the worst of the three outcomes."""
        config = {"framesPrefix": PREFIX, "extractedFps": 4, "ordinalMargin": 8}
        with pytest.raises(ShotWindowPlanError, match="extractWindowSeconds is required"):
            handler.__wrapped__(_ctx(config), NodeInput(data={"shots": even_shots(2)}))

    def test_the_margin_is_required_rather_than_defaulted_to_eight(self) -> None:
        """A copy of the producer's constant living here is a second place it can drift."""
        config = {"framesPrefix": PREFIX, "extractedFps": 4, "extractWindowSeconds": 300}
        with pytest.raises(ShotWindowPlanError, match="ordinalMargin is required"):
            handler.__wrapped__(_ctx(config), NodeInput(data={"shots": even_shots(2)}))

    def test_a_zero_margin_is_a_value_not_an_omission(self) -> None:
        """A producer that reserves nothing is legitimate, so zero must survive the
        required-ness check that a missing value does not."""
        data = run(even_shots(4), ordinalMargin=0)
        assert data["ordinal_margin"] == 0

    @pytest.mark.parametrize(
        ("field", "producer"),
        [
            ("extractedFps", "extracted_fps"),
            ("extractWindowSeconds", "window_seconds"),
            ("ordinalMargin", "ordinal_margin"),
        ],
    )
    def test_an_unresolved_placeholder_names_the_producer_version(
        self, field: str, producer: str
    ) -> None:
        """What a pipeline wiring this node behind frame-extract-plan 1.0.0 actually gets:
        the literal `{{...}}` passed through. Refused by name so the reader is sent to the
        node version rather than to the value."""
        config = {
            "framesPrefix": PREFIX,
            **GRID,
            field: f"{{{{nodes.extract_plan.output.{producer}}}}}",
        }
        with pytest.raises(ShotWindowPlanError, match="did not.*resolve|placeholder"):
            handler.__wrapped__(_ctx(config), NodeInput(data={"shots": even_shots(2)}))

    def test_a_missing_shot_list_is_refused(self) -> None:
        with pytest.raises(ShotWindowPlanError, match="no shot list"):
            handler.__wrapped__(
                _ctx({"framesPrefix": PREFIX, **GRID}),
                NodeInput(data={"nothing": []}),
            )

    def test_rows_without_a_shot_id_are_refused(self) -> None:
        with pytest.raises(ShotWindowPlanError, match="shot_id"):
            handler.__wrapped__(
                _ctx({"framesPrefix": PREFIX, **GRID}),
                NodeInput(data={"shots": [{"start_time": 0, "end_time": 1}]}),
            )

    def test_a_custom_shots_path_is_honoured(self) -> None:
        config = {"framesPrefix": PREFIX, **GRID, "shotsPath": "lane.rows"}
        out = handler.__wrapped__(_ctx(config), NodeInput(data={"lane": {"rows": even_shots(4)}}))
        assert out.data["shot_count"] == 4


# ---------------------------------------------------------------------------
# The transcript slice (2.1.0)
# ---------------------------------------------------------------------------


def cue(start: Any, end: Any, text: str, speaker: str | None = "spk_0") -> dict[str, Any]:
    """A cue in the shape `load-output` emits — times as STRINGS, as JSON carries them."""
    row: dict[str, Any] = {"start_time": start, "end_time": end, "text": text}
    if speaker is not None:
        row["speaker_id"] = speaker
    return row


class TestParsingTheTwoTimeSpellings:
    """`load-output`'s `timeFormat` decides which arrives, and BOTH have to place.

    `hms` is the DEFAULT, so a pipeline that does not think about the setting gets
    `"00:12:34.500"`. Reading that as a float raises — loud — but it is also exactly the
    string a careless parse reduces to 0, putting a cue at the top of the programme.
    """

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("00:12:34.500", 754.5),
            ("12:34.500", 754.5),
            ("34.500", 34.5),
            ("754.500", 754.5),
            ("00:00:00.000", 0.0),
            ("01:00:00", 3600.0),
            (754.5, 754.5),
            (12, 12.0),
        ],
    )
    def test_both_formats_land_on_the_same_second(self, raw: Any, expected: float) -> None:
        assert parse_seconds(raw) == pytest.approx(expected)

    @pytest.mark.parametrize("raw", [None, "", "   ", "not a time", "1:2:3:4", {}, [], True])
    def test_an_unusable_value_is_none_rather_than_zero(self, raw: Any) -> None:
        """Zero is a POSITION. Coercing an unparseable time to it would place the cue at
        the top of the programme, inside the first window, where it reads as real."""
        assert parse_seconds(raw) is None


class TestNormalizingTheTranscript:
    def test_the_json_string_is_the_normal_route(self) -> None:
        """`output.transcript` is a STRING and not an array — deliberately, so it stays
        valid JSON inside a compiled prompt."""
        rows = transcript_cues(json.dumps([cue("0.0", "1.0", "hello")]))
        assert rows == [{"start": 0.0, "end": 1.0, "speaker": "spk_0", "text": "hello"}]

    def test_a_skipped_run_emits_an_empty_array_and_that_is_not_an_error(self) -> None:
        assert transcript_cues("[]") == []

    @pytest.mark.parametrize("absent", [None, "", "   ", {}])
    def test_absent_is_a_legitimate_configuration(self, absent: Any) -> None:
        """The whole feature is optional: no transcript must plan exactly as 2.0.0 did."""
        assert transcript_cues(absent) == []

    def test_cues_are_sorted_by_time_not_by_document_order(self) -> None:
        rows = transcript_cues([cue("5.0", "6.0", "second"), cue("1.0", "2.0", "first")])
        assert [row["text"] for row in rows] == ["first", "second"]

    def test_a_cue_with_no_usable_start_is_dropped(self) -> None:
        """It cannot be placed in any window, and placing it at 0 would be a guess."""
        assert transcript_cues([cue(None, "1.0", "untimed")]) == []

    def test_a_cue_with_no_text_is_dropped(self) -> None:
        assert transcript_cues([cue("0.0", "1.0", "   ")]) == []

    def test_a_missing_end_becomes_a_zero_length_cue_rather_than_a_drop(self) -> None:
        rows = transcript_cues([{"start_time": "4.0", "text": "point"}])
        assert rows == [{"start": 4.0, "end": 4.0, "speaker": "", "text": "point"}]

    def test_the_plain_start_end_spelling_is_accepted(self) -> None:
        """A hand-built list, or an upstream that is not `load-output`."""
        rows = transcript_cues([{"start": 1.0, "end": 2.0, "text": "x", "speaker": "s"}])
        assert rows == [{"start": 1.0, "end": 2.0, "speaker": "s", "text": "x"}]

    def test_an_unresolved_placeholder_is_refused_by_name(self) -> None:
        """NOT read as empty. It means a transcript was intended and did not arrive — the
        node it names is absent, spelled differently, or publishes no such output."""
        with pytest.raises(ShotWindowPlanError, match="did not resolve"):
            transcript_cues("{{nodes.load_transcript.output.transcript}}")

    def test_unparseable_json_is_refused(self) -> None:
        with pytest.raises(ShotWindowPlanError, match="not valid JSON"):
            transcript_cues("{not json")

    def test_the_whole_node_output_instead_of_the_field_is_named(self) -> None:
        """A plausible miswiring: `{{nodes.load_transcript.output}}` is an object."""
        with pytest.raises(ShotWindowPlanError, match="array of cues, got an object"):
            transcript_cues({"transcript": "[]"})

    def test_a_word_level_document_is_refused_rather_than_rendered(self) -> None:
        with pytest.raises(ShotWindowPlanError, match="segmentsPath"):
            transcript_cues([cue("0.0", "0.1", "w")] * (MAX_TRANSCRIPT_CUES + 1))


class TestSelectingCuesForAWindow:
    CUES = transcript_cues(
        [
            cue("0.0", "5.0", "before"),
            cue("9.5", "10.5", "straddles the start"),
            cue("12.0", "13.0", "inside"),
            cue("19.5", "20.5", "straddles the end"),
            cue("30.0", "31.0", "after"),
        ]
    )

    def test_a_cue_crossing_the_boundary_is_kept(self) -> None:
        """Overlap, not containment. THE defining choice of the slice: the cue running
        across a cut is the one that says the action did not stop, and a containment test
        drops precisely those — leaving only the evidence that agrees with the pictures.
        Measured: 23 of 82 boundaries on the screener have a sentence straddling them."""
        picked = [c["text"] for c in cues_in_span(self.CUES, 10.0, 20.0)]
        assert picked == ["straddles the start", "inside", "straddles the end"]

    def test_cues_outside_the_span_are_left_out(self) -> None:
        picked = [c["text"] for c in cues_in_span(self.CUES, 10.0, 20.0)]
        assert "before" not in picked and "after" not in picked

    def test_a_touching_cue_is_kept(self) -> None:
        """At the window edge that cue is the one spoken over the cut."""
        assert [c["text"] for c in cues_in_span(self.CUES, 5.0, 9.5)] == [
            "before",
            "straddles the start",
        ]

    def test_a_silent_span_selects_nothing_and_does_not_fail(self) -> None:
        """Measured: scenes 6/7/8 of the screener (154-159.75 s) contain zero sentences —
        a silent montage. A span with no speech is ordinary, not an error."""
        assert cues_in_span(self.CUES, 22.0, 29.0) == []


class TestRenderingTheBlock:
    def test_the_time_format_matches_the_frame_labels_exactly(self) -> None:
        """Not a style choice: the model aligns a cue to a shot by comparing the two, and
        `_label` writes `{start:.2f}s`. Two formats would make that comparison guesswork."""
        rendered = render_transcript(transcript_cues([cue("1.5", "2.25", "hi", "spk_1")]))
        assert rendered == "[1.50s -> 2.25s] spk_1: hi"

    def test_context_dialogue_is_marked(self) -> None:
        """So the model can use the dialogue over the context shot to judge the first
        required shot while still knowing it must not report a document for it."""
        rows = transcript_cues([cue("1.0", "2.0", "ctx"), cue("6.0", "7.0", "req")])
        lines = render_transcript(rows, context_end=5.0).splitlines()
        assert "[CONTEXT]" in lines[0] and "[CONTEXT]" not in lines[1]

    def test_the_first_window_marks_nothing_as_context(self) -> None:
        rows = transcript_cues([cue("1.0", "2.0", "a")])
        assert "[CONTEXT]" not in render_transcript(rows, context_end=None)

    def test_an_unassigned_speaker_is_reported_not_invented(self) -> None:
        """Diarization that failed to assign a turn is a fact about the transcript; a
        made-up label would group two voices into one."""
        rows = transcript_cues([cue("1.0", "2.0", "x", speaker=None)])
        assert render_transcript(rows) == "[1.00s -> 2.00s] speaker?: x"

    def test_no_cues_render_an_empty_string(self) -> None:
        assert render_transcript([]) == ""


class TestTheTranscriptOnTheWindows:
    #: Four 10 s shots, so window packing is predictable and the spans are obvious.
    SHOTS = [make_shot(i, i * 10.0, (i + 1) * 10.0) for i in range(4)]

    def test_each_window_carries_only_what_is_heard_over_its_own_span(self) -> None:
        spoken = json.dumps(
            [
                cue("1.0", "2.0", "in shot 0"),
                cue("21.0", "22.0", "in shot 2"),
            ]
        )
        data = run(self.SHOTS, shotTarget=2, transcript=spoken)
        first, second = data["windows"][0], data["windows"][1]
        assert "in shot 0" in first["transcript"] and "in shot 2" not in first["transcript"]
        assert "in shot 2" in second["transcript"]

    def test_the_span_reaches_back_over_the_context_shot(self) -> None:
        """What makes "this continues the conversation" answerable at all: window 1 is
        judged against shot 1, so the dialogue over shot 1 has to be in window 1's block.
        Marked [CONTEXT] because no document may be reported for that shot."""
        spoken = json.dumps([cue("11.0", "12.0", "over the context shot")])
        data = run(self.SHOTS, shotTarget=2, transcript=spoken)
        second = data["windows"][1]
        assert second["context_shot_id"] == 1
        assert "over the context shot" in second["transcript"]
        assert "[CONTEXT]" in second["transcript"]

    def test_the_window_reports_its_own_span_and_cue_count(self) -> None:
        spoken = json.dumps([cue("1.0", "2.0", "a"), cue("3.0", "4.0", "b")])
        window = run(self.SHOTS, shotTarget=2, transcript=spoken)["windows"][0]
        assert window["start_time"] == 0.0
        assert window["end_time"] == 20.0
        assert window["transcript_cue_count"] == 2

    def test_no_transcript_leaves_an_empty_string_not_a_missing_key(self) -> None:
        """The prompt segment is conditional on the slot; an empty block renders nothing
        and the judgement is 2.0.0's. A MISSING key would make `{{transcript}}` an
        unresolved reference instead."""
        data = run(self.SHOTS, shotTarget=2)
        assert all(window["transcript"] == "" for window in data["windows"])
        assert all(window["transcript_cue_count"] == 0 for window in data["windows"])

    def test_the_totals_report_what_was_windowed(self) -> None:
        """`windows_with_speech` is the number to read first: zero of N against a non-empty
        source transcript means the two timebases disagree."""
        spoken = json.dumps([cue("1.0", "2.0", "a"), cue("21.0", "22.0", "b")])
        data = run(self.SHOTS, shotTarget=2, transcript=spoken)
        assert data["transcript_cue_count"] == 2
        assert data["windows_with_speech"] == 2

    def test_a_straddling_cue_is_counted_in_both_windows_it_is_heard_in(self) -> None:
        """`transcript_cues_windowed` can exceed the source count, and that is correct:
        a sentence crossing a window edge is evidence in both windows."""
        spoken = json.dumps([cue("19.5", "20.5", "across the edge")])
        data = run(self.SHOTS, shotTarget=2, transcript=spoken)
        assert data["transcript_cue_count"] == 1
        assert data["transcript_cues_windowed"] == 2

    def test_an_hms_transcript_places_on_the_same_shots_as_a_seconds_one(self) -> None:
        """`timeFormat` is a `load-output` setting this node must not be sensitive to."""
        as_seconds = json.dumps([cue("21.000", "22.000", "spoken")])
        as_hms = json.dumps([cue("00:00:21.000", "00:00:22.000", "spoken")])
        windows_s = run(self.SHOTS, shotTarget=2, transcript=as_seconds)["windows"]
        windows_h = run(self.SHOTS, shotTarget=2, transcript=as_hms)["windows"]
        assert [w["transcript"] for w in windows_s] == [w["transcript"] for w in windows_h]

    def test_an_oversized_window_block_is_refused_rather_than_truncated(self) -> None:
        """Same rule as the image budget: a dropped cue is a boundary judged on evidence
        nobody knows is missing. The plan carries every window, so the block multiplies by
        the window count and would overflow the step payload."""
        words = "x" * 200
        flood = json.dumps(
            [cue(f"{i * 0.01:.2f}", f"{i * 0.01 + 0.01:.2f}", words) for i in range(400)]
        )
        with pytest.raises(ShotWindowPlanError, match="byte ceiling"):
            run(self.SHOTS, shotTarget=2, transcript=flood)

    def test_the_measured_window_is_an_order_of_magnitude_inside_the_ceiling(self) -> None:
        """The screener's median window: 33 cues, 183 words, ~1.1 KB against 24 KB."""
        spoken = json.dumps(
            [
                cue(f"{i * 0.5:.2f}", f"{i * 0.5 + 0.4:.2f}", "five or so words here")
                for i in range(33)
            ]
        )
        window = run(self.SHOTS, shotTarget=2, transcript=spoken)["windows"][0]
        assert len(window["transcript"].encode("utf-8")) < MAX_WINDOW_TRANSCRIPT_BYTES / 10


class TestManifestAgreesWithTheCode:
    def test_the_ceiling_matches_the_declared_maximum(self) -> None:
        """Two statements of one number drift. The parameter's maximum and the code's
        refusal must be the same value or one of them is decoration.

        Read from `parameters`, which is what an author writes: `config_schema` is
        DERIVED from it by the platform and is not a manifest key, so asserting against
        a hand-written copy would be asserting against the wrong artifact.
        """
        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        budget = next(p for p in manifest["parameters"] if p["name"] == "imageBudget")
        assert budget["max"] == PROMPT_FRAME_CEILING

    def test_it_is_not_map_eligible(self) -> None:
        """It plans the WHOLE lane: a window needs the shot before it, so a node that saw
        one chunk could not produce a context shot at all."""
        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        assert manifest["map_compatible"] is False
        assert manifest["write_scope"] == "read_only"


def test_the_handler_has_no_provider_sdk_imports() -> None:
    """Pure arithmetic: no S3, no model, no provider SDK. The grid is reconstructed from
    three published numbers, so a time becomes a key without a listing — which is what
    keeps this testable offline."""
    source = Path(handler_module.__file__).read_text()
    for forbidden in ("bedrock", "anthropic", "openai.", "boto3"):
        assert forbidden not in source.lower(), forbidden
