"""Deciding WHICH person a Wikidata item is, before any picture is considered.

Pure: no network, no AWS, no node middleware. Every rule here is a decision about
whether we are confident enough to publish a photograph of a real human being on
their own profile page, so each one is tested in isolation.

## Why this is stricter than ``resolve-entity-location``

The location node accepts a candidate whose label shares **one** distinctive word
with the query, because a legitimate translation keeps only the distinctive word
(*Eiffel Tower* → *La Tour Eiffel*). Applying that bar to people is unsafe in a
way that is easy to miss: *Grace Hopper* and *Grace Kelly* share "grace", *Alan
Turing* and *Alan Bennett* share "alan". One shared token is the NORM among human
names, not evidence.

So the rule inverts. **Every** distinctive token of the entity's name must appear
in the candidate's label or aliases — the label has to account for the whole name,
not brush against it. The label may carry MORE tokens than the name, which is what
lets *Grace Hopper* match the full-form label *Grace Brewster Murray Hopper*
without also matching *Grace Kelly*.

## The three gates, in the order they are cheapest to fail

1. **Human.** ``P31`` must include ``Q5``. This alone removes the bulk of real
   confusions: searching "Grace Hopper" returns the computer scientist, a Yale
   residential college, and a transatlantic communications cable. Only one is a
   person. Measured against Wikidata, not inferred from the name.

2. **Name accountability.** The all-tokens rule above.

3. **Uniqueness.** If two or more candidates survive 1 and 2, the name is
   genuinely ambiguous — two humans really are called this — and the node refuses
   rather than picking the higher-ranked one. Search rank is popularity, and
   "the more famous person with your name" is precisely the wrong answer to
   publish on someone's profile.

An explicit ``wikidata:Q…`` external id on the entity SHORT-CIRCUITS all three: a
curator has already stated which item this is, and a stated identity outranks
anything inferred from a string. That is the recommended way to use this node on
names that are common.

"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "HUMAN_QID",
    "REASON_AMBIGUOUS",
    "REASON_NAME_MISMATCH",
    "REASON_NOT_HUMAN",
    "REASON_NO_CANDIDATES",
    "REASON_NO_IMAGE",
    "REASON_NO_QUERY",
    "PersonCandidate",
    "IdentityDecision",
    "candidates_from_search",
    "choose_person",
    "name_accounted_for",
    "wikidata_id_from_external_ids",
]

#: ``instance of`` → ``human``. The only ``P31`` value this node accepts.
HUMAN_QID = "Q5"

#: The Wikidata property carrying an item's representative image.
IMAGE_PROPERTY = "P18"

#: ``instance of``.
INSTANCE_OF_PROPERTY = "P31"

#: Date of birth / death, Library of Congress authority id, US Congress Bioguide id.
BIRTH_PROPERTY = "P569"
DEATH_PROPERTY = "P570"
LCNAF_PROPERTY = "P244"
BIOGUIDE_PROPERTY = "P1157"

REASON_NO_QUERY = "no_query"
REASON_NO_CANDIDATES = "no_candidates"
REASON_NOT_HUMAN = "not_human"
REASON_NAME_MISMATCH = "name_mismatch"
REASON_AMBIGUOUS = "ambiguous"
REASON_NO_IMAGE = "no_image"

#: Name particles and honorifics that carry no identifying force. Excluded from
#: the all-tokens rule so "Ludwig van Beethoven" still matches the label
#: "Ludwig Beethoven", and "Dr Grace Hopper" still matches "Grace Hopper".
#:
#: Deliberately SHORT. Every entry here is a token the rule stops checking, so a
#: long list quietly weakens the gate — which is the opposite of the point. Only
#: particles that genuinely vary between renderings of the same name belong.
_PARTICLES: frozenset[str] = frozenset(
    {
        # Nobiliary and patronymic particles, which editions disagree about.
        "van",
        "von",
        "de",
        "del",
        "della",
        "di",
        "da",
        "dos",
        "das",
        "du",
        "la",
        "le",
        "el",
        "al",
        "bin",
        "ibn",
        "ben",
        "abu",
        "mac",
        "mc",
        "o",
        "ter",
        "ten",
        "af",
        "av",
        "zu",
        "y",
        "i",
        # Honorifics and post-nominals.
        "dr",
        "prof",
        "professor",
        "sir",
        "dame",
        "lord",
        "lady",
        "rev",
        "mr",
        "mrs",
        "ms",
        "miss",
        "mx",
        "jr",
        "sr",
        "phd",
        "md",
        "esq",
        "hon",
        "capt",
        "captain",
        "col",
        "gen",
        "lt",
        "sgt",
        "cmdr",
        "commodore",
        "admiral",
        "rear",
        "vice",
        # Generational suffixes written as numerals-as-words.
        "ii",
        "iii",
        "iv",
    }
)

#: A single letter, with or without a full stop, is an initial: "Grace M. Hopper"
#: must still match the label "Grace Hopper". Initials are dropped rather than
#: required, because whether a rendering includes them is a style choice.
_INITIAL = re.compile(r"^[a-z]$")


#: Letters NFKD cannot help with, because they are not a base letter plus a
#: combining mark — they are distinct letters in their own right. ``unicodedata``
#: leaves them intact, so *Guðmundsdóttir* folds to *gudmundsdottir* only if this
#: map exists.
#:
#: This matters in practice rather than theoretically: a curator typing an
#: Icelandic, Scandinavian, Polish or Turkish name on an ASCII keyboard produces
#: exactly these substitutions, and without the map the name gate reads the result
#: as a different person and refuses. Note ``ß`` is absent — casefold already turns
#: it into ``ss``.
_TRANSLITERATIONS = str.maketrans(
    {
        "ð": "d",
        "Ð": "d",
        "đ": "d",
        "Đ": "d",
        "þ": "th",
        "Þ": "th",
        "ø": "o",
        "Ø": "o",
        "œ": "oe",
        "Œ": "oe",
        "æ": "ae",
        "Æ": "ae",
        "ł": "l",
        "Ł": "l",
        "ı": "i",
        "İ": "i",
        "ħ": "h",
        "Ħ": "h",
        "ŋ": "n",
        "Ŋ": "n",
        "ſ": "s",
        "ĸ": "k",
        "'": "",
        "\u2019": "",  # O'Brien / O’Brien — the apostrophe is not a token
        # Symbols NFKD would otherwise turn into LETTERS: "™" decomposes to "TM", so
        # "Curie™" folded to the single token "curietm" and no longer matched the
        # name "Curie". Found by a test of a trademarked product title. Mapped to a
        # space so the symbol separates words instead of joining them.
        "™": " ",
        "®": " ",
        "©": " ",
        "℠": " ",
        "℗": " ",
    }
)


def _fold(text: str) -> str:
    """Casefold and reduce to ASCII-ish letters so *Björk* and *Bjork* agree.

    Two mechanisms, because one is not enough. NFKD decomposition handles the
    accented letters that ARE a base plus a combining mark (*é* → *e*), and
    ``_TRANSLITERATIONS`` handles the ones that are not (*ð*, *ø*, *ł*). Relying on
    NFKD alone silently fails on Nordic and Polish names — caught by a test, not by
    reasoning, which is why the map is there.

    A Wikidata label and a hand-typed entity name routinely differ only by these
    characters, and refusing on that would be a bug wearing a policy's clothes.
    """
    decomposed = unicodedata.normalize("NFKD", text.translate(_TRANSLITERATIONS))
    folded = "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()
    # Casefold can itself produce characters needing translation (ẞ → ss is handled,
    # but İ → i̇ leaves a combining dot that the filter above already dropped).
    return folded.translate(_TRANSLITERATIONS)


def _tokens(text: str) -> set[str]:
    """Identifying word-tokens of a personal name.

    Particles, honorifics and bare initials are removed — see ``_PARTICLES``.
    Hyphens and apostrophes split, so *Jean-Luc* contributes both parts and
    *O'Brien* contributes "brien" (with "o" dropped as a particle); that is
    deliberately generous on the CANDIDATE side and is safe because the rule
    below requires the name's tokens to be a subset of the label's, never the
    reverse.
    """
    if not text:
        return set()
    raw = re.split(r"[^0-9a-z]+", _fold(text))
    return {
        token for token in raw if token and token not in _PARTICLES and not _INITIAL.match(token)
    }


def name_accounted_for(name: str, *labels: str) -> bool:
    """Whether some label accounts for EVERY identifying token in ``name``.

    This is the person-specific inversion of the location node's rule; the module
    doc explains why. ``labels`` is variadic so a candidate's label and all of its
    aliases can be offered together — matching any ONE of them is enough, because
    an alias is an equally valid rendering of the same person.

    Returns ``False`` when ``name`` has no identifying token at all. That is the
    opposite of the location node's behaviour on the same condition, and the
    difference is intentional: a nameless place can still be pinned by an address,
    but a person with no identifying token gives us nothing to verify a photograph
    against, and "no evidence" must not read as "agreement".
    """
    wanted = _tokens(name)
    if not wanted:
        return False
    return any(wanted <= _tokens(label) for label in labels if label)


def wikidata_id_from_external_ids(external_ids: Any) -> str | None:
    """A stated ``wikidata:Q…`` id from the entity's external ids, if present.

    **Two shapes, because the platform really does use both.** The entity API
    models ``externalIds`` as a ``dict[str, str]`` — ``{"wikidata": "Q11641"}`` —
    and that is what ``GET /entities/{id}`` returns. But ``EntityCreated`` carries
    ``external_ids`` as a LIST of ``"source:value"`` strings, because the graph
    projector and the identity-resolution recall pass consume it that way. A reader
    that handles only one of them silently finds nothing.

    Both were wrong here at first, and the effect was total rather than partial:
    the handler read the snake_case ``external_ids`` key (the API returns camelCase
    ``externalIds``) AND this function accepted only a list. The stated-identity
    path — the documented answer for common names — never ran once. It was found
    by creating an entity against the live API, not by any test, because the tests
    supplied the shape the code expected.

    The VALUE must still look like a Q-id in either shape, so a mis-scoped id
    cannot smuggle in a search term.

    Returns the FIRST stated id. Two different stated Wikidata ids on one entity is
    a data conflict for a curator to settle, and quietly preferring one would hide
    it — but this is not the place to fail a run.
    """
    if isinstance(external_ids, dict):
        for source, value in external_ids.items():
            qid = _as_qid(source, value)
            if qid:
                return qid
        return None
    if isinstance(external_ids, (list, tuple)):
        for raw in external_ids:
            if not isinstance(raw, str) or ":" not in raw:
                continue
            source, _, value = raw.partition(":")
            qid = _as_qid(source, value)
            if qid:
                return qid
    return None


def _as_qid(source: Any, value: Any) -> str | None:
    """``value`` as a Q-id when ``source`` names Wikidata, else ``None``.

    The source spelling is matched loosely (``wikidata``, ``Wikidata``,
    ``wikidata_qid``) because the convention is not enforced anywhere; the VALUE is
    matched strictly.
    """
    if not isinstance(source, str) or not isinstance(value, str):
        return None
    if "wikidata" not in source.strip().casefold():
        return None
    candidate = value.strip().upper()
    return candidate if re.fullmatch(r"Q[1-9][0-9]*", candidate) else None


@dataclass(frozen=True)
class PersonCandidate:
    """One Wikidata item offered as this entity, with what we checked it on."""

    qid: str
    label: str
    description: str = ""
    aliases: tuple[str, ...] = ()
    #: ``P31`` values. Empty when claims were not fetched for this candidate.
    instance_of: tuple[str, ...] = ()
    #: The ``P18`` Commons filename, or ``None``.
    image_filename: str | None = None
    #: Search rank, lowest first. Carried only to report what was rejected.
    rank: int = 0
    #: ``P569`` / ``P570`` as years. The fallback providers use them to refuse a
    #: photograph dated after the subject's death — measured live, NASA's search
    #: for *Sally Ride* returns a 2013 tribute photo of someone else a year after
    #: she died — and to corroborate a match when the years appear in a caption.
    birth_year: int | None = None
    death_year: int | None = None
    #: ``P244`` Library of Congress name-authority id and ``P1157`` US Congress
    #: Bioguide id. Stable authority identifiers, which the report ranks above any
    #: name match: the Congress provider looks a member up BY this id instead of
    #: searching for a name at all.
    lcnaf_id: str | None = None
    bioguide_id: str | None = None

    @property
    def is_human(self) -> bool:
        return HUMAN_QID in self.instance_of

    def as_report(self) -> dict[str, Any]:
        """The shape emitted on the node's output for a refused run."""
        return {
            "qid": self.qid,
            "label": self.label,
            "description": self.description,
            "isHuman": self.is_human,
            "hasImage": self.image_filename is not None,
            "birthYear": self.birth_year,
            "deathYear": self.death_year,
        }


