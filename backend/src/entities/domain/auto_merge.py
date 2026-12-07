"""The post-fusion automatic merge of name variants (person-faces, decision U9b).

A live hour's decision point (``reconcile-live-partition`` 1.6.0) sees a speaker whose own
name card names person P1 while the speaker's voice cluster, or the face on screen in the
speaker's turns, names P2. When P1 and P2 are spellings of one name ("Jensen" and "Jensen
Huang"), the two are very likely one person. This module decides, as a pure function,
whether the entities domain may merge them without a reviewer:

1. a ``name.variant`` proposal exists for the pair, or the best name similarity over both
   persons' names and aliases is at least :data:`MIN_NAME_SIMILARITY`;
2. the biometric basis is name evidence: a voice cluster bound via a card or a reviewer,
   or a face matched at 99 or more, or a face cluster bound via a card or a reviewer. A
   face bound through a voice, or a sentence voice tag, never qualifies;
3. the agreement was seen with name evidence (condition 2's bases) in at least
   :data:`MIN_AGREEMENT_HOURS` distinct hours; an hour that saw only a weak basis stays
   evidence on the item but does not count;
4. no match exclusion between them, neither is ``human_confirmed``, and the two were never
   both carded in one hour (two carded people are two people);
5. the tenant's face and voice switches are both ``persistent``.

Anything else leaves the agreement as evidence on the ``name.variant`` item for a reviewer.

The survivor is the person with more assets; on a tie the older entity; on a tie of both,
the smaller id (so the answer never depends on argument order). Pure: no I/O, no clock.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from domain.name_match import best_name_similarity

#: Condition 1's floor when no ``name.variant`` proposal exists for the pair.
MIN_NAME_SIMILARITY: Final[float] = 0.60
#: Condition 3: distinct hours that saw the same agreement.
MIN_AGREEMENT_HOURS: Final[int] = 2

#: The bases a decision point reports. Condition 2 accepts only :data:`NAME_EVIDENCE_BASES`.
BASES: Final[frozenset[str]] = frozenset(
    {
        "voice_card",
        "voice_confirmed",
        "voice_tag",
        "face_identify",
        "face_card",
        "face_confirmed",
        "face_voice",
    }
)
NAME_EVIDENCE_BASES: Final[frozenset[str]] = frozenset(
    {"voice_card", "voice_confirmed", "face_identify", "face_card", "face_confirmed"}
)

#: Why an agreement is not merged automatically (stable codes, shown on the item).
NOT_VARIANT: Final[str] = "not_variant"
BASIS_NOT_NAME_EVIDENCE: Final[str] = "basis_not_name_evidence"
TOO_FEW_HOURS: Final[str] = "too_few_hours"
MATCH_EXCLUSION: Final[str] = "match_exclusion"
HUMAN_CONFIRMED: Final[str] = "human_confirmed"
TWO_CARDS: Final[str] = "two_cards"
NOT_PERSISTENT: Final[str] = "not_persistent"
PERSON_NOT_ACTIVE: Final[str] = "person_not_active"


@dataclass(frozen=True)
class Person:
    """What the rule reads about one side of the pair."""

    entity_id: str
    name: str = ""
    aliases: tuple[str, ...] = ()
    asset_count: int = 0
    created_at: str = ""
    verification_state: str = ""
    active: bool = True

    @property
    def names(self) -> list[str]:
        return [n for n in (self.name, *self.aliases) if n]


@dataclass(frozen=True)
class Agreement:
    """The facts about one (card person, biometric person) pair at decision time."""

    card: Person
    biometric: Person
    proposal_exists: bool
    bases: frozenset[str]
    hours: frozenset[str]
    excluded: bool
    two_cards: bool
    faces_persistent: bool
    voices_persistent: bool
    #: The hours whose report had a name-evidence basis (condition 3 counts these).
    name_hours: frozenset[str] = frozenset()


def similarity(a: Person, b: Person) -> float:
    """The best name similarity over both persons' names and aliases."""
    return round(best_name_similarity(a.names, b.names), 4)


def is_variant(a: Person, b: Person, *, proposal_exists: bool) -> bool:
    """Condition 1: the pair is a name-variant question at all."""
    return proposal_exists or similarity(a, b) >= MIN_NAME_SIMILARITY


def refusals(agreement: Agreement) -> list[str]:
    """Every condition the agreement fails, in condition order; empty means merge."""
    out: list[str] = []
    card, bio = agreement.card, agreement.biometric
    if not (card.active and bio.active):
        out.append(PERSON_NOT_ACTIVE)
    if not is_variant(card, bio, proposal_exists=agreement.proposal_exists):
        out.append(NOT_VARIANT)
    if not agreement.bases & NAME_EVIDENCE_BASES:
        out.append(BASIS_NOT_NAME_EVIDENCE)
    if len(agreement.name_hours) < MIN_AGREEMENT_HOURS:
        out.append(TOO_FEW_HOURS)
    if agreement.excluded:
        out.append(MATCH_EXCLUSION)
    if "human_confirmed" in (card.verification_state, bio.verification_state):
        out.append(HUMAN_CONFIRMED)
    if agreement.two_cards:
        out.append(TWO_CARDS)
    if not (agreement.faces_persistent and agreement.voices_persistent):
        out.append(NOT_PERSISTENT)
    return out


def survivor(a: Person, b: Person) -> str:
    """The person the other is merged into: more assets, then older, then the smaller id."""

    def rank(p: Person) -> tuple[int, str, str]:
        # An empty created_at sorts last among equals, so a row with no date never wins
        # the age tie over a dated one.
        return (-int(p.asset_count or 0), p.created_at or "~", p.entity_id)

    return min((a, b), key=rank).entity_id
