"""Tests for ``frame-extract-plan`` (the extraction fan-out).

The property that matters most, and the only one whose violation is silent, is that two
windows can never claim the same frame ordinal. Everything else fails loudly; overlapping
ordinals make one window overwrite another's frames and the lane comes out describing a
shorter video with no error anywhere.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

_SRC = Path(__file__).resolve().parent.parent / "src"
_LAYER = (
    Path(__file__).resolve().parents[4] / "layers" / "node-middleware-python" / "python"
)
for path in (str(_LAYER), str(_SRC)):
    if path not in sys.path:
        sys.path.insert(0, path)

from handler import (  # noqa: E402
    DEFAULT_FPS,
    DEFAULT_WINDOW_SECONDS,
    MAX_WINDOWS,
    ORDINAL_MARGIN,
    FrameExtractPlanError,
    build_windows,
    first_frame_index,
    handler,
    resolve_duration_seconds,
)

BUCKET = "data-bucket"


@dataclass
class FakeContext:
    config: dict = field(default_factory=dict)
    logger: Any = None
    data_bucket: str = BUCKET
    execution_prefix: str = "executions/t-1/p-1/e-1"
    tenant_id: str = "t-1"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    node_id: str = "frame-extract-plan"
    instance_id: str = "n-1"
    version: str = "1.2.0"
    node_run_id: str = "nr-1"
    s3: Any = None
    #: The middleware-resolved subject. Present on every real run whose asset has a
    #: representation matching the manifest's accepts.
    subject: Any = None
    subject_asset_ids: list = field(default_factory=list)


@dataclass
class FakeInput:
    data: dict = field(default_factory=dict)


def _run(config: dict, data: dict | None = None, subject: Any = None):
    ctx = FakeContext(config=config, logger=MagicMock(), subject=subject)
    return handler.__wrapped__(ctx, FakeInput(data=data or {}))


# ---------------------------------------------------------------------------
# The ordinal contract — the one that fails silently
# ---------------------------------------------------------------------------


class TestOrdinalBlocksCannotCollide:
    def test_blocks_are_absolute_time_based(self):
        """Not cumulative. An independent invocation cannot know how many frames the
        previous one actually produced, so the numbering must not depend on it."""
        assert first_frame_index(0.0, 4.0) == 0
        assert first_frame_index(300.0, 4.0) == 1200
        assert first_frame_index(600.0, 4.0) == 2400

    def test_each_window_adds_its_margin(self):
        """The margin is what stops a window that ran one frame long from overwriting the
        next window's first frame."""
        assert first_frame_index(300.0, 4.0, window_index=1) == 1200 + ORDINAL_MARGIN
        assert first_frame_index(600.0, 4.0, window_index=2) == 2400 + 2 * ORDINAL_MARGIN

    def test_it_floors_rather_than_rounding(self):
        """Rounding would let two windows half a frame apart claim the same start.

        Floor is monotonic in start_seconds, which is the property that matters.
        """
        assert first_frame_index(0.6, 4.0) == 2
        assert first_frame_index(0.9, 4.0) == 3

    def test_every_window_owns_a_strictly_increasing_block(self):
        windows = build_windows(3_600.0, fps=4.0, window_seconds=300.0)
        starts = [w["first_frame_index"] for w in windows]
        assert starts == sorted(starts)
        assert len(starts) == len(set(starts))

    def test_no_block_can_reach_into_the_next(self):
        """THE assertion. A window's expected count must fit inside its own block, or a
        window that ran slightly long would overwrite the next window's first frames."""
        windows = build_windows(3_600.0, fps=4.0, window_seconds=300.0)
        for current, following in pairwise(windows):
            reserved = following["first_frame_index"] - current["first_frame_index"]
            assert current["expected_frame_count"] < reserved, (
                f"window {current['window_index']} expects "
                f"{current['expected_frame_count']} frames but only owns {reserved} — a "
                "window that ran one frame long would overwrite the next window's first frame"
            )

    def test_it_holds_at_a_non_integral_window_size(self):
        """A window size that is not a whole number of frames is where an off-by-one lives."""
        windows = build_windows(1_000.0, fps=4.0, window_seconds=37.5)
        for current, following in pairwise(windows):
            reserved = following["first_frame_index"] - current["first_frame_index"]
            assert current["expected_frame_count"] < reserved

    def test_it_holds_at_a_fractional_rate(self):
        windows = build_windows(600.0, fps=2.5, window_seconds=100.0)
        for current, following in pairwise(windows):
            reserved = following["first_frame_index"] - current["first_frame_index"]
            assert current["expected_frame_count"] < reserved


