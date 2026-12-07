"""Celebrity evidence for live hour faces (person-faces).

Only when the deployment enables celebrity naming (``FACES_CELEBRITY_NAMING_ENABLED``)
and the pipeline variable ``face_celebrity_evidence`` is on. ``RecognizeCelebrities`` runs
on up to :data:`MAX_CROPS_PER_FACE` of a face's best crops (already in the hour state),
for faces with no card pair and no identify match at 99 or more, once per hour face and
again only when its best crop changed, at most :data:`MAX_FACES_PER_RUN` faces per run.
1.0.1: a crop already asked in the hour is not asked again; its matches are kept in the
hour document (``celebrity_crops``, dropped at the seal), and the vote is the same.
The vote is the middleware's ``celebrity_vote`` with its constants (imported, not copied).

A celebrity name counts only when it folds equal to a card or spoken name of the same
hour; then the face's evidence is marked ``corroborated``. It never sets a person, mints,
binds or enrolls.
"""

from __future__ import annotations

import os
from typing import Any, Final

from node_middleware.faces import (
    NAME_VOTE_INSTANT_SCORE,
    NAME_VOTE_MIN_DATAPOINTS,
    NAME_VOTE_MIN_SCORE,
    celebrity_vote,
)

MAX_CROPS_PER_FACE: Final[int] = 12
MAX_FACES_PER_RUN: Final[int] = 15
ENV_CELEBRITY_NAMING_ENABLED = "FACES_CELEBRITY_NAMING_ENABLED"
VOTE_CONSTANTS: Final[dict[str, float]] = {
    "min_datapoints": NAME_VOTE_MIN_DATAPOINTS,
    "min_score": NAME_VOTE_MIN_SCORE,
    "instant_score": NAME_VOTE_INSTANT_SCORE,
}


def enabled(setting: Any) -> bool:
    """The deployment flag AND the pipeline variable."""
    flag = os.environ.get(ENV_CELEBRITY_NAMING_ENABLED, "").strip().lower() == "true"
    if isinstance(setting, str):
        setting = setting.strip().lower() not in ("", "false", "0", "no", "off")
    return flag and bool(setting)


def fold(name: Any) -> str:
    return " ".join(str(name or "").split()).casefold()


def recognize_one(rekognition: Any, bucket: str, crop: dict[str, Any]) -> list[list[Any]] | None:
    """One crop's ``RecognizeCelebrities`` matches as ``[name, confidence, id]``; ``None``
    when the call failed (an unreadable crop counts as no match and is asked again later)."""
    try:
        response = rekognition.recognize_celebrities(
            Image={"S3Object": {"Bucket": bucket, "Name": crop["key"]}}
        )
    except Exception:  # noqa: BLE001 - one unreadable crop is not the face
        return None
    return [
        [
            str(face.get("Name") or ""),
            float(face.get("MatchConfidence") or 0),
            str(face.get("Id") or ""),
        ]
        for face in response.get("CelebrityFaces") or []
    ]


def vote_of(results: list[list[list[Any]] | None]) -> dict[str, Any]:
    """The celebrity evidence from each crop's matches, in crop order."""
    matches = [
        (str(m[0]), float(m[1]), str(m[2])) for crop_matches in results for m in crop_matches or []
    ]
    vote = celebrity_vote(matches)
    return {
        "name": vote.name or None,
        "votes": vote.datapoints,
        "best": round(vote.score, 2) if vote.score else None,
        "decided": vote.decided,
    }


def recognize(
    rekognition: Any, bucket: str, crops: list[dict[str, Any]]
) -> tuple[dict[str, Any], int]:
    """``(celebrity, calls)``: the vote over the crops' ``RecognizeCelebrities`` results."""
    chosen = crops[:MAX_CROPS_PER_FACE]
    return vote_of([recognize_one(rekognition, bucket, crop) for crop in chosen]), len(chosen)


def corroborated(celebrity: dict[str, Any] | None, hour_names: set[str]) -> bool:
    """A decided celebrity name that folds equal to a card or spoken name of the hour."""
    name = fold((celebrity or {}).get("name"))
    return bool(name) and bool((celebrity or {}).get("decided")) and name in hour_names