@dataclass(frozen=True)
class IdentityDecision:
    """Whether we know who this is, and if not, what we saw."""

    chosen: PersonCandidate | None = None
    reason: str = ""
    considered: tuple[PersonCandidate, ...] = field(default=())
    #: Set when the identity came from a stated external id rather than a search.
    stated: bool = False

    @property
    def resolved(self) -> bool:
        return self.chosen is not None

    def as_report(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "stated": self.stated,
            "considered": [c.as_report() for c in self.considered],
        }


def candidates_from_search(
    search_hits: Any,
    claims_by_qid: dict[str, dict[str, Any]] | None = None,
) -> list[PersonCandidate]:
    """Build candidates from ``wbsearchentities`` hits plus fetched claims.

    Tolerant of the API's shape by design: a missing ``display.label.value`` or a
    hit that is not a dict is skipped rather than raised on. An upstream schema
    drift should cost us a candidate, not the run.
    """
    claims_by_qid = claims_by_qid or {}
    out: list[PersonCandidate] = []
    if not isinstance(search_hits, (list, tuple)):
        return out
    for rank, hit in enumerate(search_hits):
        if not isinstance(hit, dict):
            continue
        qid = str(hit.get("id") or "").strip().upper()
        if not qid:
            continue
        claims = claims_by_qid.get(qid) or {}
        out.append(
            PersonCandidate(
                qid=qid,
                label=str(hit.get("label") or ""),
                description=str(hit.get("description") or ""),
                aliases=_alias_tuple(hit),
                instance_of=_claim_ids(claims.get(INSTANCE_OF_PROPERTY)),
                image_filename=_first_image(claims.get(IMAGE_PROPERTY)),
                rank=rank,
                birth_year=_first_year(claims.get(BIRTH_PROPERTY)),
                death_year=_first_year(claims.get(DEATH_PROPERTY)),
                lcnaf_id=_first_string(claims.get(LCNAF_PROPERTY)),
                bioguide_id=_first_string(claims.get(BIOGUIDE_PROPERTY)),
            )
        )
    return out