class TestTheWindowsTileTheAsset:
    def test_a_short_asset_is_one_window(self):
        windows = build_windows(120.0, window_seconds=300.0)
        assert len(windows) == 1
        assert windows[0]["start_seconds"] == 0.0
        assert windows[0]["duration_seconds"] == 120.0

    def test_windows_are_contiguous_with_no_gap_or_overlap(self):
        """A gap silently drops content; an overlap extracts the same content twice, and a
        duplicated frame is a zero-distance pair the detector reads as a static shot."""
        windows = build_windows(1_000.0, window_seconds=300.0)
        for current, following in pairwise(windows):
            assert pytest.approx(
                current["start_seconds"] + current["duration_seconds"]
            ) == following["start_seconds"]

    def test_they_cover_the_duration_exactly(self):
        windows = build_windows(1_000.0, window_seconds=300.0)
        assert pytest.approx(sum(w["duration_seconds"] for w in windows)) == 1_000.0

    def test_the_last_window_is_short_rather_than_padded(self):
        """An over-long final window asks ffmpeg to decode past the end of the stream,
        which succeeds, produces nothing, and muddies the frame accounting."""
        windows = build_windows(700.0, window_seconds=300.0)
        assert windows[-1]["duration_seconds"] == pytest.approx(100.0)

    def test_indices_are_dense_and_ordered(self):
        windows = build_windows(1_000.0, window_seconds=300.0)
        assert [w["window_index"] for w in windows] == list(range(len(windows)))

    def test_a_two_hour_asset_is_a_reasonable_number_of_invocations(self):
        """The ceiling this node exists to remove. 2h at the default is 24 windows, well
        inside the Map iteration and concurrency limits."""
        windows = build_windows(7_200.0, window_seconds=DEFAULT_WINDOW_SECONDS)
        assert len(windows) == 24

    def test_a_six_hour_asset_plans_without_complaint(self):
        """'2 hours isn't acceptable' — so this is the case that must simply work."""
        windows = build_windows(21_600.0, window_seconds=DEFAULT_WINDOW_SECONDS)
        assert len(windows) == 72
        assert windows[-1]["first_frame_index"] > 0


class TestTheGuards:
    @pytest.mark.parametrize("bad", [0, -1])
    def test_a_non_positive_duration_is_refused(self, bad):
        with pytest.raises(FrameExtractPlanError, match="duration_seconds"):
            build_windows(bad)

    @pytest.mark.parametrize("bad", [0, -5])
    def test_a_non_positive_window_is_refused(self, bad):
        with pytest.raises(FrameExtractPlanError, match="window_seconds"):
            build_windows(600.0, window_seconds=bad)

    def test_a_non_positive_rate_is_refused(self):
        with pytest.raises(FrameExtractPlanError, match="fps"):
            build_windows(600.0, fps=0)

    def test_an_absurd_window_count_is_refused_as_a_unit_error(self):
        """The realistic cause is a duration reported in MILLISECONDS. Fanning out a
        thousand invocations against an unchecked number is the worse outcome."""
        with pytest.raises(FrameExtractPlanError, match="milliseconds"):
            build_windows(MAX_WINDOWS * DEFAULT_WINDOW_SECONDS + 1.0)

    def test_a_negative_start_is_refused(self):
        with pytest.raises(FrameExtractPlanError, match="start_seconds"):
            first_frame_index(-1.0, 4.0)


class TestDurationResolution:
    def test_config_wins(self):
        assert resolve_duration_seconds({"durationSeconds": 42}, {"technical": {"duration_seconds": 9}}) == 42.0

    def test_the_upstream_technical_block_is_used(self):
        """What `mediaconvert-proxy-finalize` reports, and the reason this node sits after
        it rather than probing the media itself."""
        assert resolve_duration_seconds({}, {"technical": {"duration_seconds": 88.5}}) == 88.5

    def test_the_snake_and_camel_spellings_are_both_read(self):
        assert resolve_duration_seconds({}, {"technical": {"durationSeconds": 12}}) == 12.0

    def test_a_top_level_duration_is_read(self):
        assert resolve_duration_seconds({}, {"duration_seconds": 7}) == 7.0

    def test_no_duration_anywhere_is_refused_rather_than_guessed(self):
        """A wrong duration does not fail — it truncates the asset or fans out past its
        end — so there is no safe default."""
        with pytest.raises(FrameExtractPlanError, match="no duration"):
            resolve_duration_seconds({}, {})

    def test_a_zero_duration_is_refused(self):
        with pytest.raises(FrameExtractPlanError):
            resolve_duration_seconds({"durationSeconds": 0}, {})

    def test_a_non_numeric_duration_is_refused_by_name(self):
        with pytest.raises(FrameExtractPlanError, match="not a number"):
            resolve_duration_seconds({"durationSeconds": "soon"}, {})


