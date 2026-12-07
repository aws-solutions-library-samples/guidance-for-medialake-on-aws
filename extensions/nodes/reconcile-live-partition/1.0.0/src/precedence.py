"""One decision point for who a live hour speaker is, and who is on screen (person-faces).

Pure: no I/O, no clock. ``reconcile.decide_run`` builds one :class:`PersonEvidence` per hour
speaker from the hour document, the voice registry's labels read, the faces branch's speaker
evidence and the reviewers' decisions, and :func:`decide_person` names the speaker.

**Speaker precedence**. The highest row with evidence decides:

====  ========================================================  ==========  ====================
Row   Evidence                                                  personId    nameSource
====  ========================================================  ==========  ====================
1     a human (a confirmation in the hour, or a HUMANDECISION#)  yes         ``human``
2     the speaker's own name card                               once known  ``name_card``
3     the voice cluster's person and the face's person agree    yes         ``voice_face_match``
4     the voice cluster bound to a person                       yes         ``voice_match``
5     the face (co-occurrence rule met, name-grade basis)       yes         ``face_match``
6 the sentence voice tag yes ``voice_match``
7     a spoken name                                             no          ``transcript_inference``
====  ========================================================  ==========  ====================

**Disagreeing biometrics are evidence for neither** (rule, kept): when rows 4 and 5,
or rows 4 and 6, name different people, none of rows 4 to 6 is used and the speaker falls
to row 7. A face whose basis is a cluster bound through a voice never supports row 3 or 5
(that would be the voice naming itself). A face's name-grade basis is an identify at 99 or
more, a face cluster bound via a card or a reviewer, or a reviewer's decision on the face.

**Conflicts.** Every lower row naming a person other than the deciding row's raises one
``evidence.conflict`` pair; when the deciding row names nobody (an unresolved card, or the
fall to row 7), the disagreeing biometric rows are the pair. A card that names P1 while
row 3, 4 or 5 names P2 is also an **agreement** the entities domain may turn into an
automatic merge of name variants.

**On screen**: a reviewer's decision on the face, then the hour's card + face
pair (resolved by name now, which ``assign-hour-faces`` could not do before the hour's
names were resolved), then what ``assign-hour-faces`` decided (identify, a bound cluster,
an unnamed global face, the hour label).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: The row each ``nameSource`` comes from (1-based, the design table's order).
ROWS = {
    "human": 1,
    "name_card": 2,
    "voice_face_match": 3,
    "voice_cluster": 4,
    "face_match": 5,
    "voice_tag": 6,
    "transcript_inference": 7,
}
#: Face bases that may name a speaker (rows 3 and 5).
NAME_GRADE_FACE_BASES = frozenset({"identify", "cluster_card", "cluster_confirmed", "human"})
#: A face named through a voice binding: on screen it is the voice's person, but it never
#: names the speaker whose voice bound it.
VOICE_BOUND_FACE_BASIS = "cluster_voice"


@dataclass
class PersonEvidence:
    """Everything the hour knows about one hour speaker ``H{k}``."""

    speaker: str
    human: str = ""
    #: A confirmation in the hour whose name no entity resolves yet.
    human_name: str = ""
    card_name: str = ""
    card_person: str = ""
    voice_cluster_person: str = ""
    voice_cluster_name: str = ""
    voice_cluster_via: str = ""
    voice_tag_person: str = ""
    voice_tag_name: str = ""
    face_id: str = ""
    face_person: str = ""
    face_name: str = ""
    face_basis: str = ""
    spoken_name: str = ""

    def as_record(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v not in ("", None)}


@dataclass
class Decision:
    person_id: str = ""
    name: str = ""
    name_source: str = ""
    row: int = 0
    #: ``(person a, person b)`` pairs to raise as ``evidence.conflict``.
    conflicts: list[tuple[str, str]] = field(default_factory=list)
    #: ``(card person, biometric person, basis)`` for the post-fusion merge.
    agreements: list[tuple[str, str, str]] = field(default_factory=list)
    biometric_disagreement: bool = False

    def as_record(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name_source": self.name_source or None, "row": self.row}
        if self.person_id:
            out["person_id"] = self.person_id
        if self.name:
            out["name"] = self.name
        if self.biometric_disagreement:
            out["biometric_disagreement"] = True
        return out


def _face_usable(ev: PersonEvidence) -> bool:
    return bool(ev.face_person) and ev.face_basis in NAME_GRADE_FACE_BASES


def _voice_basis(via: str) -> str:
    return "voice_confirmed" if via == "confirmed" else "voice_card"


def _face_agreement_basis(basis: str) -> str:
    return {
        "identify": "face_identify",
        "cluster_card": "face_card",
        "cluster_confirmed": "face_confirmed",
        "human": "face_confirmed",
    }.get(basis, "face_voice")


def decide_person(ev: PersonEvidence) -> Decision:
    """The speaker's decided person, name and ``nameSource``."""
    cluster = ev.voice_cluster_person
    face = ev.face_person if _face_usable(ev) else ""
    tag = ev.voice_tag_person
    disagree = bool(cluster and ((face and face != cluster) or (tag and tag != cluster)))
    # (row, person, name, nameSource): every row with evidence, highest first.
    rows: list[tuple[int, str, str, str]] = []
    if ev.human or ev.human_name:
        rows.append((1, ev.human, ev.human_name, "human"))
    if ev.card_name:
        rows.append((2, ev.card_person, ev.card_name, "name_card"))
    if not disagree:
        if cluster and face and cluster == face:
            rows.append((3, cluster, ev.voice_cluster_name or ev.face_name, "voice_face_match"))
        if cluster:
            rows.append((4, cluster, ev.voice_cluster_name, "voice_match"))
        if face:
            rows.append((5, face, ev.face_name, "face_match"))
        if tag:
            rows.append((6, tag, ev.voice_tag_name, "voice_match"))
    if ev.spoken_name:
        rows.append((7, "", ev.spoken_name, "transcript_inference"))

    decision = Decision(biometric_disagreement=disagree)
    if rows:
        row, person, name, source = rows[0]
        decision.row, decision.person_id, decision.name, decision.name_source = (
            row,
            person,
            name,
            source,
        )
    pairs: set[tuple[str, str]] = set()
    if decision.person_id:
        lower = [p for r, p, _n, _s in rows[1:] if p and r < 7]
        if disagree:
            lower += [p for p in (cluster, face, tag) if p]
        for other in lower:
            if other != decision.person_id:
                pairs.add((decision.person_id, other))
    elif disagree:
        if face and face != cluster:
            pairs.add((cluster, face))
        if tag and tag != cluster:
            pairs.add((cluster, tag))
    decision.conflicts = sorted(pairs)

    # the speaker's own card names P1 and row 3, 4 or 5 names P2.
    if ev.card_name and ev.card_person and not (ev.human or ev.human_name) and not disagree:
        if cluster and cluster != ev.card_person:
            decision.agreements.append(
                (ev.card_person, cluster, _voice_basis(ev.voice_cluster_via))
            )
        elif face and face != ev.card_person:
            decision.agreements.append((ev.card_person, face, _face_agreement_basis(ev.face_basis)))
    return decision


