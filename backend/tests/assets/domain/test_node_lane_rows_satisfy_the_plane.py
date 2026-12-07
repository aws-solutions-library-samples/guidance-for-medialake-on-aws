"""Every lane-producing node's ``timeRange`` must satisfy the real segment plane.

**This is the test whose absence shipped a run-breaking bug.** `shot-detect.lane_rows`
emitted ``{"start_time": 0.0, "duration": 0.25}`` — plain seconds — while
``segment_service._rational_seconds`` returns ``None`` for anything that is not a
``{value, rate}`` dict with a positive rate, and ``_range_seconds`` then raises
"timeRange must be an OTIO TimeRange". Every row of every shot lane write would have
failed, and nothing caught it because each side was tested only against itself: the node
asserted its own output shape, and the plane was tested with hand-written rows.

So this file deliberately crosses the boundary. It imports the actual row builders out of
``extensions/nodes`` (the same reach `backend/tests/nodes/workers/seed_catalog` already
makes for manifests) and runs their output through the actual validator. A shape that the
plane would reject fails HERE, next to the function that built it, instead of at a write
step in a deployed pipeline.

Adding a lane producer is one entry in ``_PRODUCERS``.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

_REPO = Path(__file__).resolve().parents[4]
_NODES = _REPO / "extensions" / "nodes"
_LAYER = _REPO / "layers" / "node-middleware-python" / "python"


def _load_module(name: str, path: Path):
    """Import a node handler by path, with the shared layer importable.

    Node handlers import ``node_middleware``, which only exists on the layer path at
    runtime, so the layer goes on ``sys.path`` first. Loaded under a private module name so
    two handlers that both call themselves ``handler`` cannot collide.
    """
    if str(_LAYER) not in sys.path:
        sys.path.insert(0, str(_LAYER))
    src = path.parent
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader, f"could not load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def plane():
    """The REAL validator, loaded the way every other assets test loads it.

    NOT through ``_load_module``. That loader exists for the node handlers below,
    which live outside ``backend/`` and all call themselves ``handler``, so they
    have to be loaded from a path under a private name. ``segment_service`` is
    ordinary backend code and needs none of that — and loading it by path is
    actively wrong: ``spec_from_file_location`` produces a module with no package,
    so its ``from .segment_chunking import build_chunks`` raised "attempted
    relative import with no known parent package" and every test in this file
    errored at setup. The conftest already puts ``src/assets`` on ``sys.path``,
    which is what makes ``domain`` a real package here.
    """
    from domain import segment_service

    return segment_service


def _shot_rows() -> list[dict[str, Any]]:
    shots_mod = _load_module("_lane_shots_core", _LAYER / "medialake_node_core" / "shots.py")
    node = _load_module("_lane_shot_detect", _NODES / "shot-detect/1.0.0/src/handler.py")
    built = [
        shots_mod.Shot(0, 0, 1),
        shots_mod.Shot(1, 2, 5, recurrence_group="rg1"),
    ]
    rows: list[dict[str, Any]] = []
    # Every rate a real delivery uses, including the non-integral one that makes a
    # seconds-based range a repeating decimal.
    for fps in (24.0, 25.0, 30.0, 32.0, 30000.0 / 1001.0):
        rows.extend(node.lane_rows(built, frame_stride=4, source_fps=fps))
    return rows


def _face_rows() -> list[dict[str, Any]]:
    node = _load_module("_lane_face_name", _NODES / "face-name/1.0.0/src/handler.py")
    clusters = [
        {"cluster_id": "cl-0000", "frame_start": 0, "frame_end": 24},
        {"cluster_id": "cl-0001", "frame_start": 30, "frame_end": 30},
        {"cluster_id": "cl-0002", "frame_start": 100, "frame_end": 2_700},
    ]
    return [
        node._appearance_row(cluster, None, interval=interval)
        for cluster in clusters
        for interval in (1.0, 0.5, 1.0 / 24.0)
    ]


#: name -> callable returning rows as the node would emit them.
_PRODUCERS: dict[str, Callable[[], list[dict[str, Any]]]] = {
    "shot-detect": _shot_rows,
    "face-name": _face_rows,
}


@pytest.mark.parametrize("producer", sorted(_PRODUCERS))
def test_every_row_is_accepted_by_the_plane(producer: str, plane) -> None:
    rows = _PRODUCERS[producer]()
    assert rows, f"{producer} produced no rows to check"
    for index, row in enumerate(rows):
        # The asset is long enough that nothing is out of bounds; the shape is the subject.
        plane.validate_segment_range(row["timeRange"], 3600.0)
        start, duration = plane._range_seconds(row["timeRange"])
        assert start >= 0, f"{producer} row {index} starts before zero"
        assert duration >= 0, f"{producer} row {index} has a negative duration"


@pytest.mark.parametrize("producer", sorted(_PRODUCERS))
def test_every_rational_carries_a_positive_rate(producer: str) -> None:
    """A zero or missing rate makes ``_rational_seconds`` return None, which raises.

    Asserted separately from the validator call because this is the specific mistake that
    is easy to make and invisible at rate 1.0, where value and seconds coincide.
    """
    for row in _PRODUCERS[producer]():
        for part in ("start_time", "duration"):
            rational = row["timeRange"][part]
            assert isinstance(rational, dict), (
                f"{producer}.{part} is {type(rational).__name__}, not a RationalTime dict "
                "— the plane refuses bare seconds"
            )
            assert float(rational["rate"]) > 0


def test_the_plane_still_refuses_bare_seconds(plane) -> None:
    """Pins the constraint itself, so this file cannot pass vacuously.

    If the plane were ever relaxed to accept plain floats, the assertions above would keep
    passing while no longer testing anything — this fails instead, forcing a decision.
    """
    with pytest.raises(ValueError, match="OTIO TimeRange"):
        plane.validate_segment_range({"start_time": 0.0, "duration": 0.25}, 3600.0)


def test_the_plane_still_refuses_a_zero_rate(plane) -> None:
    with pytest.raises(ValueError, match="OTIO TimeRange"):
        plane.validate_segment_range(
            {
                "start_time": {"value": 0, "rate": 0},
                "duration": {"value": 1, "rate": 0},
            },
            3600.0,
        )
