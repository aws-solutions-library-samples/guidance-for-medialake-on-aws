"""The live hour's ``appearances.people`` lane: who is on screen (person-faces).

**Who a face is** (``FaceDecision.decide``), the on-screen order:

1. a reviewer's decision for the face (``HUMANDECISION#`` under the faces assignment id)
   → ``human``;
2. a card + face pair in this hour → ``name_card``;
3. identify at 99 or more → ``collection_match``;
4. the face's global cluster bound via a card or a reviewer → ``collection_match``;
5. the cluster bound via a voice → ``voice_face_match``;
6. an unnamed global face → label ``Face {n}``, ``machine_recurrence``;
7. otherwise (``hour_only``, or not resolved yet) → label ``Face F{n}``, ``none``.

A celebrity vote never names; it is evidence on the review item only. When
two sources name different persons for one face, the higher wins and the face is reported
as a conflict for the caller to raise.

**The hour's decision**. ``reconcile-live-partition`` 1.6.0 decides each
face again on screen (``hour.fusion.faces``: a reviewer's decision, then the card + face
pair resolved by the hour's names) after this node's ``assign`` ran; the ``appearances``
step reads that verdict first (:func:`on_screen`).

**Rows** (the pattern): one row per contiguous on-screen interval of a face, gaps of
at most :data:`MERGE_GAP_MS` merged, each with ``label`` (only when no ``personId``),
``confidence`` (identify similarity / 100, or 1.0 for human and card), ``personId``,
``nameSource``, ``globalFaceId``, ``hourFaceId`` and ``faceAssignmentId``. Each run
builds the rows the hour should have now, compares them with the lane and rewrites from
the first row that differs. Pure: no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final

#: On-screen intervals closer than this are one row.
MERGE_GAP_MS: Final[int] = 4000
#: A face needs this much screen time in the hour to get rows (crowds, B-roll).
MIN_SCREEN_MS: Final[int] = 4000
#: ``update-asset-metadata``'s per-slice cap.
MAX_SLICE_ROWS: Final[int] = 1000
_COMPARED = (
    "hourFaceId",
    "personId",
    "label",
    "nameSource",
    "globalFaceId",
    "faceAssignmentId",
    "confidence",
)


@dataclass
class FaceDecision:
    face: str
    human: str = ""
    card_person: str = ""
    card_name: str = ""
    identify_person: str = ""
    identify_name: str = ""
    identify_score: float = 0.0
    global_face_id: str = ""
    number: int = 0
    bound_person: str = ""
    bound_name: str = ""
    bound_via: str = ""
    persistent: bool = False
    conflicts: list[str] = field(default_factory=list)
    #: What the decision rests on, finer than ``nameSource``: ``human``,
    #: ``card_pair``, ``identify``, ``cluster_card``, ``cluster_confirmed``,
    #: ``cluster_voice`` or ``unnamed``. The speaker decision point
    #: (``reconcile-live-partition`` 1.6.0) lets only a name-grade basis name a speaker.
    basis: str = ""

    def decide(self) -> tuple[str, str, str]:
        """``(personId, name, nameSource)`` by the on-screen order."""
        candidates: list[tuple[str, str, str, str]] = []
        if self.human:
            candidates.append((self.human, "", "human", "human"))
        if self.card_person or self.card_name:
            candidates.append((self.card_person, self.card_name, "name_card", "card_pair"))
        if self.identify_person and self.identify_score >= 99.0:
            candidates.append(
                (self.identify_person, self.identify_name, "collection_match", "identify")
            )
        if self.bound_person and self.bound_via in ("card", "confirmed"):
            candidates.append(
                (
                    self.bound_person,
                    self.bound_name,
                    "collection_match",
                    f"cluster_{self.bound_via}",
                )
            )
        if self.bound_person and self.bound_via == "voice":
            candidates.append(
                (self.bound_person, self.bound_name, "voice_face_match", "cluster_voice")
            )
        persons = [c[0] for c in candidates if c[0]]
        self.conflicts = sorted({p for p in persons if p != persons[0]}) if persons else []
        if candidates:
            person, name, source, self.basis = candidates[0]
            if not name:
                name = next((c[1] for c in candidates if c[0] == person and c[1]), "")
            return person, name, source
        self.basis = "unnamed"
        if self.persistent and self.global_face_id and self.number:
            return "", f"Face {self.number}", "machine_recurrence"
        return "", f"Face {self.face}", "none"

    def confidence(self, source: str) -> float:
        if source in ("human", "name_card"):
            return 1.0
        if source == "collection_match" and self.identify_score:
            return round(self.identify_score / 100.0, 4)
        return 0.0


def intervals(
    frames: list[list[int]], interval_ms: int, gap_ms: int = MERGE_GAP_MS
) -> list[tuple[int, int]]:
    """``[start_ms, end_ms)`` on-screen intervals from a face's inclusive frame intervals."""
    out: list[list[int]] = []
    for first, last in sorted((int(a), int(b)) for a, b in frames or []):
        end = last + interval_ms
        if out and first - out[-1][1] <= gap_ms:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([first, end])
    return [(a, b) for a, b in out]