# ---------------------------------------------------------------------------
# The handler
# ---------------------------------------------------------------------------


class TestThePlanItEmits:
    def _plan(self, **config):
        merged = {"assetId": "a-1", "sourceUri": "s3://b/proxy.mp4"}
        merged.update(config)
        return _run(merged, {"technical": {"duration_seconds": 1_000.0}})

    def test_the_windows_are_the_map_items(self):
        out = self._plan()
        assert out.data["window_count"] == len(out.data["windows"])
        assert out.data["window_count"] == 4

    def test_every_window_carries_what_the_processor_needs_alone(self):
        """A map iteration sees ONE item, not the envelope — so everything
        `extract-frames` needs has to be on the item itself."""
        out = self._plan()
        for window in out.data["windows"]:
            assert set(window) >= {
                "window_index",
                "start_seconds",
                "duration_seconds",
                "first_frame_index",
                "fps",
                "source_uri",
                "asset_id",
                "output_prefix",
            }

    def test_every_window_shares_ONE_output_prefix(self):
        """If windows wrote to different prefixes, shot-plan would list a fraction of the
        grid and the lane would describe a shorter video than the one that ran."""
        out = self._plan()
        prefixes = {w["output_prefix"] for w in out.data["windows"]}
        assert len(prefixes) == 1

    def test_the_reported_prefix_matches_the_windows(self):
        """shot-plan is wired from THIS node, because after a fan-out the map's own output
        is a manifest rather than a prefix."""
        out = self._plan()
        assert out.data["frames_prefix"].startswith(f"s3://{BUCKET}/")
        assert out.data["frames_prefix"].endswith("/")
        assert out.data["windows"][0]["output_prefix"] in out.data["frames_prefix"]

    def test_the_rate_defaults_to_the_calibration_constant(self):
        out = self._plan()
        assert out.data["extracted_fps"] == DEFAULT_FPS
        assert out.data["grid_is_calibrated"] is True

    def test_a_coarser_rate_is_reported_as_uncalibrated(self):
        out = self._plan(fps=1)
        assert out.data["grid_is_calibrated"] is False

    def test_the_expected_total_is_the_sum_of_the_windows(self):
        out = self._plan()
        assert out.data["expected_frame_count"] == sum(
            w["expected_frame_count"] for w in out.data["windows"]
        )

    def test_the_source_is_taken_from_the_upstream_when_unset(self):
        out = _run(
            {"assetId": "a-1"},
            {"output_location": "s3://b/p.mp4", "technical": {"duration_seconds": 100.0}},
        )
        assert out.data["source_uri"] == "s3://b/p.mp4"
        assert all(w["source_uri"] == "s3://b/p.mp4" for w in out.data["windows"])

    def test_a_missing_asset_id_is_refused(self):
        with pytest.raises(FrameExtractPlanError, match="assetId"):
            _run({"sourceUri": "s3://b/p.mp4"}, {"technical": {"duration_seconds": 100.0}})

    def test_a_missing_source_is_refused(self):
        with pytest.raises(FrameExtractPlanError, match="no source video"):
            _run({"assetId": "a-1"}, {"technical": {"duration_seconds": 100.0}})

    def test_an_override_prefix_reaches_every_window(self):
        out = self._plan(outputPrefix="custom/frames/a-1")
        assert all(w["output_prefix"] == "custom/frames/a-1" for w in out.data["windows"])


# ---------------------------------------------------------------------------
# The addressing contract (1.1.0) — the half that used to be internal
# ---------------------------------------------------------------------------