def _best_ranked(claim_list: Any) -> list[dict[str, Any]]:
    """Wikidata's "truthy" statements: preferred rank if any exist, else normal.

    Deprecated statements are never used — they are claims Wikidata's editors have
    marked as wrong. Statement ORDER carries no meaning, and reading the first claim
    was a real defect, measured live: *Frederick Douglass* (Q215562) lists a normal
    ``P569`` of 1817 before the preferred 1818-02-14, so the node believed he was
    born in 1817 — and every National Portrait Gallery record, whose ``Sitter``
    value says 1818, then failed the life-years agreement and was refused. A claim
    with no ``rank`` key (test fixtures, older payloads) counts as normal.
    """
    if not isinstance(claim_list, (list, tuple)):
        return []
    claims = [
        c for c in claim_list if isinstance(c, dict) and c.get("rank", "normal") != "deprecated"
    ]
    preferred = [c for c in claims if c.get("rank") == "preferred"]
    return preferred or claims


def _first_year(claim_list: Any) -> int | None:
    """The year of the best-ranked time-valued claim (``P569``/``P570``).

    Wikidata times look like ``+1906-12-09T00:00:00Z`` — signed, because BCE dates
    exist. Precision below a year (``+1906-00-00``) still carries a valid year, so
    only the year is read. A malformed value yields ``None`` rather than a guess.
    """
    for claim in _best_ranked(claim_list):
        value = _mainsnak_value(claim)
        if not isinstance(value, dict):
            continue
        match = re.match(r"^([+-])(\d{1,6})-", str(value.get("time") or ""))
        if match:
            year = int(match.group(2))
            return -year if match.group(1) == "-" else year
    return None


