"""Every window/batch node must agree on which job failures are worth a resubmit.

``transcribe-window-submit``, ``transcribe-window-collect``, ``transcribe-window`` and
``segment-window`` carry ``TRANSIENT_FAILURE_MARKERS`` in ``polling.py``;
``voice-embed-batches`` carries the same tuple in ``batching.py`` and ``align-window-submit``
in ``handler.py``. Each node is its own Lambda
zip, so the tuple is copied, not imported. A copy that drifts makes one fan-out recover from a
fault another treats as fatal.

The two markers asserted by name are the Models Service's own deadline: a job it closes as
JOB_TIMEOUT says "Its worker was lost; resubmit the request." On a test deployment a window's job queued
for 32 minutes, was closed that way, and the node refused to resubmit it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_NODES_ROOT = Path(__file__).resolve().parent.parent

_COPIES = (
    ("transcribe-window-submit", "polling.py"),
    ("transcribe-window-collect", "polling.py"),
    ("transcribe-window", "polling.py"),
    ("segment-window", "polling.py"),
    ("voice-embed-batches", "batching.py"),
    ("align-window-submit", "handler.py"),
)


def _newest_version_dir(node: str) -> Path:
    versions = [
        child
        for child in (_NODES_ROOT / node).iterdir()
        if child.is_dir() and all(part.isdigit() for part in child.name.split("."))
    ]
    assert versions, f"no version directories under {_NODES_ROOT / node}"
    return max(versions, key=lambda child: tuple(int(part) for part in child.name.split(".")))


def _markers(path: Path) -> tuple[str, ...]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        target = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target = node.target.id
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            if isinstance(node.targets[0], ast.Name):
                target = node.targets[0].id
        if target == "TRANSIENT_FAILURE_MARKERS" and node.value is not None:
            return tuple(ast.literal_eval(node.value))
    raise AssertionError(f"{path} defines no TRANSIENT_FAILURE_MARKERS")


def _all_markers() -> dict[str, tuple[str, ...]]:
    return {
        node: _markers(_newest_version_dir(node) / "src" / filename) for node, filename in _COPIES
    }


def test_every_copy_carries_the_same_markers() -> None:
    markers = _all_markers()
    reference = markers["transcribe-window"]
    drifted = {node: found for node, found in markers.items() if found != reference}
    assert not drifted, (
        f"TRANSIENT_FAILURE_MARKERS drifted from transcribe-window's {reference}: {drifted}. "
        "Copy the tuple to every node rather than editing one."
    )


@pytest.mark.parametrize("marker", ["job_timeout", "worker was lost"])
def test_a_job_the_models_service_lost_is_transient(marker: str) -> None:
    for node, found in _all_markers().items():
        assert marker in found, f"{node}'s newest copy does not treat {marker!r} as transient"
