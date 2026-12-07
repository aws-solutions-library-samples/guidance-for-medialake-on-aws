"""The coverage cursor of a live hour's ``faces`` frames (person-faces).

Frames come from ``live-source-filmstrip-pipeline`` (one run per ``MediaWindowReady``)
and the hour run from the transcript window commit; nothing orders the two, so a run may
see the transcript head before the frames of its last minute exist. The cursor therefore
never jumps to ``head_ms``. It advances along the 2 s grid from its previous value to the
time of the **last contiguous frame** found: the first missing grid time ends the advance,
and the next run lists from there, so a late frame is picked up by the next run.

A grid time missing for more than :data:`GAP_MS` behind ``head_ms`` will not arrive (the
window that should have held it was lost or staged no picture). It is recorded as a gap,
skipped, and the advance continues past it, so one lost window cannot stall the hour.

``covered_until_ms`` is the first grid time **not** yet covered. Pure: no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

#: A grid time missing this long behind the head is a gap, not a late frame.
GAP_MS: Final[int] = 120_000
#: Frames one run takes at most (5 grids of 30): bounds a catch-up run (faces turned on
#: mid-hour, a document reset, a long degraded spell) to the node's 120 s timeout: 5
#: sequential grid ``DetectFaces`` calls (more on a truncation re-run), plus the crop
#: index and search calls. Memory is bounded separately: the handler decodes one grid's
#: frames at a time. The live feed adds 30 frames a minute, so a full hour catches up in
#: about 15 runs.
MAX_FRAMES_PER_RUN: Final[int] = 150


@dataclass
class Advance:
    """What one run covers: the frame times to process, the new cursor and the gaps."""

    frames: list[int] = field(default_factory=list)
    covered_until_ms: int = 0
    gaps: list[list[int]] = field(default_factory=list)
    stopped: str = ""


def first_grid_time(at_ms: int, interval_ms: int) -> int:
    """The first grid time at or after ``at_ms`` (the grid is aligned to the hour's 0)."""
    if at_ms <= 0:
        return 0
    return -(-at_ms // interval_ms) * interval_ms


def advance(
    covered_until_ms: int,
    present: set[int],
    head_ms: int,
    interval_ms: int,
    *,
    max_frames: int = MAX_FRAMES_PER_RUN,
    gap_ms: int = GAP_MS,
) -> Advance:
    """Walk the grid from ``covered_until_ms`` to ``head_ms``.

    ``present`` holds the grid times whose ``faces`` frame is stored. The walk takes each
    present time; at a missing time it stops, unless the time is more than ``gap_ms``
    behind ``head_ms``, in which case the time is added to a gap and the walk goes on.
    It also stops after ``max_frames`` frames (``stopped: cap``), leaving the rest to the
    next run.
    """
    if interval_ms <= 0:
        raise ValueError("interval_ms must be positive")
    t = first_grid_time(max(0, int(covered_until_ms)), interval_ms)
    out = Advance(covered_until_ms=t)
    while t < head_ms:
        if t in present:
            if len(out.frames) >= max_frames:
                out.stopped = "cap"
                break
            out.frames.append(t)
            t += interval_ms
            continue
        if head_ms - t > gap_ms:
            if out.gaps and out.gaps[-1][1] == t:
                out.gaps[-1][1] = t + interval_ms
            else:
                out.gaps.append([t, t + interval_ms])
            t += interval_ms
            continue
        out.stopped = "missing"
        break
    else:
        out.stopped = "head"
    out.covered_until_ms = t
    return out