def _first_string(claim_list: Any) -> str | None:
    """The best-ranked string claim (an external identifier such as ``P1157``)."""
    for claim in _best_ranked(claim_list):
        value = _mainsnak_value(claim)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _alias_tuple(hit: dict[str, Any]) -> tuple[str, ...]:
    """Aliases from a search hit, tolerating both shapes the API returns."""
    found: list[str] = []
    aliases = hit.get("aliases")
    if isinstance(aliases, (list, tuple)):
        found.extend(str(a) for a in aliases if a)
    # ``wbsearchentities`` reports the string it actually matched here, which is
    # often an alias not present in ``aliases``.
    matched = hit.get("match")
    if isinstance(matched, dict) and matched.get("type") == "alias":
        text = matched.get("text")
        if text:
            found.append(str(text))
    return tuple(dict.fromkeys(found))


def _claim_ids(claim_list: Any) -> tuple[str, ...]:
    """The item-ids a claim list points at (e.g. every ``P31`` value).

    Every non-deprecated value, not only the best-ranked: an item that is both a
    human and something else is still a human. A DEPRECATED ``P31 = human`` is an
    editor saying the item is not one, and must not make it a person.
    """
    if not isinstance(claim_list, (list, tuple)):
        return ()
    ids: list[str] = []
    for claim in claim_list:
        if isinstance(claim, dict) and claim.get("rank") == "deprecated":
            continue
        value = _mainsnak_value(claim)
        if isinstance(value, dict) and value.get("id"):
            ids.append(str(value["id"]))
    return tuple(ids)