class TestItPublishesWhatAnAddressingConsumerNeeds:
    """``shot-plan`` lists the prefix; ``shot-window-plan`` does arithmetic on it.

    The second one cannot work from the rate alone: it needs the window pitch and the
    per-window margin too, and 1.0.0 published neither. The failure mode is the reason
    these are tests and not a comment — a consumer holding its own copy of the margin
    addresses a reserved gap or a frame from earlier in the programme, and neither the
    wrong picture nor the missing one is reported as a wrong number anywhere.
    """

    def _plan(self, **config):
        merged = {"assetId": "a-1", "sourceUri": "s3://b/proxy.mp4"}
        merged.update(config)
        return _run(merged, {"technical": {"duration_seconds": 1_000.0}})

    def test_the_pitch_and_the_margin_are_both_reported(self):
        out = self._plan()
        assert out.data["window_seconds"] == DEFAULT_WINDOW_SECONDS
        assert out.data["ordinal_margin"] == ORDINAL_MARGIN

    def test_the_reported_pitch_is_the_one_actually_used(self):
        """Not the default. A consumer reconstructing the map against the default while
        the plan ran on 120 s would mis-place every frame after the first window."""
        out = self._plan(windowSeconds=120)
        assert out.data["window_seconds"] == 120.0
        assert len(out.data["windows"]) == 9

    def test_the_published_numbers_reproduce_every_first_frame_index(self):
        """The whole point: ``window_seconds`` + ``ordinal_margin`` + ``extracted_fps``
        are sufficient to re-derive the numbering, with nothing left implicit."""
        out = self._plan()
        pitch = out.data["window_seconds"]
        margin = out.data["ordinal_margin"]
        fps = out.data["extracted_fps"]
        for window in out.data["windows"]:
            index = window["window_index"]
            assert window["first_frame_index"] == int(index * pitch * fps) + index * margin

    def test_a_consumer_without_the_margin_addresses_the_wrong_frame(self):
        """The 1.0.0 defect, stated as an arithmetic fact rather than a story.

        Flat ``round(t * fps) + 1`` lands ``window_index * margin`` short. At the default
        4 fps that is 2 seconds of programme per window boundary, so by the tenth window
        a time is addressed 20 seconds early — or, when the shortfall lands inside the
        reserved gap, at a key that was never written.
        """
        out = self._plan(durationSeconds=3300.0)
        fps = out.data["extracted_fps"]
        margin = out.data["ordinal_margin"]
        window = out.data["windows"][6]
        start = window["start_seconds"]

        flat = int(round(start * fps)) + 1
        correct = window["first_frame_index"] + 1

        assert correct - flat == window["window_index"] * margin
        assert (correct - flat) / fps == pytest.approx(12.0)

    def test_the_reserved_gaps_are_where_the_screener_run_died(self):
        """Regression anchor for the real failure: a 55-minute screener at 4 fps with
        300 s windows reported ``Failed to download .../frame_007248.jpg``.

        7248 is not a frame. It is the last ordinal of the sixth gap — reserved by the
        margin, never written by ffmpeg — and the only way to ask for it is to compute an
        ordinal without knowing the margin exists.
        """
        out = self._plan(durationSeconds=3300.0)
        margin = out.data["ordinal_margin"]
        written: set[int] = set()
        for window in out.data["windows"]:
            first = window["first_frame_index"] + 1
            written.update(range(first, first + window["expected_frame_count"]))

        assert 7248 not in written
        gaps = sorted(set(range(1, max(written) + 1)) - written)
        assert gaps[:8] == [1201, 1202, 1203, 1204, 1205, 1206, 1207, 1208]
        assert len(gaps) == margin * (len(out.data["windows"]) - 1)
        assert 7248 in gaps


# ---------------------------------------------------------------------------
# Source resolution — what removed the pipeline's MediaConvert leg
# ---------------------------------------------------------------------------


@dataclass
class _FakeComponent:
    uri: str


class _FakeSubject:
    """Stands in for ``medialake_node_core.assets.ResolvedSubject``."""

    def __init__(self, uri: str | None, asset_id: str = "asset-1") -> None:
        self.asset_id = asset_id
        self._uri = uri

    def primary(self) -> _FakeComponent:
        if self._uri is None:
            raise RuntimeError("no entry-point component")
        return _FakeComponent(uri=self._uri)


PROXY = "s3://ml2-dev-derived/tenant/default/assets/asset-1/proxy.mp4"
UPSTREAM = "s3://execution-scratch/intermediate.mp4"