def on_screen(assigned: dict[str, Any] | None, decided: dict[str, Any] | None) -> dict[str, Any]:
    """Who a face is on the lane: the hour's decision when it has one, else ``assign``'s.

    ``decided`` is ``reconcile-live-partition`` 1.6.0's on-screen verdict
    (``hour.fusion.faces[F]``: ``nameSource``, ``personId`` or ``label``), which adds a
    reviewer's decision on the face and a card + face pair resolved by the hour's names
    after ``assign`` ran. The global face id and the confidence stay
    ``assign``'s; a confidence is kept only for the source it was measured for.
    """
    assigned = dict(assigned or {})
    if not isinstance(decided, dict) or not decided.get("nameSource"):
        return assigned
    out = {k: v for k, v in assigned.items() if k not in ("personId", "label", "nameSource")}
    out["nameSource"] = str(decided["nameSource"])
    if decided.get("personId"):
        out["personId"] = str(decided["personId"])
    else:
        out["label"] = decided.get("label") or assigned.get("label")
    if out["nameSource"] in ("human", "name_card"):
        out["confidence"] = 1.0
    elif out["nameSource"] != assigned.get("nameSource"):
        out.pop("confidence", None)
    return out


def desired_rows(
    faces: dict[str, dict[str, Any]],
    face_people: dict[str, dict[str, Any]],
    *,
    assignment_id: str,
    interval_ms: int,
    to_ms: int,
    decided: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Every row the hour's lane should hold up to ``to_ms``, sorted by start.

    ``decided``: the hour's on-screen decisions (:func:`on_screen`), keyed by face.
    """
    rows: list[dict[str, Any]] = []
    for face, entry in faces.items():
        if int(entry.get("screen_ms") or 0) < MIN_SCREEN_MS:
            continue
        person = on_screen(face_people.get(face), (decided or {}).get(face))
        for start, end in intervals(entry.get("frames") or [], interval_ms):
            if start >= to_ms:
                continue
            row: dict[str, Any] = {
                "start_ms": start,
                "end_ms": min(end, to_ms),
                "hourFaceId": face,
                "nameSource": str(person.get("nameSource") or "none"),
                "faceAssignmentId": assignment_id,
            }
            if person.get("personId"):
                row["personId"] = str(person["personId"])
            elif person.get("label"):
                row["label"] = str(person["label"])
            else:
                row["label"] = f"Face {face}"
            if person.get("globalFaceId"):
                row["globalFaceId"] = str(person["globalFaceId"])
            if person.get("confidence"):
                row["confidence"] = float(person["confidence"])
            rows.append(row)
    rows.sort(key=lambda r: (r["start_ms"], r["hourFaceId"]))
    return rows


def _same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if (a["start_ms"], a["end_ms"]) != (b["start_ms"], b["end_ms"]):
        return False
    return all(a.get(f) == b.get(f) for f in _COMPARED)


def diff_slice(
    desired: list[dict[str, Any]], existing: list[dict[str, Any]]
) -> tuple[str, dict[str, Any]]:
    """``("write", {from_ms, to_ms, items})`` from the first differing row, or ``("skip", …)``."""
    if not desired:
        return "skip", {"reason": "no_rows"}
    first = None
    for index in range(max(len(desired), len(existing))):
        a = desired[index] if index < len(desired) else None
        b = existing[index] if index < len(existing) else None
        if a is None or b is None or not _same(a, b):
            first = index
            break
    if first is None:
        return "skip", {"reason": "no_change"}
    starts = [r["start_ms"] for r in (desired[first : first + 1] + existing[first : first + 1])]
    rewrite_from = min(starts)
    to_ms = max(max(r["end_ms"] for r in desired), max((r["end_ms"] for r in existing), default=0))
    # Rows of different faces overlap, so a row that starts before ``rewrite_from`` can
    # still be on screen after it. The server keeps every published row whose start lies
    # outside the replace range (and the rows before ``first`` are identical), so only
    # rows that start inside it are sent; re-sending an earlier one would be clipped to
    # the slice and stored a second time beside the kept original.
    items = [r for r in desired if r["start_ms"] >= rewrite_from]
    narrowed = False
    if len(items) > MAX_SLICE_ROWS:
        # Narrow on a start boundary so no row that shares the new start is left out
        # of the write while the server drops it from the range.
        starts = sorted({r["start_ms"] for r in items})
        for start in starts:
            candidate = [r for r in items if r["start_ms"] >= start]
            if len(candidate) <= MAX_SLICE_ROWS:
                items, rewrite_from = candidate, start
                break
        else:
            items, rewrite_from = [r for r in items if r["start_ms"] >= starts[-1]], starts[-1]
        narrowed = True
    return "write", {"from_ms": rewrite_from, "to_ms": to_ms, "items": items, "narrowed": narrowed}


def _rational_ms(value: Any) -> int | None:
    if isinstance(value, dict):
        try:
            return round(float(value.get("value")) / float(value.get("rate") or 1.0) * 1000)
        except (TypeError, ValueError):
            return None
    try:
        return round(float(value) * 1000)
    except (TypeError, ValueError):
        return None


def existing_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The lane's stored rows in the compared shape, sorted like :func:`desired_rows`."""
    out: list[dict[str, Any]] = []
    for row in rows or []:
        time_range = row.get("timeRange") or {}
        start = _rational_ms(time_range.get("start_time") or time_range.get("startTime"))
        duration = _rational_ms(time_range.get("duration"))
        if start is None or duration is None:
            continue
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else row
        entry = {"start_ms": start, "end_ms": start + duration}
        for name in _COMPARED:
            if payload.get(name) not in (None, ""):
                entry[name] = payload[name]
        out.append(entry)
    out.sort(key=lambda r: (r["start_ms"], str(r.get("hourFaceId") or "")))
    return out


def lane_item(row: dict[str, Any]) -> dict[str, Any]:
    """One ``update-asset-metadata`` item: ``timeRange`` plus the row's fields."""
    item: dict[str, Any] = {
        "timeRange": {
            "start_time": {"value": round(row["start_ms"] / 1000.0, 3), "rate": 1},
            "duration": {"value": round((row["end_ms"] - row["start_ms"]) / 1000.0, 3), "rate": 1},
        }
    }
    for name in (
        "label",
        "confidence",
        "personId",
        "nameSource",
        "globalFaceId",
        "hourFaceId",
        "faceAssignmentId",
    ):
        value = row.get(name)
        if value not in (None, ""):
            item[name] = value
    if item.get("personId"):
        item.pop("label", None)
    return item
