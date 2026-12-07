"""Card + face pairs in a live hour (person-faces).

A name card read by ``read-lower-thirds`` at frame time t (the filmstrip frame's own
time, read from its key) pairs with hour face F when:

* F is the single dominant face (:func:`cooccurrence.dominant_face`) in the ``faces``
  frame on the same 2 s grid step;
* the speaker whose turn contains t (ignoring the turn's first :data:`EDGE_MS`) is talking
  at t — the card belongs to the person speaking, not to the reading's window-local
  speaker id;
* this holds on at least :data:`MIN_CARD_FRAMES` distinct card frames for the same
  (folded card name, F).

Readings accumulate in the ``hour-faces`` document (``card_readings``), so a pair can form
from cards read in different runs. Pure: no I/O.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Final

from cooccurrence import EDGE_MS, Turn, dominant_face

MIN_CARD_FRAMES: Final[int] = 2
#: Readings kept in the hour document (the oldest are dropped).
MAX_READINGS: Final[int] = 500
_FRAME_KEY = re.compile(r"/(\d{8,})\.jpg$")


@dataclass(frozen=True)
class CardPair:
    speaker: str
    name: str
    face: str
    frames: int


def fold(name: Any) -> str:
    return " ".join(str(name or "").split()).casefold()


def frame_time_ms(frame: dict[str, Any]) -> int | None:
    """The card frame's time on the hour: its filmstrip key, else ``time`` (seconds)."""
    match = _FRAME_KEY.search(str(frame.get("frameUri") or ""))
    if match:
        return int(match.group(1))
    try:
        return int(round(float(frame.get("time")) * 1000))
    except (TypeError, ValueError):
        return None


def readings(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``{t_ms, name}`` for every frame whose analysis read a name card."""
    out: list[dict[str, Any]] = []
    for frame in frames or []:
        if not isinstance(frame, dict):
            continue
        analysis = frame.get("analysis") if isinstance(frame.get("analysis"), dict) else {}
        name = str(analysis.get("name") or "").strip()
        if not analysis.get("nameCard") or not name or analysis.get("unreadable"):
            continue
        t_ms = frame_time_ms(frame)
        if t_ms is None:
            continue
        out.append({"t_ms": t_ms, "name": name[:256]})
    return out


def merge_readings(stored: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen = {(int(r["t_ms"]), fold(r["name"])) for r in stored or []}
    merged = [dict(r) for r in stored or []]
    for reading in new:
        key = (int(reading["t_ms"]), fold(reading["name"]))
        if key not in seen:
            seen.add(key)
            merged.append(dict(reading))
    merged.sort(key=lambda r: int(r["t_ms"]))
    return merged[-MAX_READINGS:]


def speaker_at(turns: list[Turn], t_ms: int) -> str:
    """The speaker talking at ``t_ms`` (inside a turn, past its first second), or ``""``."""
    found = {turn.speaker for turn in turns if turn.start_ms + EDGE_MS <= t_ms < turn.end_ms}
    return next(iter(found)) if len(found) == 1 else ""


def grid_time(t_ms: int, interval_ms: int) -> int:
    return int(round(t_ms / interval_ms)) * interval_ms


def pairs(
    stored_readings: list[dict[str, Any]],
    turns: list[Turn],
    frame_faces: dict[str, dict[str, float]],
    interval_ms: int,
) -> list[CardPair]:
    """Every (card name, face) pair seen on at least :data:`MIN_CARD_FRAMES` card frames.

    A name that pairs with two faces pairs with neither (the card is ambiguous).
    """
    votes: dict[str, dict[str, set[int]]] = {}
    names: dict[str, str] = {}
    speakers: dict[tuple[str, str], dict[str, int]] = {}
    for reading in stored_readings or []:
        t_ms = int(reading["t_ms"])
        speaker = speaker_at(turns, t_ms)
        if not speaker:
            continue
        faces = frame_faces.get(str(grid_time(t_ms, interval_ms))) or {}
        face = dominant_face({k: float(v) for k, v in faces.items()})
        if not face:
            continue
        key = fold(reading["name"])
        names.setdefault(key, str(reading["name"]))
        votes.setdefault(key, {}).setdefault(face, set()).add(grid_time(t_ms, interval_ms))
        tally = speakers.setdefault((key, face), {})
        tally[speaker] = tally.get(speaker, 0) + 1
    out: list[CardPair] = []
    for key, by_face in sorted(votes.items()):
        qualifying = [
            (face, len(times)) for face, times in by_face.items() if len(times) >= MIN_CARD_FRAMES
        ]
        if len(qualifying) != 1:
            continue
        face, count = qualifying[0]
        tally = speakers.get((key, face)) or {}
        speaker = max(sorted(tally), key=lambda s: tally[s]) if tally else ""
        out.append(CardPair(speaker=speaker, name=names[key], face=face, frames=count))
    return out
