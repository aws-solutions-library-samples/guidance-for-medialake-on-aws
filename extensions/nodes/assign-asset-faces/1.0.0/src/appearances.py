"""Appearance rows for a VoD asset: who is on screen (person-faces).

One row per face cluster, from ``face-name``'s row (its time range and presence
intervals), with the person decided in this order:

1. a reviewer's decision for the face (``HUMANDECISION#`` under the faces assignment id)
   → ``human``;
2. a card + face pair in this asset → ``name_card``;
3. identify at 99 or more → ``collection_match``;
4. the face's global cluster bound via card or a reviewer → ``collection_match``;
5. the cluster bound via a voice → ``voice_face_match``;
6. an unnamed global face → label ``Face {n}``, ``globalFaceId``, ``machine_recurrence``;
7. ``hour_only`` → label ``Face F{n}``, scope-only, ``none``.

A celebrity vote never names: ``face-name``'s ``celebrity_vote`` label is
replaced by this order, and the vote stays on the row as evidence. When two sources name
different persons for one face, the higher row wins and the face is reported as a
conflict for the caller to raise. Pure: no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class FaceDecision:
    """What is known about one face (``F{n}``) of the asset."""

    face: str
    cluster_id: str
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

    def decide(self) -> tuple[str, str, str]:
        """``(personId, label, nameSource)`` by the on-screen order above."""
        candidates: list[tuple[str, str, str]] = []
        if self.human:
            candidates.append((self.human, "", "human"))
        if self.card_person or self.card_name:
            candidates.append((self.card_person, self.card_name, "name_card"))
        if self.identify_person and self.identify_score >= 99.0:
            candidates.append((self.identify_person, self.identify_name, "collection_match"))
        if self.bound_person and self.bound_via in ("card", "confirmed"):
            candidates.append((self.bound_person, self.bound_name, "collection_match"))
        if self.bound_person and self.bound_via == "voice":
            candidates.append((self.bound_person, self.bound_name, "voice_face_match"))
        persons = [p for p, _n, _s in candidates if p]
        self.conflicts = sorted({p for p in persons if persons and p != persons[0]})
        if candidates:
            person, name, source = candidates[0]
            if not name:
                name = next((n for p, n, _s in candidates if p == person and n), "")
            return person, name, source
        if self.persistent and self.global_face_id:
            return "", f"Face {self.number}", "machine_recurrence"
        return "", f"Face {self.face}", "none"


def rows(
    base_rows: list[dict[str, Any]],
    decisions: dict[str, FaceDecision],
    *,
    assignment_id: str,
    names: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """``face-name``'s rows with the decided person and the face fields.

    ``decisions`` is keyed by cluster id. A row whose cluster has no decision (no face
    resolved, for example under ``off``) is passed through with its celebrity label
    removed, so no celebrity vote names anyone.
    """
    out: list[dict[str, Any]] = []
    for row in base_rows:
        payload = dict(row.get("payload") or {})
        cluster_id = str(payload.get("clusterId") or "")
        decision = decisions.get(cluster_id)
        if payload.get("nameSource") == "celebrity_vote":
            payload.pop("label", None)
            payload.pop("confidence", None)
            payload["nameSource"] = "none"
        if decision is not None:
            person, label, source = decision.decide()
            if person and not label:
                label = (names or {}).get(person, "")
            payload.pop("personId", None)
            if person:
                payload["personId"] = person
            if label:
                payload["label"] = label
            payload["nameSource"] = source
            payload["hourFaceId"] = decision.face
            if assignment_id:
                payload["faceAssignmentId"] = assignment_id
            if decision.global_face_id:
                payload["globalFaceId"] = decision.global_face_id
            if source == "collection_match" and decision.identify_score:
                payload["confidence"] = round(decision.identify_score / 100.0, 4)
        out.append({**row, "payload": payload})
    return out
