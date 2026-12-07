"""The co-occurrence rule: which on-screen face is evidence for which speaker (person-faces).

Faces decide who is on screen; they count as evidence for naming a speaker only under
this rule. For speaker H with turns T_H, over the sampled
frames:

* frames within :data:`EDGE_MS` of a turn's start or end are ignored (diarization
  boundaries and cutaways);
* a turn **counts** when it has at least :data:`MIN_FRAMES_PER_TURN` sampled frames;
* F is **dominant in a frame** when it is the only face, or its box area is at least
  :data:`DOMINANCE_RATIO` times the next largest; F is **dominant in a turn** when it is
  dominant in more than half of the turn's sampled frames;
* F is **evidence for H** when F is dominant in more than half of H's counting turns and
  in at least :data:`MIN_TURNS` of them, and F appears (any size) in at most
  :data:`MAX_OTHER_SHARE` of the sampled frames of other speakers' counting turns;
* at most one F is evidence for H: if two qualify, neither is.

The same code ships in ``assign-hour-faces`` (live); nodes share no source, so the two
copies and their unit cases are kept identical. Pure: no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final

#: Frames this close to a turn's start or end are ignored.
EDGE_MS: Final[int] = 1000
#: Sampled frames a turn needs to count.
MIN_FRAMES_PER_TURN: Final[int] = 2
#: Box-area ratio over the next face that makes a face dominant in a frame.
DOMINANCE_RATIO: Final[float] = 1.5
#: Counting turns a face must dominate.
MIN_TURNS: Final[int] = 2
#: Share of the other speakers' sampled frames a face may appear in.
MAX_OTHER_SHARE: Final[float] = 0.05

CONSTANTS: Final[dict[str, float]] = {
    "edge_ms": EDGE_MS,
    "min_frames_per_turn": MIN_FRAMES_PER_TURN,
    "dominance_ratio": DOMINANCE_RATIO,
    "min_turns": MIN_TURNS,
    "max_other_share": MAX_OTHER_SHARE,
}


@dataclass(frozen=True)
class Turn:
    speaker: str
    start_ms: int
    end_ms: int


@dataclass
class SpeakerEvidence:
    """What the rule found for one speaker (reported for validation V-07)."""

    speaker: str
    face: str = ""
    counting_turns: int = 0
    dominant_turns: int = 0
    other_share: float = 0.0
    candidates: list[str] = field(default_factory=list)
    reason: str = ""

    def as_row(self) -> dict[str, Any]:
        return {
            "speaker": self.speaker,
            "face": self.face or None,
            "counting_turns": self.counting_turns,
            "dominant_turns": self.dominant_turns,
            "other_share": round(self.other_share, 4),
            "candidates": list(self.candidates),
            "reason": self.reason or None,
        }


def dominant_face(frame: dict[str, float]) -> str:
    """The dominant face of one frame (``{face: box area}``), or ``""``."""
    if not frame:
        return ""
    ranked = sorted(frame.items(), key=lambda kv: (-kv[1], kv[0]))
    if len(ranked) == 1:
        return ranked[0][0]
    top, area = ranked[0]
    runner = ranked[1][1]
    if runner <= 0:
        return top
    return top if area >= DOMINANCE_RATIO * runner else ""


def _turn_frames(turn: Turn, frames: list[tuple[int, dict[str, float]]]) -> list[dict[str, float]]:
    low, high = turn.start_ms + EDGE_MS, turn.end_ms - EDGE_MS
    return [faces for time_ms, faces in frames if low <= time_ms <= high]


def evidence(
    turns: list[Turn], frames: list[tuple[int, dict[str, float]]]
) -> dict[str, SpeakerEvidence]:
    """The rule for every speaker. ``frames``: ``(time ms, {face: box area})``, sorted.

    A frame with no faces is still a sampled frame (it counts toward a turn's frames and
    toward the other speakers' share), because a wide shot of nobody is evidence too.
    """
    by_speaker: dict[str, list[list[dict[str, float]]]] = {}
    for turn in turns:
        sampled = _turn_frames(turn, frames)
        if len(sampled) >= MIN_FRAMES_PER_TURN:
            by_speaker.setdefault(turn.speaker, []).append(sampled)
        else:
            by_speaker.setdefault(turn.speaker, [])
    out: dict[str, SpeakerEvidence] = {}
    for speaker, own_turns in by_speaker.items():
        found = SpeakerEvidence(speaker=speaker, counting_turns=len(own_turns))
        if not own_turns:
            found.reason = "no_counting_turns"
            out[speaker] = found
            continue
        dominant_in: dict[str, int] = {}
        for sampled in own_turns:
            counts: dict[str, int] = {}
            for faces in sampled:
                face = dominant_face(faces)
                if face:
                    counts[face] = counts.get(face, 0) + 1
            for face, count in counts.items():
                if count * 2 > len(sampled):
                    dominant_in[face] = dominant_in.get(face, 0) + 1
        others = [
            faces
            for other, turns_of in by_speaker.items()
            if other != speaker
            for t in turns_of
            for faces in t
        ]
        qualifying: list[tuple[str, int, float]] = []
        for face, count in dominant_in.items():
            if count * 2 <= len(own_turns) or count < MIN_TURNS:
                continue
            share = sum(1 for faces in others if face in faces) / len(others) if others else 0.0
            if share <= MAX_OTHER_SHARE:
                qualifying.append((face, count, share))
        found.candidates = sorted(face for face, _c, _s in qualifying)
        if len(qualifying) == 1:
            face, count, share = qualifying[0]
            found.face, found.dominant_turns, found.other_share = face, count, share
        elif len(qualifying) > 1:
            found.reason = "two_faces_qualify"
        else:
            found.reason = "no_face_qualifies"
            if dominant_in:
                best = max(dominant_in.items(), key=lambda kv: (kv[1], kv[0]))
                found.dominant_turns = best[1]
        out[speaker] = found
    return out


def frames_from_clusters(
    faces: list[dict[str, Any]], times: dict[int, int]
) -> list[tuple[int, dict[str, float]]]:
    """``(time ms, {face: area})`` for every sampled frame, from the clusters' intervals.

    ``faces``: ``{face, intervals: [[first, last], …], area}``. Every sampled frame index
    in ``times`` is listed, with or without faces. The area is the face's median best-frame
    box area: ``face-track`` keeps boxes for its best frames only, so a per-frame area is
    not available, and a track's size moves little within a shot.
    """
    present: dict[int, dict[str, float]] = {index: {} for index in times}
    for face in faces:
        area = float(face.get("area") or 0.0)
        for first, last in face.get("intervals") or []:
            for index in range(int(first), int(last) + 1):
                if index in present:
                    present[index][str(face["face"])] = area
    return sorted((times[index], faces_at) for index, faces_at in present.items())