class TestSourceResolution:
    """The plan resolves the asset's registered proxy instead of a freshly made one.

    Before this, the template ran `mediaconvert-submit` → `wait-for-async-job` →
    `mediaconvert-proxy-finalize` purely to MANUFACTURE a `source_uri` for this node —
    transcoding the original to a fresh 720p proxy while the asset already carried a
    registered, durable 1080p `proxy/viewing`. A whole MediaConvert job, its
    per-output-minute billing and its task-token wait, to produce a worse copy of
    something that already existed.
    """

    def test_the_resolved_subject_is_used_when_no_location_is_supplied(self):
        result = _run(
            {"assetId": "asset-1", "fps": 4, "durationSeconds": 10},
            subject=_FakeSubject(PROXY),
        )
        assert result.data["windows"][0]["source_uri"] == PROXY

    def test_an_explicit_source_uri_still_wins(self):
        # A caller pointing at specific bytes means it; the subject would be wrong.
        result = _run(
            {"assetId": "asset-1", "fps": 4, "durationSeconds": 10, "sourceUri": UPSTREAM},
            subject=_FakeSubject(PROXY),
        )
        assert result.data["windows"][0]["source_uri"] == UPSTREAM

    def test_an_upstream_location_still_wins(self):
        result = _run(
            {"assetId": "asset-1", "fps": 4, "durationSeconds": 10},
            data={"output_location": {"uri": UPSTREAM}},
            subject=_FakeSubject(PROXY),
        )
        assert result.data["windows"][0]["source_uri"] == UPSTREAM

    def test_every_window_carries_the_same_resolved_uri(self):
        # The plan resolves ONCE and stamps the answer onto each window, so an N-window
        # fan-out does one resolve rather than N.
        result = _run(
            {"assetId": "asset-1", "fps": 4, "durationSeconds": 900, "windowSeconds": 300},
            subject=_FakeSubject(PROXY),
        )
        windows = result.data["windows"]
        assert len(windows) > 1
        assert {w["source_uri"] for w in windows} == {PROXY}

    def test_no_location_and_no_subject_says_what_to_do(self):
        with pytest.raises(FrameExtractPlanError, match="proxy/viewing"):
            _run({"assetId": "asset-1", "fps": 4, "durationSeconds": 10})

    def test_a_subject_with_no_entry_point_is_not_a_location(self):
        with pytest.raises(FrameExtractPlanError):
            _run(
                {"assetId": "asset-1", "fps": 4, "durationSeconds": 10},
                subject=_FakeSubject(None),
            )

    def test_a_non_s3_subject_uri_is_refused(self):
        # ffmpeg is handed an s3:// URI; a CDN URL would fail deep inside the extractor.
        with pytest.raises(FrameExtractPlanError):
            _run(
                {"assetId": "asset-1", "fps": 4, "durationSeconds": 10},
                subject=_FakeSubject("https://cdn.example/asset-1.mp4"),
            )



class _FakeAssets:
    """Records get_duration_seconds calls and answers with a fixed value."""

    def __init__(self, duration: float | None) -> None:
        self.duration = duration
        self.calls: list[str] = []

    def get_duration_seconds(self, asset_id: str) -> float | None:
        self.calls.append(asset_id)
        return self.duration


def _run_with_assets(config: dict, assets: Any, subject: Any = None, data: dict | None = None):
    ctx = FakeContext(config=config, logger=MagicMock(), subject=subject)
    ctx.assets = assets
    return handler.__wrapped__(ctx, FakeInput(data=data or {}))