# ---------------------------------------------------------------- on screen


@dataclass
class FaceVerdict:
    person_id: str = ""
    name_source: str = "none"
    label: str = ""
    basis: str = ""
    #: The person the faces branch decided, when this decision overrides it.
    overrides: str = ""

    def as_record(self) -> dict[str, Any]:
        out: dict[str, Any] = {"nameSource": self.name_source}
        if self.person_id:
            out["personId"] = self.person_id
        elif self.label:
            out["label"] = self.label
        if self.basis:
            out["basis"] = self.basis
        return out


def decide_onscreen(
    face: str,
    assigned: dict[str, Any] | None,
    *,
    human: str = "",
    card_person: str = "",
) -> FaceVerdict:
    """Who face ``face`` is on screen.

    ``assigned``: ``assign-hour-faces``' ``face_people[face]`` (``personId``, ``nameSource``,
    ``label``, ``basis``). ``card_person``: the person the hour's card + face pair names,
    resolved by the hour's names now.
    """
    assigned = assigned if isinstance(assigned, dict) else {}
    prior = str(assigned.get("personId") or "")
    if human:
        return FaceVerdict(human, "human", basis="human", overrides=prior if prior != human else "")
    if card_person and str(assigned.get("nameSource") or "") != "human":
        return FaceVerdict(
            card_person,
            "name_card",
            basis="card_pair",
            overrides=prior if prior and prior != card_person else "",
        )
    return FaceVerdict(
        prior,
        str(assigned.get("nameSource") or "none"),
        label="" if prior else str(assigned.get("label") or f"Face {face}"),
        basis=str(assigned.get("basis") or ""),
    )
