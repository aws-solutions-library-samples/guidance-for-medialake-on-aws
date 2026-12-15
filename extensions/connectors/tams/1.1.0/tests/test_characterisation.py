"""1.1.0 behaves exactly as 1.0.0: the same inputs give the same answers and the same
calls to the store, the platform API, the event bus, Lambda and SQS.

Both versions import their modules by bare name (``handler``, ``state``), so each runs
``_characterise.py`` in its own interpreter, from its own directory; the two JSON traces
must be equal. A version directory that is missing (1.0.0 removed after a later release)
skips the comparison and checks the recorded run against itself only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

VERSION_ROOT = Path(__file__).resolve().parents[1]
TAMS_ROOT = VERSION_ROOT.parent
REPO_ROOT = VERSION_ROOT.parents[3]
DRIVER = VERSION_ROOT / "tests" / "_characterise.py"
OLD = TAMS_ROOT / "1.0.0"


def _trace(version_root: Path) -> list[dict]:
    env = {
        **os.environ,
        # The version's own paths first, then whatever the caller had: the connector build
        # puts the worker's dependencies on PYTHONPATH (package/, test-deps/), not in the
        # interpreter.
        "PYTHONPATH": os.pathsep.join(
            [
                str(REPO_ROOT / "layers" / "shared-utilities" / "python"),
                str(version_root),
                str(version_root / "src"),
                *filter(None, os.environ.get("PYTHONPATH", "").split(os.pathsep)),
            ]
        ),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    done = subprocess.run(  # noqa: S603 — fixed interpreter and our own driver
        [sys.executable, str(DRIVER)],
        cwd=version_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    # The worker logs JSON lines to stdout; the trace is the last JSON array.
    start = done.stdout.rindex("\n[") + 1 if "\n[" in done.stdout else 0
    return json.loads(done.stdout[start:])


@pytest.fixture(scope="module")
def new_trace() -> list[dict]:
    return _trace(VERSION_ROOT)


def test_the_script_exercises_every_action(new_trace):
    labels = " | ".join(step["label"] for step in new_trace)
    for action in (
        "observe",
        "tick",
        "reconcile",
        "republish",
        "list_available_sources",
        "read_range",
        "check_watchable",
        "release",
        "activate",
        "deactivate",
        "rotate",
        "pause",
        "resume",
    ):
        assert action in labels
    published = {e["detail_type"] for step in new_trace for e in step.get("events", [])}
    assert {"TamsSourceWatched", "TamsFlowSegmentsAdded", "TamsSourceIdle"} <= published


@pytest.mark.skipif(not OLD.is_dir(), reason="1.0.0 is no longer shipped")
def test_1_1_0_answers_and_calls_exactly_as_1_0_0_does(new_trace):
    old_trace = _trace(OLD)

    assert [s["label"] for s in new_trace] == [s["label"] for s in old_trace]
    for new, old in zip(new_trace, old_trace, strict=True):
        assert new == old, new["label"]
