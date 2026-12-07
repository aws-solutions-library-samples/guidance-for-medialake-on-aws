"""A box must survive being packed into a grid and mapped back out.

`face-detect` packs many frames into one canvas, runs `DetectFaces` on the canvas, then
maps each detection back onto its source frame. `face-cluster` crops that box and searches
Rekognition with it. So the round trip IS the correctness of every downstream face vector:
a box that comes back slightly wrong yields a crop that misses the face, and the vector
stored for a person is of something else.

The bug these tests exist for: `compose_grid` scales each frame to FIT its cell and centres
it — a letterboxed sub-rectangle with black margins — while `unmap_grid_box` divided by the
full cell. For a 30-frame window the grid is 5x6 of 384x180 cells, so a 1280x720 frame
draws 320x180 at x-offset 32; undoing with 384 compressed every box by 320/384 and shifted
it 32px left. The box stayed inside the frame, so nothing raised. The failure surfaced two
nodes later as
``InvalidParameterException: There are no faces in the image. Should be at least 1``.

These assert the ROUND TRIP rather than either direction's arithmetic, because that is the
property that was violated while both halves looked reasonable on their own.

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))

from medialake_node_core.faces import (
    BoundingBox,
    build_grid_plan,
    fit_in_cell,
    unmap_grid_box,
)

#: Frame shapes: 16:9 HD, 4:3, portrait, square, and an odd size that exercises rounding.
FRAME_SHAPES = [(1280, 720), (1920, 1080), (640, 480), (720, 1280), (512, 512), (853, 481)]

#: Window sizes that produce different grid shapes, hence different cell aspect ratios.
WINDOW_SIZES = [1, 2, 4, 9, 30]

#: Boxes in FRAME space: centre, each corner region, and a small one (the hard case —
#: a small box is where a scale error is proportionally most destructive).
FRAME_BOXES = [
    BoundingBox(left=0.4, top=0.4, width=0.2, height=0.2),
    BoundingBox(left=0.0, top=0.0, width=0.15, height=0.15),
    BoundingBox(left=0.85, top=0.85, width=0.15, height=0.15),
    BoundingBox(left=0.45, top=0.05, width=0.06, height=0.08),
]


def _map_into_canvas(box: BoundingBox, frame_w: int, frame_h: int, cell, plan):
    """Forward map: a frame-space box to canvas space, the way `compose_grid` places it.

    Deliberately written from the PLACEMENT rather than from `unmap_grid_box`'s inverse,
    so this is an independent statement of where the box lands and not a restatement of
    the code under test.
    """
    placement = fit_in_cell(frame_w, frame_h, cell)
    return BoundingBox(
        left=(placement.x + box.left * placement.width) / plan.canvas_width,
        top=(placement.y + box.top * placement.height) / plan.canvas_height,
        width=(box.width * placement.width) / plan.canvas_width,
        height=(box.height * placement.height) / plan.canvas_height,
    )


@pytest.mark.parametrize("frame", FRAME_SHAPES, ids=lambda f: f"{f[0]}x{f[1]}")
@pytest.mark.parametrize("window", WINDOW_SIZES, ids=lambda n: f"{n}frames")
@pytest.mark.parametrize("box", FRAME_BOXES, ids=lambda b: f"box{b.left}_{b.top}")
def test_a_box_survives_the_round_trip(frame, window, box) -> None:
    frame_w, frame_h = frame
    plan = build_grid_plan(list(range(window)))
    for cell in plan.cells:
        canvas_box = _map_into_canvas(box, frame_w, frame_h, cell, plan)
        recovered = unmap_grid_box(
            canvas_box, cell, plan, frame_width=frame_w, frame_height=frame_h
        )
        # Tolerance is sub-pixel on the frame, not arbitrary: the placement rounds to
        # whole canvas pixels, so a box edge can move by at most one drawn pixel, which
        # is 1/placement.width of the frame.
        placement = fit_in_cell(frame_w, frame_h, cell)
        tol = 2.0 / min(placement.width, placement.height)
        assert recovered.left == pytest.approx(box.left, abs=tol)
        assert recovered.top == pytest.approx(box.top, abs=tol)
        assert recovered.width == pytest.approx(box.width, abs=tol)
        assert recovered.height == pytest.approx(box.height, abs=tol)


def test_the_letterbox_is_real_for_a_16x9_frame_in_a_30_frame_window() -> None:
    """Pins the exact case that failed, so the premise cannot silently stop holding."""
    plan = build_grid_plan(list(range(30)))
    cell = plan.cells[0]
    placement = fit_in_cell(1280, 720, cell)
    assert (cell.width, cell.height) == (384, 180)
    assert (placement.width, placement.height) == (320, 180)
    assert placement.x == cell.x + 32, "the frame is centred with a 32px band each side"
    assert placement.width < cell.width, "if this stops being true the bug is unreachable"


def test_ignoring_the_letterbox_distorts_the_box() -> None:
    """Quantifies the defect: the old behaviour is reproduced by omitting the frame
    dimensions.

    The box is COMPRESSED by the ratio of drawn width to cell width (320/384 = 0.833) and
    SHIFTED by the centring offset. The two partly cancel near the horizontal centre — at
    left=0.45 the net displacement is under a percent — which is part of why this survived
    review. Away from the centre they compound, so the box is checked at the left edge
    where the shift is undisguised.
    """
    plan = build_grid_plan(list(range(30)))
    cell = plan.cells[0]
    box = BoundingBox(left=0.05, top=0.40, width=0.08, height=0.12)
    canvas_box = _map_into_canvas(box, 1280, 720, cell, plan)

    correct = unmap_grid_box(canvas_box, cell, plan, frame_width=1280, frame_height=720)
    legacy = unmap_grid_box(canvas_box, cell, plan)

    assert correct.left == pytest.approx(box.left, abs=0.01)
    assert correct.width == pytest.approx(box.width, abs=0.01)

    # Displacement larger than a third of the box's own width: the crop is centred off
    # the face rather than merely loosely framed.
    assert abs(legacy.left - box.left) > box.width / 3
    # And the box is compressed horizontally by the drawn/cell ratio, so the fixed 25%
    # crop padding cannot recover it.
    assert legacy.width == pytest.approx(box.width * 320 / 384, abs=1e-6)
    assert legacy.width < box.width


def test_a_frame_matching_its_cell_ratio_is_unaffected() -> None:
    """Why the bug hid: when the ratios agree there is no letterbox and both mappings
    are identical, so any test using square frames passes either way."""
    plan = build_grid_plan([0])
    cell = plan.cells[0]
    frame_w, frame_h = cell.width, cell.height
    box = BoundingBox(left=0.3, top=0.3, width=0.2, height=0.2)
    canvas_box = _map_into_canvas(box, frame_w, frame_h, cell, plan)
    with_dims = unmap_grid_box(canvas_box, cell, plan, frame_width=frame_w, frame_height=frame_h)
    without = unmap_grid_box(canvas_box, cell, plan)
    assert with_dims.left == pytest.approx(without.left, abs=1e-9)
    assert with_dims.width == pytest.approx(without.width, abs=1e-9)


def test_a_zero_sized_frame_is_refused() -> None:
    """A frame with no pixels would divide by zero and produce infinities that travel."""
    plan = build_grid_plan([0])
    with pytest.raises(ValueError, match="positive dimensions"):
        fit_in_cell(0, 720, plan.cells[0])
