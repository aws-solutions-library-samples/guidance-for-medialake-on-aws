"""Hour faces: which tracks are one person across the hour (person-faces).

Each new track's crops are indexed into the hour's transient collection
(``ExternalImageId = trackId``) and searched (``SearchFaces`` by the new face id,
threshold :data:`SEARCH_THRESHOLD`). A new track joins an existing hour face ``F{n}`` when

* its best hit on that face is at least :data:`JOIN_SIMILARITY` (90), or
* at least :data:`WEAK_AGREEMENT` (2) of its hits at or above the search threshold (75)
  agree on that face — ``face-cluster``'s two-tier rule, per pair, so unrelated weak
  matches never add up;

and never when that face was seen in the same frame as the track (two people on screen at
once are two people: the coherence guard). Of several qualifying faces the one with the
best hit wins. Otherwise the track starts a new hour face.

Crop geometry is the registry's rule (step 2): a box at least ``min_height_px``
tall in the source frame and yaw within :data:`MAX_YAW`; up to ``crops_per_track`` crops
per track are cut, the tallest box first, then the sharpest. 1.0.2 takes both from the
node's settings (``minBoxHeightPx``, default :data:`MIN_BOX_HEIGHT_PX` 120, never below the
registry's own floor :data:`REGISTRY_MIN_BOX_HEIGHT_PX` 80; ``cropsPerTrack``, default
:data:`CROPS_PER_TRACK` 2). On a test deployment's multi-panel news layout 1.0.1's 80 px and 3 crops
indexed and searched about 130-165 hour faces an hour, most of them small panel faces,
and the face steps cost $1.07-1.33 per source-hour against a ceiling of $0.80.
Sharpness is not a gate here (1.0.1): the detections come from a 30-frame grid, where each
frame is a 320x180 cell, so Rekognition's sharpness measures the scaled cell, not the face
(about 2 on real broadcast frames whose single-frame value is 20-32). 1.0.0 applied the
registry's floor of 40 to that number and cut no crop at all. The grid value still ranks a
track's detections against each other, and it is not stored on the crop, so the registry
treats the crop as unmeasured rather than failed. Pure: no I/O.
"""

from __future__ import annotations

from typing import Any, Final

from node_middleware.faces import SANDBOX_MERGE_SIMILARITY, SANDBOX_SEARCH_THRESHOLD

SEARCH_THRESHOLD: Final[float] = SANDBOX_SEARCH_THRESHOLD
JOIN_SIMILARITY: Final[float] = SANDBOX_MERGE_SIMILARITY
WEAK_AGREEMENT: Final[int] = 2
#: Default crops cut per track (1.0.2: 2, was 3); ``cropsPerTrack`` overrides it (1 to 3).
CROPS_PER_TRACK: Final[int] = 2
MAX_CROPS_PER_TRACK: Final[int] = 3
#: Best crops kept per hour face (the registry resolve takes at most 3).
CROPS_PER_FACE: Final[int] = 3
#: Default minimum box height (1.0.2: 120 px, was 80); ``minBoxHeightPx`` overrides it.
MIN_BOX_HEIGHT_PX: Final[float] = 120.0
#: The registry refuses a crop below this height, so the setting never goes lower.
REGISTRY_MIN_BOX_HEIGHT_PX: Final[float] = 80.0
MAX_MIN_BOX_HEIGHT_PX: Final[float] = 1080.0
MAX_YAW: Final[float] = 35.0


def usable(detection: dict[str, Any], min_height_px: float = MIN_BOX_HEIGHT_PX) -> bool:
    """The registry's crop geometry on one grid detection (height and yaw; no sharpness)."""
    if float(detection.get("height_px") or 0) < min_height_px:
        return False
    return abs(float(detection.get("yaw") or 0)) <= MAX_YAW


def crop_score(detection: dict[str, Any]) -> tuple[float, float, int]:
    """Rank crops: taller box first, then sharper, then earlier (stable)."""
    return (
        float(detection.get("height_px") or 0),
        float(detection.get("sharpness") or 0),
        -int(detection.get("t_ms") or 0),
    )


def pick_crops(
    detections: list[dict[str, Any]],
    limit: int = CROPS_PER_TRACK,
    min_height_px: float = MIN_BOX_HEIGHT_PX,
) -> list[dict[str, Any]]:
    """Up to ``limit`` usable detections of one track, best first, one per frame."""
    seen: set[int] = set()
    out: list[dict[str, Any]] = []
    usable_dets = (d for d in detections if usable(d, min_height_px))
    for det in sorted(usable_dets, key=crop_score, reverse=True):
        if int(det["t_ms"]) in seen:
            continue
        seen.add(int(det["t_ms"]))
        out.append(det)
        if len(out) >= limit:
            break
    return out


def merge_best_crops(
    current: list[dict[str, Any]], new: list[dict[str, Any]], limit: int = CROPS_PER_FACE
) -> list[dict[str, Any]]:
    """A face's best crops after adding ``new`` (keyed by crop key, best first)."""
    by_key = {str(c["key"]): c for c in current or []}
    for crop in new:
        by_key[str(crop["key"])] = crop
    ranked = sorted(
        by_key.values(),
        key=lambda c: (
            float((c.get("quality") or {}).get("heightPx") or 0),
            float((c.get("quality") or {}).get("sharpness") or 0),
            -int(c.get("frameTimeMs") or 0),
        ),
        reverse=True,
    )
    return ranked[:limit]


def join_face(
    hits: list[tuple[str, float]],
    face_of_track: dict[str, str],
    co_present: set[str],
) -> tuple[str, float]:
    """The hour face a new track joins, or ``("", best)``.

    ``hits``: ``(other trackId, similarity)`` for every search hit of the track's crops.
    ``face_of_track``: the hour face of every known track. ``co_present``: faces seen in
    the same frame as the track.
    """
    best: dict[str, float] = {}
    weak: dict[str, int] = {}
    for track_id, similarity in hits:
        face = face_of_track.get(track_id)
        if not face or face in co_present or similarity < SEARCH_THRESHOLD:
            continue
        best[face] = max(best.get(face, 0.0), similarity)
        weak[face] = weak.get(face, 0) + 1
    qualifying = [
        (score, face)
        for face, score in best.items()
        if score >= JOIN_SIMILARITY or weak.get(face, 0) >= WEAK_AGREEMENT
    ]
    if not qualifying:
        return "", max(best.values(), default=0.0)
    score, face = max(qualifying, key=lambda sf: (sf[0], -int(sf[1][1:] or 0)))
    return face, score