def _first_image(claim_list: Any) -> str | None:
    """The best-ranked ``P18`` filename.

    Wikidata permits several; a preferred-rank image is the one its editors chose as
    representative, and otherwise the first is used. Choosing among the rest is an
    editorial judgement this node does not make.
    """
    for claim in _best_ranked(claim_list):
        value = _mainsnak_value(claim)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _mainsnak_value(claim: Any) -> Any:
    """``claim.mainsnak.datavalue.value``, or ``None`` at any missing level.

    A snak with no ``datavalue`` is Wikidata's "no value"/"unknown value", which
    is a real state and not an error.
    """
    if not isinstance(claim, dict):
        return None
    snak = claim.get("mainsnak")
    if not isinstance(snak, dict):
        return None
    datavalue = snak.get("datavalue")
    if not isinstance(datavalue, dict):
        return None
    return datavalue.get("value")


def choose_person(
    name: str,
    candidates: list[PersonCandidate],
    *,
    require_name_agreement: bool = True,
) -> IdentityDecision:
    """Pick the one candidate we are willing to treat as this person.

    Gates in cheapest-to-fail order, so the reported reason names the FIRST thing
    that was wrong rather than the last. ``considered`` always carries what was
    looked at, which is what makes a refusal reviewable instead of merely a
    "no".

    Args:
        name: The entity's display name.
        candidates: Search candidates, already carrying their claims.
        require_name_agreement: Turn off only when the entity's name is
            deliberately unlike the person's catalogued name. It removes the
            gate that stops a same-first-name match, so it should be off only
            alongside a stated Wikidata id.
    """
    considered = tuple(candidates)
    if not name.strip():
        return IdentityDecision(reason=REASON_NO_QUERY, considered=considered)
    if not candidates:
        return IdentityDecision(reason=REASON_NO_CANDIDATES, considered=considered)

    humans = [c for c in candidates if c.is_human]
    if not humans:
        return IdentityDecision(reason=REASON_NOT_HUMAN, considered=considered)

    if require_name_agreement:
        agreeing = [c for c in humans if name_accounted_for(name, c.label, *c.aliases)]
    else:
        agreeing = humans
    if not agreeing:
        return IdentityDecision(reason=REASON_NAME_MISMATCH, considered=considered)

    if len(agreeing) > 1:
        # Two real people with this name. Rank is popularity, and publishing the
        # more famous one on the other's profile is the specific mistake that
        # matters most here.
        #
        # NOTE the candidates are NOT filtered to those having an image before this
        # count, and must not be. It is tempting: for *Grace Kelly*, live Wikidata
        # returns four humans of that name but only two with a ``P18``, so filtering
        # first would leave one and "resolve" it. That is precisely the wrong answer.
        # The question is WHICH PERSON this entity is, not which candidate happens to
        # have a photograph — and if the entity means the jazz musician while only
        # the actress has a picture, filtering publishes the actress's face on the
        # musician's profile. A namesake without a portrait is still evidence that
        # the name does not identify one person.
        #
        # So a common name refuses, and that is the intended outcome rather than a
        # gap. The way to portray someone with a common name is to state a
        # ``wikidata:Q…`` external id on the entity, which answers the question
        # instead of guessing at it.
        return IdentityDecision(reason=REASON_AMBIGUOUS, considered=considered)

    chosen = agreeing[0]
    # Having no ``P18`` is NOT an identity failure, and it used to be treated as
    # one here. It is the exact case the fallback providers exist for: a person
    # Wikidata can identify but has no curated portrait for. Deciding "no image"
    # is now the Commons provider's job, so an identified person without a P18
    # still reaches Openverse, the Smithsonian, the Library of Congress and the
    # rest instead of stopping at the first source.
    return IdentityDecision(chosen=chosen, reason="resolved", considered=considered)


def fold_text(text: str) -> str:
    """The folding every identity comparison uses, exposed for the match gates."""
    return _fold(text or "")


def name_sequence(text: str) -> list[str]:
    """Identifying tokens of ``text`` IN ORDER, particles and initials dropped.

    ``_tokens`` answers "which words" and is order-free. The fallback gates also
    need "what comes next to the name" — *Frederick Douglass* **Blvd**, *Grace
    Hopper* **Celebration**, **USS** *Grace Hopper* — which only an ordered list
    can answer.
    """
    if not text:
        return []
    raw = re.split(r"[^0-9a-z]+", _fold(text))
    return [t for t in raw if t and t not in _PARTICLES and not _INITIAL.match(t)]


def name_token_set(text: str) -> set[str]:
    """``_tokens`` under a public name, for callers outside this module."""
    return _tokens(text)
