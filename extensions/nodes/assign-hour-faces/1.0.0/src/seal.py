"""The ``seal`` step's pure parts: the final resolve and the redaction (person-faces).

At the hour's close every qualifying face is resolved once more (its latest best crops),
then the hour collection is deleted and the ``hour-faces`` document is redacted: the face
vectors' sources (``faces``, ``frame_faces``, crop keys and boxes, card readings, track
data) go; the conclusions a late re-drive of the close path still needs stay
(``assignment_id``, ``turns``, ``speaker_faces``, ``face_people``, ``card_pairs``) with
``sealed: true``. The document expires with the pipeline scope's 7-day TTL. Pure: no I/O.
"""

from __future__ import annotations

from typing import Any, Final

#: What the redacted document keeps.
KEEP: Final[tuple[str, ...]] = (
    "schema",
    "assignment_id",
    "turns",
    "speaker_faces",
    "face_people",
    "card_pairs",
    "covered_until_ms",
)
MAX_RESOLVE: Final[int] = 30
#: 1.0.3: resolving faces per final-resolve request. Thirty in one request ran past the
#: entities API's 35 s limit (HTTP 504 on a test deployment); a window's resolve sends a few.
FINAL_RESOLVE_BATCH: Final[int] = 5
MAX_FACES: Final[int] = 200
MIN_USABLE_CROPS: Final[int] = 3
MIN_SCREEN_MS: Final[int] = 4000


def _usable(crop: dict[str, Any]) -> bool:
    quality = crop.get("quality") or {}
    if quality.get("heightPx") is not None and float(quality["heightPx"]) < 80.0:
        return False
    if quality.get("yaw") is not None and abs(float(quality["yaw"])) > 35.0:
        return False
    return not (quality.get("sharpness") is not None and float(quality["sharpness"]) < 40.0)


def _grid_indexes(frames: list[list[int]], interval_ms: int) -> list[int]:
    out: set[int] = set()
    for first, last in frames or []:
        out.update(range(int(first) // interval_ms, int(last) // interval_ms + 1))
    return sorted(out)[:2000]


def final_resolve_body(
    faces: dict[str, dict[str, Any]],
    frame_faces: dict[str, dict[str, float]],
    *,
    hour_id: str,
    source_asset_id: str,
    assignment_id: str,
    interval_ms: int,
    card_pairs: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """The resolve body of every qualifying face, or ``None`` when none qualifies."""
    names = {str(p.get("faceId")): str(p.get("name") or "") for p in card_pairs or []}
    ranked = sorted(faces.items(), key=lambda kv: -int(kv[1].get("screen_ms") or 0))[:MAX_FACES]
    body_faces: list[dict[str, Any]] = []
    resolving = 0
    for face, entry in ranked:
        frames = _grid_indexes(entry.get("frames") or [], interval_ms)
        if not frames:
            continue
        item: dict[str, Any] = {"faceId": face, "frames": frames}
        crops = [c for c in entry.get("best_crops") or [] if _usable(c)]
        if (
            len(crops) >= MIN_USABLE_CROPS
            and int(entry.get("screen_ms") or 0) >= MIN_SCREEN_MS
            and resolving < MAX_RESOLVE
        ):
            resolving += 1
            item.update(
                resolve=True,
                crops=[
                    {k: c[k] for k in ("key", "frameTimeMs", "box", "quality") if k in c}
                    for c in crops[:3]
                ],
                screenMs=min(int(entry.get("screen_ms") or 0), 7_200_000),
            )
            if names.get(face):
                item["identity"] = {"name": names[face][:256], "nameSource": "card"}
        body_faces.append(item)
    if not resolving:
        return None
    known = {f["faceId"] for f in body_faces}
    pairs: set[tuple[str, str]] = set()
    for present in frame_faces.values():
        listed = sorted(f for f in present if f in known)
        for i, a in enumerate(listed):
            for b in listed[i + 1 :]:
                pairs.add((a, b))
    return {
        "scopeAssetId": hour_id,
        "sourceAssetId": source_asset_id,
        "assignmentId": assignment_id,
        "faces": body_faces,
        "cooccurring": [list(p) for p in sorted(pairs)][:2000],
    }


def final_resolve_batches(
    body: dict[str, Any] | None, size: int = FINAL_RESOLVE_BATCH
) -> list[dict[str, Any]]:
    """1.0.3: ``body`` split into requests of at most ``size`` resolving faces each.

    The first request also carries the frames-only faces. Each request keeps the pairs
    among its own faces; the registry adds the frame overlaps with the faces this
    assignment already stored, so a face resolved in a later request still sees the
    earlier ones. ``[]`` for no body.
    """
    if not body:
        return []
    faces = list(body.get("faces") or [])
    resolving = [f for f in faces if f.get("resolve")]
    rest = [f for f in faces if not f.get("resolve")]
    chunks = [resolving[i : i + size] for i in range(0, len(resolving), max(1, size))]
    out: list[dict[str, Any]] = []
    for index, chunk in enumerate(chunks):
        listed = chunk + rest if index == 0 else chunk
        known = {f["faceId"] for f in listed}
        out.append(
            {
                **body,
                "faces": listed,
                "cooccurring": [
                    p for p in body.get("cooccurring") or [] if p[0] in known and p[1] in known
                ],
            }
        )
    return out


def redacted(doc: dict[str, Any]) -> dict[str, Any]:
    """The sealed document: conclusions only."""
    out = {k: doc[k] for k in KEEP if k in doc}
    out["sealed"] = True
    return out
