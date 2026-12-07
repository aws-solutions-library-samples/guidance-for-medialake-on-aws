"""Window and frame arithmetic, pinned against the real graph's measured behaviour.

``frames_for_samples`` is not a guess from the config — it was measured against the
pinned ``segmentation_int8.onnx`` at nine lengths from 1 s to 360 s and reproduces the
output length exactly at each. Those nine measurements are the table below, so a future
edit to the formula fails here instead of misaligning every timestamp downstream.

``tests/fixtures/pyannote_reference.npz`` carries the real graph's logits for the
one-second fixture, which is what lets one of these assert the shape against the model
rather than against this module's own arithmetic.
"""

from __future__ import annotations

import pathlib

import numpy as np
import pytest
from frames import (
    CONV_OFFSET_SAMPLES,
    CONV_STEP_SAMPLES,
    FRAME_DURATION_SEC,
    MAX_SPEAKERS_PER_WINDOW,
    NUM_POWERSET_CLASSES,
    WINDOW_DURATION_SEC,
    WINDOW_STEP_SEC,
    WindowError,
    frame_start_seconds,
    frames_for_samples,
    iter_batches,
    plan_windows,
)

FIXTURES = pathlib.Path(__file__).parent / "fixtures"

#: (seconds, frames) measured against the pinned graph. See the module docstring.
MEASURED = (
    (1, 56),
    (2, 115),
    (5, 293),
    (10, 589),
    (20, 1182),
    (30, 1775),
    (60, 3552),
    (120, 7108),
    (360, 21330),
)


class TestTheModelsFrameGrid:
    @pytest.mark.parametrize(("seconds", "expected"), MEASURED)
    def test_it_reproduces_the_graph(self, seconds: int, expected: int) -> None:
        assert frames_for_samples(seconds * 16000) == expected

    def test_the_fixture_agrees_with_the_real_graph(self) -> None:
        """The one assertion here whose expected value came out of onnxruntime rather
        than out of this module."""
        with np.load(FIXTURES / "pyannote_reference.npz") as data:
            logits = data["logits"]
        assert logits.shape == (frames_for_samples(16000), NUM_POWERSET_CLASSES)

    def test_the_parameters_are_the_pinned_ones(self) -> None:
        """``offset: 990`` / ``step: 270`` come from the model's own
        ``preprocessor_config.json``, and the frame period follows from them. This is
        the constant the diarization node used to carry as a literal 0.016875."""
        assert (CONV_OFFSET_SAMPLES, CONV_STEP_SAMPLES) == (990, 270)
        assert FRAME_DURATION_SEC == 270 / 16000 == 0.016875

    def test_below_the_receptive_field_is_zero_frames(self) -> None:
        """A tail window can be a sliver. Zero frames is the honest answer, and the
        caller decides whether that is a problem."""
        assert frames_for_samples(CONV_OFFSET_SAMPLES - 1) == 0
        assert frames_for_samples(CONV_OFFSET_SAMPLES) == 1

    def test_frame_times_are_placed_on_the_original_timebase(self) -> None:
        """Omitting the window offset is how every timestamp in a sliding-window
        pipeline ends up relative to its own window."""
        assert frame_start_seconds(0) == 0.0
        assert frame_start_seconds(100) == pytest.approx(1.6875)
        assert frame_start_seconds(100, window_start_sec=42.0) == pytest.approx(43.6875)


class TestTheSlidingWindow:
    def test_the_default_geometry_is_m2cv6s(self) -> None:
        """From the bundled ``pipeline_config.json``: ``duration: 10.0``,
        ``step: 1.0``, ``max_speakers_per_chunk: 3``. The window length bounds how many
        voices one forward pass can represent, so it is a correctness constraint."""
        assert (WINDOW_DURATION_SEC, WINDOW_STEP_SEC) == (10.0, 1.0)
        assert MAX_SPEAKERS_PER_WINDOW == 3
        assert NUM_POWERSET_CLASSES == 7

    @pytest.mark.parametrize("seconds", [0.5, 3, 10, 10.5, 37, 60, 360])
    def test_every_sample_is_covered(self, seconds: float) -> None:
        """A gap between windows is speech that no model ever saw — silent data loss
        rather than a slower run."""
        total = int(seconds * 16000)
        covered = np.zeros(total, dtype=bool)
        for window in plan_windows(total):
            covered[window.start_sample : window.end_sample] = True
        assert covered.all()

    def test_the_final_window_is_anchored_to_a_full_duration(self) -> None:
        """Truncating it would make the last seconds of every asset the least reliable,
        and those are disproportionately sign-off and closing remarks."""
        windows = plan_windows(int(10.5 * 16000))
        assert windows[-1].end_sample == int(10.5 * 16000)
        assert windows[-1].num_samples == 10 * 16000

    def test_a_short_input_is_one_partial_window(self) -> None:
        """The graph's samples axis is dynamic, so refusing would drop short assets."""
        windows = plan_windows(3 * 16000)
        assert len(windows) == 1
        assert windows[0].num_samples == 3 * 16000

    def test_ten_seconds_exactly_is_one_window(self) -> None:
        assert len(plan_windows(10 * 16000)) == 1

    def test_the_step_sets_the_window_count(self) -> None:
        assert len(plan_windows(60 * 16000)) == 51
        assert len(plan_windows(360 * 16000)) == 351

    def test_windows_carry_both_samples_and_seconds(self) -> None:
        """Deriving one from the other at two call sites is how they drift."""
        window = plan_windows(60 * 16000)[7]
        assert window.start_sample == 7 * 16000
        assert window.start_sec == pytest.approx(7.0)
        assert window.num_frames == frames_for_samples(10 * 16000)

    def test_empty_audio_plans_nothing(self) -> None:
        assert plan_windows(0) == []

    def test_a_step_wider_than_the_window_is_refused(self) -> None:
        with pytest.raises(WindowError, match="uncovered audio"):
            plan_windows(60 * 16000, duration_sec=10.0, step_sec=11.0)

    @pytest.mark.parametrize(("duration", "step"), [(0, 1.0), (10.0, 0), (-1, 1)])
    def test_nonsense_geometry_is_refused(self, duration: float, step: float) -> None:
        with pytest.raises(WindowError, match="must be positive"):
            plan_windows(16000, duration_sec=duration, step_sec=step)


class TestBatching:
    def test_it_preserves_order_and_covers_everything(self) -> None:
        windows = plan_windows(60 * 16000)
        batched = [w for batch in iter_batches(windows, 32) for w in batch]
        assert batched == windows

    def test_the_last_batch_is_short(self) -> None:
        """51 windows at m2cv6's batch size of 32."""
        sizes = [len(b) for b in iter_batches(plan_windows(60 * 16000), 32)]
        assert sizes == [32, 19]

    def test_a_zero_batch_size_is_refused(self) -> None:
        with pytest.raises(WindowError, match="at least 1"):
            list(iter_batches(plan_windows(16000), 0))