class TestDurationFromTheAsset:
    """Where duration comes from once the MediaConvert leg is gone.

    It used to arrive as ``technical.duration_seconds`` on
    ``mediaconvert-proxy-finalize``'s payload. Deleting that leg removes the source, and
    this node REFUSES rather than guessing — a wrong duration truncates the asset or fans
    out windows past its end, and neither fails visibly. So the third source is the asset
    itself: the probed ``technical.general.duration_seconds`` that ``source-media-info``
    wrote at ingest, which is also the value the Asset Service validates segment ranges
    against.
    """

    def test_the_asset_is_consulted_when_nothing_upstream_reports_duration(self):
        assets = _FakeAssets(42.0)
        result = _run_with_assets(
            {"assetId": "asset-1", "fps": 4}, assets, subject=_FakeSubject(PROXY)
        )
        assert assets.calls == ["asset-1"]
        assert result.data["duration_seconds"] == 42.0

    def test_an_explicit_duration_still_wins_and_costs_no_lookup(self):
        assets = _FakeAssets(42.0)
        result = _run_with_assets(
            {"assetId": "asset-1", "fps": 4, "durationSeconds": 10},
            assets,
            subject=_FakeSubject(PROXY),
        )
        assert result.data["duration_seconds"] == 10.0
        assert assets.calls == [], "an explicit duration must not trigger an asset read"

    def test_upstream_technical_metadata_still_wins(self):
        assets = _FakeAssets(42.0)
        result = _run_with_assets(
            {"assetId": "asset-1", "fps": 4},
            assets,
            subject=_FakeSubject(PROXY),
            data={"technical": {"duration_seconds": 7.5}},
        )
        assert result.data["duration_seconds"] == 7.5
        assert assets.calls == []

    def test_an_unprobed_asset_is_refused_rather_than_guessed(self):
        # get_duration_seconds returns None for an asset that was never probed.
        assets = _FakeAssets(None)
        with pytest.raises(FrameExtractPlanError, match="no duration"):
            _run_with_assets({"assetId": "asset-1", "fps": 4}, assets, subject=_FakeSubject(PROXY))

    def test_the_refusal_names_where_it_looked(self):
        """An operator reading this needs to know which places were checked, or the
        only way to find out is to read this handler."""
        assets = _FakeAssets(None)
        with pytest.raises(FrameExtractPlanError) as exc:
            _run_with_assets({"assetId": "asset-1", "fps": 4}, assets, subject=_FakeSubject(PROXY))
        message = str(exc.value)
        assert "durationSeconds" in message
        assert "technical.general" in message
        assert "representations" in message



class TestTheIntervalItReports:
    """The rate is published as an interval too, so no consumer has to restate it.

    `face-plan` wants `frameIntervalSec` and multiplies it by a frame's ordinal to get the
    frame's timestamp. A rate here and an interval configured separately there are two
    values that must agree: extract at 4 fps while the consumer believes the frames are
    1 s apart and every appearance lands at four times its real timestamp, with nothing
    failing anywhere. So the interval is derived from the rate actually used and emitted.
    """

    @pytest.mark.parametrize(("fps", "interval"), [(1, 1.0), (2, 0.5), (4, 0.25), (10, 0.1)])
    def test_the_interval_is_the_reciprocal_of_the_rate(self, fps, interval):
        result = _run(
            {"assetId": "asset-1", "fps": fps, "durationSeconds": 10, "sourceUri": PROXY}
        )
        assert result.data["frame_interval_seconds"] == pytest.approx(interval)

    def test_it_agrees_with_the_reported_rate(self):
        result = _run(
            {"assetId": "asset-1", "fps": 4, "durationSeconds": 10, "sourceUri": PROXY}
        )
        fps = result.data["extracted_fps"]
        assert result.data["frame_interval_seconds"] == pytest.approx(1.0 / fps)


# ---------------------------------------------------------------------------
# The declared output IS the emitted output (1.1.0)
# ---------------------------------------------------------------------------
#
# 1.1.0 is the first frame-extract-plan with an output_schema. Before it, gate G15 could
# not check a single shipped reference into this node — and the defect that made 1.1.0
# necessary was precisely a consumer reading this output's numbering wrongly, which is the
# class of mistake a declared contract is for.

import os  # noqa: E402

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    declared_output_paths,
    load_manifest,
)

_MANIFEST = load_manifest(os.path.join(os.path.dirname(__file__), "..", "node-manifest.json"))


class TestTheDeclaredOutputIsTheEmittedOutput:
    def _plan(self, **config):
        merged = {"assetId": "a-1", "sourceUri": "s3://b/proxy.mp4"}
        merged.update(config)
        return _run(merged, {"technical": {"duration_seconds": 1_000.0}})

    def test_a_real_plan_carries_every_declared_path_and_nothing_undeclared(self):
        assert_output_matches_manifest(self._plan().data, _MANIFEST, label="plan")

    def test_a_single_window_plan_too(self):
        """The degenerate shape: shorter than one window, so the last window is also the
        first and no margin has been applied yet."""
        out = self._plan(durationSeconds=120.0)
        assert len(out.data["windows"]) == 1
        assert_output_matches_manifest(out.data, _MANIFEST, label="one window")

    def test_the_three_grid_numbers_are_declared(self):
        """The whole point of the version. A consumer cannot be asked to wire a field the
        manifest does not admit exists."""
        declared = declared_output_paths(_MANIFEST)
        for path in ("extracted_fps", "window_seconds", "ordinal_margin"):
            assert path in declared


