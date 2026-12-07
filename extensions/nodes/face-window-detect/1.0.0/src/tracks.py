"""Tracks within a live hour, continued run to run (person-faces).

A track is one face's continuous presence: detections on consecutive grid steps whose
boxes overlap by IoU at or above :data:`IOU_THRESHOLD` (``face-track``'s 0.3). Greedy
matching, largest overlap first, as ``node_middleware.faces.assemble_tracks`` does: at a
2 s grid one person's consecutive boxes overlap heavily and two people's rarely do, and
where it is ambiguous the hour clustering decides by vector similarity.

Tracks continue across runs through ``open_tracks`` in the step state (the carry of
``pipeline-state-live-entities``): ``{trackId: {t_ms, box}}``, the last detection of
every track still open at the end of the previous run. A track whose last detection is
more than :data:`MAX_GAP_STEPS` grid steps behind is closed. Pure: no I/O.

**A shot cut ends a track (1.0.3).** IoU alone carried a track across a cut: in a
squeeze-back news layout the video inset is fixed, so the guest after a cut sits where
the previous speaker sat, and on a test deployment one track ran from one speaker into the next
guest. The guest's name card then paired with the first speaker's hour face, and the
guest was enrolled in the tenant index with the other person's face. Each detection now carries ``region_hash``, the
difference hash of its box padded by :data:`REGION_PADDING` on each side (face, hair,
shoulders and the set behind them). A detection continues a track only when its hash is
within :data:`CUT_DISTANCE` bits of the track's last one, the threshold
``node_middleware.faces.detect_cuts`` uses for frames. Measured on that hour's frames: one
person on consecutive grid steps 0-16 bits, the cut 30-38. An empty hash is unknown
continuity and starts a new track; with no hash at all (a track carried from 1.0.2) IoU
decides. A false cut only costs one more track, which the hour clustering joins.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final

from node_middleware.faces import TRACK_IOU_THRESHOLD, BoundingBox, hamming_distance

IOU_THRESHOLD: Final[float] = TRACK_IOU_THRESHOLD
#: Grid steps a track may skip (a frame lost in between) and still continue.
MAX_GAP_STEPS: Final[int] = 2
#: 1.0.3: padding of the face box (box sizes per side) for the shot signal.
REGION_PADDING: Final[float] = 1.0
#: 1.0.3: hash bits that mark a cut (``detect_cuts``' default threshold).
CUT_DISTANCE: Final[int] = 22


def same_shot(det_hash: str | None, last_hash: str | None) -> bool:
    """Whether a detection may continue a track whose last detection hashed ``last_hash``."""
    if last_hash is None or det_hash is None:
        return True  # no signal (a track carried from 1.0.2): IoU decides
    if not det_hash or not last_hash:
        return False  # the region could not be hashed: unknown continuity is a cut
    try:
        return hamming_distance(det_hash, last_hash) < CUT_DISTANCE
    except ValueError:
        return False


@dataclass
class Tracked:
    """The run's tracking: each detection's track, the tracks still open, which are new."""

    track_of: list[str] = field(default_factory=list)
    open_tracks: dict[str, dict[str, Any]] = field(default_factory=dict)
    new_tracks: list[str] = field(default_factory=list)
    extended: list[str] = field(default_factory=list)
    next_track: int = 1


def track_detections(
    detections: list[dict[str, Any]],
    open_tracks: dict[str, dict[str, Any]],
    next_track: int,
    interval_ms: int,
) -> Tracked:
    """Assign every detection (``{t_ms, box, …}``, any order) to a track.

    ``track_of[i]`` is detection ``i``'s track id (``T{n}``). Never two detections of one
    frame on one track.
    """
    out = Tracked(open_tracks={k: dict(v) for k, v in (open_tracks or {}).items()}, next_track=next_track)
    out.track_of = [""] * len(detections)
    by_time: dict[int, list[int]] = {}
    for i, det in enumerate(detections):
        by_time.setdefault(int(det["t_ms"]), []).append(i)
    extended: set[str] = set()
    for t_ms in sorted(by_time):
        horizon = t_ms - MAX_GAP_STEPS * interval_ms
        # Close tracks that fell too far behind.
        for track_id in [k for k, v in out.open_tracks.items() if int(v["t_ms"]) < horizon]:
            del out.open_tracks[track_id]
        candidates = [
            (k, v) for k, v in out.open_tracks.items() if horizon <= int(v["t_ms"]) < t_ms
        ]
        pairs: list[tuple[float, int, str]] = []
        for i in by_time[t_ms]:
            box = BoundingBox.from_rekognition(detections[i]["box"])
            for track_id, last in candidates:
                if not same_shot(detections[i].get("region_hash"), last.get("hash")):
                    continue
                iou = box.intersection_over_union(BoundingBox.from_rekognition(last["box"]))
                if iou >= IOU_THRESHOLD:
                    pairs.append((iou, i, track_id))
        taken_dets: set[int] = set()
        taken_tracks: set[str] = set()
        for _iou, i, track_id in sorted(pairs, key=lambda p: (-p[0], p[1], p[2])):
            if i in taken_dets or track_id in taken_tracks:
                continue
            taken_dets.add(i)
            taken_tracks.add(track_id)
            out.track_of[i] = track_id
            if track_id not in out.new_tracks:
                extended.add(track_id)
        for i in by_time[t_ms]:
            if i in taken_dets:
                continue
            track_id = f"T{out.next_track}"
            out.next_track += 1
            out.track_of[i] = track_id
            out.new_tracks.append(track_id)
        for i in by_time[t_ms]:
            out.open_tracks[out.track_of[i]] = {
                "t_ms": t_ms,
                "box": dict(detections[i]["box"]),
                "hash": detections[i].get("region_hash"),
            }
    out.extended = sorted(extended)
    return out
