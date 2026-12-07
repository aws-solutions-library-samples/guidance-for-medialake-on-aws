"""Card + face pairs for a VoD asset (person-faces, step 4).

A participant whose name came from their **own** on-screen card
(``name_on_screen_origin: own_turn``) was read at the times ``extract-lower-third-frames``
sampled: each of that speaker's turns' start plus ``offsetsSeconds`` (the routed pipeline's
``[3, 7, 12]``, this node's ``cardOffsetsSeconds``), when the offset falls inside the turn.
The card pairs with face F when F is the single dominant face in the extracted frame
nearest that time (within :data:`NEAREST_FRAME_MS`), the speaker is talking at that time
(ignoring the turn's first second), and this holds on at least :data:`MIN_CARD_FRAMES`
distinct card times for the same (card person, F). A pair is the clean evidence that binds
a face cluster to a person (``via: card``). Pure: no I/O.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from typing import Any, Final

from cooccurrence import EDGE_MS, Turn, dominant_face

#: The routed pipeline's ``extract-lower-third-frames`` offsets.
DEFAULT_OFFSETS_SECONDS: Final[tuple[float, ...]] = (3.0, 7.0, 12.0)
#: The nearest extracted frame must be this close to the card time.
NEAREST_FRAME_MS: Final[int] = 1000
#: Distinct card times a pair needs.
MIN_CARD_FRAMES: Final[int] = 2


@dataclass(frozen=True)
class CardPair:
    speaker: str
    name: str
    face: str
    frames: int


def card_times(turns: list[Turn], speaker: str, offsets: tuple[float, ...]) -> list[int]:
    """The times (ms) a card of *speaker* was sampled: turn start + offset, inside the turn."""
    times: list[int] = []
    for turn in turns:
        if turn.speaker != speaker:
            continue
        for offset in offsets:
            at = turn.start_ms + int(float(offset) * 1000)
            if turn.start_ms + EDGE_MS <= at < turn.end_ms:
                times.append(at)
    return sorted(set(times))


def nearest_frame(
    frames: list[tuple[int, dict[str, float]]], stamps: list[int], at: int
) -> dict[str, float] | None:
    """The faces of the extracted frame nearest *at*, within :data:`NEAREST_FRAME_MS`."""
    if not frames:
        return None
    i = bisect.bisect_left(stamps, at)
    best: tuple[int, dict[str, float]] | None = None
    for j in (i - 1, i):
        if 0 <= j < len(frames):
            gap = abs(frames[j][0] - at)
            if gap <= NEAREST_FRAME_MS and (best is None or gap < abs(best[0] - at)):
                best = frames[j]
    return best[1] if best is not None else None


def pairs(
    participants: list[dict[str, Any]],
    turns: list[Turn],
    frames: list[tuple[int, dict[str, float]]],
    offsets: tuple[float, ...] = DEFAULT_OFFSETS_SECONDS,
) -> list[CardPair]:
    """Every (card name, face) pair seen on at least :data:`MIN_CARD_FRAMES` card times.

    ``participants``: the lane's participants (``speaker_id``, ``name_on_screen``,
    ``name_on_screen_origin``). Only own-turn cards pair; a cross-turn card names someone
    else than the speaker on screen.
    """
    stamps = [time_ms for time_ms, _faces in frames]
    found: list[CardPair] = []
    seen: set[tuple[str, str]] = set()
    for participant in participants:
        if str(participant.get("name_on_screen_origin") or "") != "own_turn":
            continue
        speaker = str(participant.get("speaker_id") or "")
        name = str(participant.get("name_on_screen") or participant.get("name") or "").strip()
        if not speaker or not name or (speaker, name) in seen:
            continue
        seen.add((speaker, name))
        votes: dict[str, int] = {}
        for at in card_times(turns, speaker, offsets):
            faces = nearest_frame(frames, stamps, at)
            face = dominant_face(faces or {})
            if face:
                votes[face] = votes.get(face, 0) + 1
        qualifying = [(face, n) for face, n in votes.items() if n >= MIN_CARD_FRAMES]
        if len(qualifying) == 1:
            face, n = qualifying[0]
            found.append(CardPair(speaker=speaker, name=name, face=face, frames=n))
    return found