# ---------------------------------------------------------------------------
# One plan, one prefix (1.2.0)
# ---------------------------------------------------------------------------
#
# Ordinals are disjoint WITHIN a plan and meaningless across plans: two rates number
# the same picture differently. Up to 1.1.0 the default prefix was a function of the
# asset and the run only, so the scene pipeline's two plans — a 4 fps shot grid and a
# 1 fps face grid — wrote into the same keys every run. The later extraction replaced
# 3,265 of the earlier grid's 13,121 pictures, and `face-plan`, which LISTS the prefix,
# then timestamped 13,137 keys at one second apart: every appearance at 4.00x its real
# time. These tests are the arithmetic of that, so it cannot come back.


class TestTwoPlansInOneRunCannotShareKeys:
    def _plan(self, instance: str, **config):
        merged = {"assetId": "a-1", "sourceUri": "s3://b/proxy.mp4"}
        merged.update(config)
        ctx = FakeContext(config=merged, logger=MagicMock(), instance_id=instance)
        return handler.__wrapped__(ctx, FakeInput(data={"technical": {"duration_seconds": 3280.0}}))

    def test_the_prefix_carries_the_node_instance(self):
        out = self._plan("n_extract_plan")
        assert out.data["frames_prefix"].rstrip("/").endswith("/frames/a-1/n_extract_plan")

    def test_the_two_grids_of_the_scene_pipeline_are_disjoint(self):
        """The real configuration: 4 fps for shots, 1 fps for faces, same asset, same
        run. Before 1.2.0 these two returned the same prefix."""
        shots = self._plan("n_extract_plan", fps=4)
        faces = self._plan("n_face_extract_plan", fps=1)
        assert shots.data["frames_prefix"] != faces.data["frames_prefix"]
        assert not shots.data["frames_prefix"].startswith(faces.data["frames_prefix"])
        assert not faces.data["frames_prefix"].startswith(shots.data["frames_prefix"])

    def test_the_collision_it_prevents_is_real_arithmetic(self):
        """Not a naming preference. At the same prefix the 1 fps keys land ON TOP of
        4 fps keys, and the two ordinals describe different moments."""
        shots = self._plan("n_extract_plan", fps=4)
        faces = self._plan("n_face_extract_plan", fps=1)

        def written(out):
            keys = set()
            for window in out.data["windows"]:
                first = window["first_frame_index"] + 1
                keys.update(range(first, first + window["expected_frame_count"]))
            return keys

        # 3,264 ordinals claimed by both plans. The real run showed 3,265 keys lost
        # (16,402 planned, 13,137 present) — one more than the arithmetic, because
        # ffmpeg emits a frame either side of a window boundary that the planned counts
        # do not predict exactly. The point is the magnitude, not the last unit.
        overlap = written(shots) & written(faces)
        assert len(overlap) == 3264, len(overlap)

        # And the same ordinal means a different second in each plan, which is why the
        # overwrite is not harmless duplication.
        ordinal = sorted(overlap)[len(overlap) // 2]

        def seconds_of(out, target):
            for window in out.data["windows"]:
                first = window["first_frame_index"] + 1
                if first <= target < first + window["expected_frame_count"]:
                    return window["start_seconds"] + (target - first) / window["fps"]
            raise AssertionError("ordinal not in this plan")

        assert abs(seconds_of(shots, ordinal) - seconds_of(faces, ordinal)) > 60

    def test_every_window_of_one_plan_still_shares_that_plan_s_prefix(self):
        """The property the collision fix must not break: shot-plan lists ONE prefix."""
        out = self._plan("n_extract_plan")
        assert len({w["output_prefix"] for w in out.data["windows"]}) == 1
        assert out.data["windows"][0]["output_prefix"] in out.data["frames_prefix"]

    def test_an_explicit_override_still_wins(self):
        out = self._plan("n_extract_plan", outputPrefix="custom/frames/a-1")
        assert all(w["output_prefix"] == "custom/frames/a-1" for w in out.data["windows"])

    def test_a_missing_instance_id_is_refused_rather_than_shared(self):
        """Defaulting back to the shared shape would reintroduce a defect whose symptom
        is wrong timestamps, not an error."""
        with pytest.raises(FrameExtractPlanError, match="instance_id"):
            self._plan("")
