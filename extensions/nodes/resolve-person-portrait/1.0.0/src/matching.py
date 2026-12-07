"""Deciding whether a FALLBACK search result is actually a picture of the person.

Pure: no network. Every rule is a response to a false positive the live APIs really
returned while this node was being built.

## Why fallbacks need rules that Commons never did

Commons is reached through Wikidata's ``P18``, which is a curated statement: *this
file is a representative image of this item*. A person, not a string match, decided
it. Every other source is reached by **searching a name**, and a name match is a very
different thing. Measured against the live services, searching:

* *Frederick Douglass* on the Library of Congress returns photographs of **2074
  Frederick Douglass Blvd., Harlem** and a quotation poster alongside real portraits;
* *Sally Ride* on NASA returns **"Sally Ride Tribute"** — Chester Boland at a podium,
  photographed in 2013, a year after she died;
* *Marie Curie* on Europeana returns a **rose cultivar**, "Rosa 'Marie Curie ®'", under
  a CC BY-SA licence, and a portrait of her **with her daughters**;
* the same NASA search returns the **STS-7 crew portrait**, in which she is one of five.

Every one of those passes a naive "the name is in the title" test. A licence gate
would pass them too — the rose is properly licensed. So a fallback result must clear
this module before its rights are even considered.

## The gates

Hard refusals, in cheapest-to-fail order:

1. **name in title** — every distinctive word of the person's label (or an alias)
   appears in the result's TITLE. Tags and descriptions do not count: a search engine
   matches a name anywhere, and "mentioned in the description" is how the tribute
   photo matched. Waived only when the provider asserted identity through an
   authority (a Library of Congress subject heading, a Smithsonian *Sitter* role),
   which is stronger evidence than any title.
2. **named after** — the name is immediately followed by a street, building,
   institution, event or product word (*Douglass* **Blvd**, *Hopper* **Celebration**),
   preceded by a vessel prefix (**USS** *Grace Hopper*), or carries a ® / ™.
3. **group** — a group or crew word, a "left to right" caption, or the name joined
   to another capitalised name by *and* / *with* / *&*.
4. **not a portrait** — a statue, a stamp, a grave, a tribute, a wax figure, a
   quotation. Something that depicts the person indirectly, or not at all.
5. **dated outside the life** — before birth, or more than a year after death.

Then one **corroborating attribute** is required — the report's identity gate is
"exact canonical-name match *plus at least one corroborating attribute*":

* an **authority** match asserted by the provider;
* the person's **birth or death year** in the text;
* a **distinctive term** from the person's Wikidata description (*chemist*,
  *astronaut*, *Linux*);
* a **portrait term** in the title or tags.

A name alone is never enough. Those four are also the ranking score, so among
several acceptable results the best-evidenced wins.

## What this cannot do

It reads metadata. It cannot see the picture, so a mis-captioned upload — a photo
of someone else titled with this person's name, with the right tags — still passes.
The report's visual QA step (face count, crop) and its manual review queue are the
defences for that, and neither is built. That is why a run's output always carries
the evidence each result was accepted on.

"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from identity import PersonCandidate, fold_text, name_accounted_for, name_sequence

__all__ = [
    "REASON_AFTER_DEATH",
    "REASON_BEFORE_BIRTH",
    "REASON_GROUP",
    "REASON_NAMED_AFTER",
    "REASON_NAME_NOT_IN_TITLE",
    "REASON_NOT_A_PORTRAIT",
    "REASON_UNCORROBORATED",
    "CandidateText",
    "MatchDecision",
    "Subject",
    "evaluate_match",
    "year_from_text",
]

REASON_NAME_NOT_IN_TITLE = "name_not_in_title"
REASON_NAMED_AFTER = "named_after"
REASON_GROUP = "group_image"
REASON_NOT_A_PORTRAIT = "not_a_portrait"
REASON_BEFORE_BIRTH = "before_birth"
REASON_AFTER_DEATH = "after_death"
REASON_UNCORROBORATED = "uncorroborated"

#: A word directly after the name that makes it the name OF something else. Every
#: entry is a category observed or directly implied by live results: streets and
#: buildings (LOC's Harlem photos), institutions and events ("Grace Hopper College",
#: "Grace Hopper Celebration" — both real Wikidata items for the same search),
#: vessels and cables ("Grace Hopper" is also a transatlantic cable), plants.
_NAMED_AFTER_NEXT: frozenset[str] = frozenset(
    {
        # streets and places
        "street",
        "st",
        "avenue",
        "ave",
        "boulevard",
        "blvd",
        "road",
        "rd",
        "drive",
        "lane",
        "way",
        "place",
        "square",
        "plaza",
        "park",
        "bridge",
        "highway",
        "hwy",
        "parkway",
        "pkwy",
        "tunnel",
        "station",
        "airport",
        "terminal",
        "crater",
        "mountain",
        "lake",
        "island",
        "county",
        "city",
        "town",
        "village",
        # buildings and institutions
        "building",
        "bldg",
        "hall",
        "house",
        "home",
        "center",
        "centre",
        "tower",
        "college",
        "school",
        "high",
        "elementary",
        "university",
        "institute",
        "academy",
        "library",
        "museum",
        "gallery",
        "foundation",
        "fund",
        "society",
        "association",
        "club",
        "hospital",
        "clinic",
        "theatre",
        "theater",
        "stadium",
        "arena",
        "hotel",
        "restaurant",
        "company",
        "corporation",
        "corp",
        "inc",
        "ltd",
        "llc",
        "lab",
        "laboratory",
        "observatory",
        "campus",
        # honours, events and programmes named after people
        "award",
        "awards",
        "prize",
        "medal",
        "fellowship",
        "fellow",
        "fellows",
        "scholarship",
        "scholars",
        "lecture",
        "lectures",
        "chair",
        "professorship",
        "celebration",
        "conference",
        "symposium",
        "summit",
        "festival",
        "day",
        "week",
        "month",
        "program",
        "programme",
        "project",
        "initiative",
        "series",
        "memorial",
        "monument",
        "statue",
        "exhibit",
        "exhibition",
        "tribute",
        # objects that carry names
        "cable",
        "ship",
        "class",
        "rose",
        "cultivar",
        "variety",
        "asteroid",
        "cup",
        "trophy",
        "band",
        "album",
        "song",
        "film",
        "movie",
        "documentary",
        "book",
        "novel",
        "biography",
        "play",
        "musical",
        "opera",
        "doll",
        "figure",
        # rooms and grounds — "Linus Torvalds Auditorium, University of Helsinki" is a
        # real Openverse result for his name, and was only refused by luck before
        # this line existed.
        "auditorium",
        "room",
        "wing",
        "pavilion",
        "chapel",
        "garden",
        "gardens",
        "grove",
        "fountain",
        "courtyard",
        "quad",
        "residence",
        "dormitory",
    }
)

#: A word directly before the name that makes it a vessel's or thing's name.
_NAMED_AFTER_PREV: frozenset[str] = frozenset(
    {
        "uss",
        "hms",
        "hmas",
        "hmcs",
        "usns",
        "uscgc",
        "rv",
        "ss",
        "ms",
        "mv",
        "rms",
        "cable",
        "rosa",
        "fort",
        "camp",
        "mount",
        "mt",
        "lake",
        "cape",
        "saint",
    }
)

#: A title or tag carrying one of these depicts more than one person.
_GROUP_WORDS: frozenset[str] = frozenset(
    {
        "crew",
        "crews",
        "team",
        "teams",
        "group",
        "groups",
        "staff",
        "members",
        "delegation",
        "delegates",
        "committee",
        "cabinet",
        "panel",
        "panelists",
        "family",
        "families",
        "daughters",
        "sons",
        "children",
        "siblings",
        "parents",
        "couple",
        "wedding",
        "friends",
        "colleagues",
        "classmates",
        "students",
        "graduates",
        "guests",
        "attendees",
        "audience",
        "crowd",
        "officers",
        "soldiers",
        "troops",
        "workers",
        "participants",
        "winners",
        "finalists",
        "astronauts",
        "candidates",
        "nominees",
        "leaders",
        "founders",
        "dignitaries",
    }
)

#: Caption conventions that name several people in reading order.
_GROUP_PHRASES = re.compile(
    r"\bleft\s+to\s+right\b|\bl\s*-\s*r\b|\bl\s+to\s+r\b|\bfrom\s+left\b|"
    r"\(\s*(?:left|right|center|centre|far\s+left|far\s+right)\s*\)|"
    r"\bat\s+(?:left|right)\b|\bseated\s*:|\bstanding\s*:|\bfront\s+row\b|\bback\s+row\b",
    re.IGNORECASE,
)

#: Things that depict the person indirectly, or are about them without showing them.
_NOT_A_PORTRAIT_WORDS: frozenset[str] = frozenset(
    {
        "statue",
        "statues",
        "sculpture",
        "sculptures",
        "monument",
        "memorial",
        "grave",
        "gravestone",
        "headstone",
        "tomb",
        "cemetery",
        "burial",
        "funeral",
        "plaque",
        "mural",
        "graffiti",
        "stamp",
        "stamps",
        "postage",
        "postcard",
        "coin",
        "coins",
        "banknote",
        "tribute",
        "quotation",
        "quotations",
        "quote",
        "quotes",
        "signature",
        "autograph",
        "letter",
        "letters",
        "manuscript",
        "handwriting",
        "birthplace",
        "residence",
        "homes",
        "haunts",
        "obituary",
        "wax",
        "waxwork",
        "tussauds",
        "lookalike",
        "impersonator",
        "cosplay",
        "costume",
        "halloween",
        "caricature",
        "cartoon",
        "puppet",
        "figurine",
        "exhibit",
        "exhibition",
        "display",
        "diorama",
        "replica",
        "reenactor",
        "reenactment",
        "actor",
        "actress",
        "portrayed",
        "portraying",
        "bust",
        "busts",
        "medal",
        # "Linux's father, Linus Torvalds painted portrait DSC_0002" — a live Openverse
        # result in a series of photographs of a painted mural, this one with only
        # machine-generated tags. "Painted" in a title means the picture is paint.
        "painted",
        "sketchnotes",
        # The same categories in the languages Europeana's providers actually catalogue
        # in. The English list alone let a live result through for *Fridtjof Nansen*:
        # "Frimärke … Frimärke från Ryssland, 1961. Motiv av …: Norrpolarfartyget …
        # Fridtjof Nansen" — a 1961 Soviet postage stamp, accepted on the life years in
        # its caption. Folded forms (fold_text strips diacritics: "ä" → "a", "æ" → "ae").
        # Stamps.
        "frimarke",
        "frimarket",
        "frimarken",
        "frimerke",
        "frimerket",
        "frimaerke",
        "briefmarke",
        "briefmarken",
        "postzegel",
        "francobollo",
        "francobolli",
        "znaczek",
        "timbre",
        # Busts, statues, sculptures, monuments.
        "byst",
        "bysten",
        "buste",
        "busto",
        "popiersie",
        "staty",
        "statyn",
        "statua",
        "estatua",
        "standbeeld",
        "denkmal",
        "monumento",
        "pomnik",
        "skulptur",
        "scultura",
        "escultura",
        # Graves.
        "grav",
        "graven",
        "gravsten",
        "grabmal",
        "grabstein",
        "tombe",
        "tomba",
        "tumba",
        # Coins, medals, postcards, plaques.
        "mynt",
        "munze",
        "moneta",
        "moneda",
        "medalj",
        "medalje",
        "medaille",
        "medaglia",
        "medalla",
        "vykort",
        "postkort",
        "postkarte",
        "cartolina",
        "plakett",
        "gedenktafel",
        # Caricatures.
        "karikatyr",
        "karikatur",
        "caricatura",
    }
)

#: Words that mark a portrait of one person. Title OR tags, because NASA files its
#: portraits under the keyword ``PORTRAIT`` rather than in the title.
_PORTRAIT_WORDS: frozenset[str] = frozenset(
    {
        "portrait",
        "portraits",
        "headshot",
        "headshots",
        "photograph",
        "photo",
        "sitter",
        "likeness",
        "carte",
        "cabinet",
        "daguerreotype",
        "ambrotype",
        "tintype",
        "bildnis",
        "portret",
        "retrato",
        "ritratto",
        "portrat",
    }
)

#: Phrases that also mark a portrait but are not single words.
_PORTRAIT_PHRASES = re.compile(
    r"head[\s-]+and[\s-]+shoulders|half[\s-]+length|three[\s-]+quarter[\s-]+length|"
    r"official\s+(?:photo|portrait|photograph)|carte[\s-]+de[\s-]+visite",
    re.IGNORECASE,
)

#: Wikidata description words too generic to corroborate anything. Nationalities
#: are here because "American" in a caption says nothing about WHICH American.
_WEAK_DESCRIPTION_TERMS: frozenset[str] = frozenset(
    {
        "about",
        "after",
        "also",
        "among",
        "being",
        "born",
        "known",
        "other",
        "their",
        "there",
        "where",
        "which",
        "while",
        "whose",
        "united",
        "states",
        "kingdom",
        "american",
        "british",
        "english",
        "french",
        "german",
        "italian",
        "spanish",
        "polish",
        "canadian",
        "australian",
        "russian",
        "chinese",
        "japanese",
        "indian",
        "irish",
        "scottish",
        "welsh",
        "dutch",
        "swedish",
        "finnish",
        "norwegian",
        "danish",
        "mexican",
        "brazilian",
        "african",
        "european",
        "asian",
        "austrian",
        "swiss",
        "belgian",
        "greek",
        "turkish",
        "korean",
        "israeli",
        "person",
        "people",
        "woman",
        "former",
        "first",
        "early",
        "later",
        "century",
        "politician",
        "writer",
    }
)

_YEAR = re.compile(r"(?<!\d)(1[0-9]{3}|20[0-9]{2})(?!\d)")


def year_from_text(value: Any) -> int | None:
    """The first plausible 4-digit year in a date field (``'1868-01'``, ``'[1884]'``).

    Providers report dates as free text in every shape imaginable; this reads the
    first year and nothing else, because the gates below only need a year.
    """
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        for item in value:
            year = year_from_text(item)
            if year is not None:
                return year
        return None
    if isinstance(value, dict):
        for key in ("displayDate", "begin", "value", "content"):
            if key in value:
                year = year_from_text(value[key])
                if year is not None:
                    return year
        return None
    match = _YEAR.search(str(value))
    return int(match.group(1)) if match else None


@dataclass(frozen=True)
class Subject:
    """The person a fallback provider searches for — always a resolved Wikidata human.

    Fallbacks never run on an unresolved name. A text search for a name Wikidata
    could not pin to one human is the riskiest query there is, and the report's
    implementation order starts with QID resolution for exactly that reason.
    """

    qid: str
    label: str
    aliases: tuple[str, ...] = ()
    description: str = ""
    birth_year: int | None = None
    death_year: int | None = None
    lcnaf_id: str | None = None
    bioguide_id: str | None = None

    @classmethod
    def from_candidate(cls, candidate: PersonCandidate) -> Subject:
        return cls(
            qid=candidate.qid,
            label=candidate.label,
            aliases=candidate.aliases,
            description=candidate.description,
            birth_year=candidate.birth_year,
            death_year=candidate.death_year,
            lcnaf_id=candidate.lcnaf_id,
            bioguide_id=candidate.bioguide_id,
        )

    @property
    def names(self) -> tuple[str, ...]:
        """The label and every alias, deduplicated, label first."""
        return tuple(dict.fromkeys(n for n in (self.label, *self.aliases) if n and n.strip()))

    @property
    def subject_id(self) -> str:
        return f"wikidata:{self.qid}"

    @property
    def search_name(self) -> str:
        """What to search a provider for: the canonical label, never the entity's name.

        A stated Wikidata id is allowed to disagree with the entity's own name — that
        is the point of stating one — so the entity name may be anything, and must
        never become a search term.
        """
        return self.label or (self.aliases[0] if self.aliases else "")

    def description_terms(self) -> set[str]:
        """Distinctive words of the Wikidata description, for corroboration."""
        words = re.split(r"[^0-9a-z]+", fold_text(self.description))
        return {
            w for w in words if len(w) >= 5 and not w.isdigit() and w not in _WEAK_DESCRIPTION_TERMS
        } - set().union(*(set(name_sequence(n)) for n in self.names or ("",)))


@dataclass(frozen=True)
class CandidateText:
    """The text a provider has about one result, split by how much it is trusted."""

    title: str
    description: str = ""
    tags: tuple[str, ...] = ()
    date_year: int | None = None
    #: Set by the PROVIDER when it has matched the person through an authority
    #: rather than a name: an LOC subject heading with the right life years, a
    #: Smithsonian record naming them in the Sitter role, a Congress Bioguide id.
    authority_match: bool = False
    authority_evidence: str = ""


@dataclass(frozen=True)
class MatchDecision:
    """Whether a result is taken to depict the subject, and on what evidence."""

    accepted: bool
    reason: str
    corroboration: tuple[str, ...] = field(default=())
    score: int = 0

    def as_report(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "reason": self.reason,
            "corroboration": list(self.corroboration),
            "score": self.score,
        }


def _refuse(reason: str) -> MatchDecision:
    return MatchDecision(False, reason)


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^0-9a-z]+", fold_text(text)) if w}


def _occurrences(tokens: list[str], name: list[str]) -> list[int]:
    """Start indices where ``name`` occurs as a contiguous run of ``tokens``."""
    n = len(name)
    if not n:
        return []
    return [i for i in range(len(tokens) - n + 1) if tokens[i : i + n] == name]


def _adjacent_words(text: str, subject: Subject) -> tuple[set[str], set[str]]:
    """Words directly after and directly before any occurrence of the name.

    "Directly" means separated only by whitespace. A comma breaks adjacency, so
    "Portrait of Ada Lovelace, day dress" does not read as "Ada Lovelace Day". The
    surname-first form (*Ride, Sally*) is matched too, since catalogues use it.
    """
    folded = fold_text(text)
    # Tokens with the separator that FOLLOWS each, so adjacency can be judged.
    parts = re.findall(r"[0-9a-z]+|[^0-9a-z]+", folded)
    tokens: list[str] = []
    gaps_after: list[str] = []
    for part in parts:
        if re.fullmatch(r"[0-9a-z]+", part):
            tokens.append(part)
            gaps_after.append("")
        elif gaps_after:
            gaps_after[-1] += part
    after: set[str] = set()
    before: set[str] = set()
    for name in subject.names:
        seq = name_sequence(name)
        forms = [seq] + ([list(reversed(seq))] if len(seq) == 2 else [])
        for form in forms:
            # Match on the raw token list so a dropped initial between name and next
            # word cannot fake adjacency; fall back to nothing when not contiguous.
            for start in _occurrences(tokens, form):
                end = start + len(form) - 1
                if end + 1 < len(tokens) and gaps_after[end].strip() == "":
                    after.add(tokens[end + 1])
                if start > 0 and gaps_after[start - 1].strip() == "":
                    before.add(tokens[start - 1])
    return after, before


def _named_after(title: str, subject: Subject) -> bool:
    if "®" in title or "™" in title:
        return True
    after, before = _adjacent_words(title, subject)
    return bool(after & _NAMED_AFTER_NEXT or before & _NAMED_AFTER_PREV)


def _is_group(title: str, description: str, subject: Subject) -> bool:
    # Tags are deliberately NOT consulted. They are CATEGORIES, not captions: NASA
    # files every astronaut's solo portrait under the keyword ``ASTRONAUTS``, and
    # reading that as "several astronauts" refused Sally Ride's own portrait on the
    # first run against live data.
    if _GROUP_PHRASES.search(title) or _GROUP_PHRASES.search(description):
        return True
    if _words(title) & _GROUP_WORDS:
        return True
    # "<name> and <Capitalised Name>" — another person joined to this one. Judged on
    # the ORIGINAL title, because capitalisation is the only signal that the joined
    # words are a name ("orator and statesman" is not; "and Joe Engle" is).
    own = set().union(*(set(name_sequence(n)) for n in subject.names or ("",)))
    own_names = {tuple(name_sequence(n)) for n in subject.names or ()}
    for match in re.finditer(r"(?:\band\b|&|\bwith\b)\s+(.{0,60})", title):
        joined = match.group(1)
        for word in re.findall(r"\b[A-Z][a-z]{2,}\b", joined):
            if fold_text(word) not in own:
                return True
        # Every joined word being one of the subject's own name words is not enough:
        # "Portraits of Marie Curie and Pierre Curie" joins a DIFFERENT full name made
        # of her own words, because one of her aliases is "Madame Pierre Curie". Found
        # live on Europeana once the subject carried Wikidata's full alias list. The
        # joined name is the subject only if it IS one of her names, whole.
        run = re.match(r"((?:[A-Z][^\s,;:()\[\]]+\s*){1,4})", joined)
        if run:
            sequence = tuple(name_sequence(run.group(1)))
            if len(sequence) >= 2 and sequence not in own_names:
                return True
    return _names_another_person(title, own)


#: Capitalised words that are routinely in a caption without being a person's name.
#: They BREAK a run of capitalised words, so "Grace Hopper, United States Navy" is
#: not read as naming a second person. Deliberately institutional and geographic:
#: a given name or surname must never be on this list.
_NOT_NAME_WORDS: frozenset[str] = frozenset(
    {
        "portrait",
        "photograph",
        "photo",
        "official",
        "head",
        "shoulders",
        "profile",
        "united",
        "states",
        "kingdom",
        "navy",
        "army",
        "air",
        "force",
        "marine",
        "marines",
        "corps",
        "coast",
        "guard",
        "royal",
        "national",
        "federal",
        "state",
        "library",
        "congress",
        "collection",
        "museum",
        "gallery",
        "university",
        "college",
        "institute",
        "society",
        "department",
        "office",
        "house",
        "senate",
        "white",
        "new",
        "york",
        "washington",
        "london",
        "paris",
        "berlin",
        "europe",
        "america",
        "american",
        "british",
        "french",
        "german",
        "north",
        "south",
        "east",
        "west",
        "saint",
        "street",
        "city",
        "county",
        "hall",
        "center",
        "centre",
        "conference",
        "summit",
        "keynote",
        "annual",
        "international",
        "world",
        "day",
        "the",
        "of",
        "at",
        "in",
        "on",
        "for",
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
        "commons",
        "wikimedia",
        "flickr",
        "cropped",
    }
)


def _names_another_person(title: str, own: set[str]) -> bool:
    """Whether the title names a person OTHER than the subject.

    A run of two or more Titlecase words that are neither the subject's name nor
    common caption vocabulary is read as another person's name. Added after a live
    Openverse result for *Linus Torvalds* — "Linus Torvalds Shaves Bdale Garbee's
    beard for charity" — cleared every other gate: a photograph of two people, with
    no "and" or "with" to catch.

    Tuned to refuse too much rather than too little. It will refuse some genuine
    solo portraits whose captions mention someone else; the opposite error publishes
    the wrong face. CamelCase ("LinuxCon") and ALL-CAPS words are not name-shaped
    and break a run, which is what keeps event captions and NASA's upper-case titles
    from tripping it.
    """
    run = 0
    for raw in re.split(r"\s+", title):
        word = raw.strip('[](){}.,;:!?"“”')
        bare = re.sub(r"['’]s$", "", word)
        name_shaped = bool(re.fullmatch(r"[A-Z][a-z]+", bare)) and len(bare) >= 2
        folded = fold_text(bare)
        if name_shaped and folded not in own and folded not in _NOT_NAME_WORDS:
            run += 1
            if run >= 2:
                return True
        else:
            run = 0
    return False


#: Phrases where a "bust" word describes how a PHOTOGRAPH is framed rather than a
#: sculpture: LOC's "bust portrait", NPG's "bust-length", French "portrait en buste",
#: Spanish "retrato de busto". Removed before the not-a-portrait words are checked,
#: so "Bust of Nansen" is refused and "Frederick Douglass, bust portrait" is not.
#: ("Portrait bust", with the words the other way round, IS a sculpture and is not
#: exempted.)
_BUST_FRAMING = re.compile(
    r"\bbust[\s-]*(?:length|portraits?)\b|\bhalf[\s-]+bust\b|\ben\s+buste\b|"
    r"\b(?:de|en|a)\s+busto\b",
    re.IGNORECASE,
)


#: The subset of the not-a-portrait vocabulary that is trusted in TAGS as well as the
#: title. Tags are noisy — NASA files solo portraits under ``ASTRONAUTS``, which is
#: why group detection ignores them — so only words that say the OBJECT is an artwork
#: or effigy, never who else is in frame, are read there. Added after a live
#: Openverse result for *Linus Torvalds*: "Linux's father, Linus Torvalds painted
#: portrait" is a graffiti mural on a stone wall, photographed; nothing in the title
#: said so, and its tags say ``graffiti``, ``streetart``, ``sculpture``. Compared with
#: spaces removed, so "street art" and "streetart" are one tag.
_ARTWORK_TAGS: frozenset[str] = frozenset(
    {
        "graffiti",
        "mural",
        "murals",
        "streetart",
        "statue",
        "statues",
        "sculpture",
        "sculptures",
        "bust",
        # Drawn and painted likenesses. A live Openverse result for *Terence Aldridge-Lowe*,
        # "Terence Aldridge-Lowe: This is for everyone.", is a watercolour sheet of five
        # sketched faces, none of them his; its tags are the only honest description
        # (``drawing``, ``dibujo``, ``watercolor``, ``acuarela``). Checked in TAGS only
        # — a museum's own record of a drawn portrait is catalogued by title, not tag.
        "drawing",
        "drawings",
        "dibujo",
        "sketch",
        "sketches",
        "sketchnotes",
        "illustration",
        "watercolor",
        "watercolour",
        "acuarela",
        "aquarelle",
        "painting",
        "paintings",
        "peinture",
        "pintura",
        "paintedportrait",
        "artwork",
        "fanart",
        "waxwork",
        "waxworks",
        "waxfigure",
        "waxmuseum",
        "tussauds",
        "madametussauds",
        "figurine",
        "puppet",
        "stamp",
        "postagestamp",
        "coin",
        "banknote",
        "caricature",
        "cartoon",
        "cosplay",
        "lookalike",
        "impersonator",
    }
)


def _not_a_portrait(title: str, subject: Subject, tags: tuple[str, ...] = ()) -> bool:
    if _words(_BUST_FRAMING.sub(" ", title)) & _NOT_A_PORTRAIT_WORDS:
        return True
    if any(re.sub(r"[^0-9a-z]+", "", fold_text(t)) in _ARTWORK_TAGS for t in tags):
        return True
    # "X as Frederick Douglass" — somebody PLAYING them.
    for name in subject.names:
        if re.search(
            r"\bas\s+" + r"\W+".join(map(re.escape, name_sequence(name))) + r"\b", fold_text(title)
        ):
            return True
    return False


def evaluate_match(subject: Subject, text: CandidateText) -> MatchDecision:
    """Decide whether one fallback result depicts ``subject``. See the module doc."""
    title = text.title or ""
    description = text.description or ""

    # 1. name in title (waived only for an authority match)
    title_names_them = any(name_accounted_for(n, title) for n in subject.names)
    if not title_names_them and not text.authority_match:
        return _refuse(REASON_NAME_NOT_IN_TITLE)

    # 2-4. things that are not a single portrait of this person. Not-a-portrait is
    # judged BEFORE group so a wax figure is reported as a wax figure, not as two
    # people ("Madame Tussauds" reads as a second name).
    if _named_after(title, subject):
        return _refuse(REASON_NAMED_AFTER)
    if _not_a_portrait(title, subject, tuple(text.tags or ())):
        return _refuse(REASON_NOT_A_PORTRAIT)
    if _is_group(title, description, subject):
        return _refuse(REASON_GROUP)

    # 5. dated outside the life
    year = text.date_year
    if year is not None:
        if subject.birth_year is not None and year < subject.birth_year:
            return _refuse(REASON_BEFORE_BIRTH)
        # One year of grace: a portrait published the year after a death is common.
        if subject.death_year is not None and year > subject.death_year + 1:
            return _refuse(REASON_AFTER_DEATH)

    # 6. corroboration — at least one attribute beyond the name
    corroboration: list[str] = []
    score = 0
    if text.authority_match:
        corroboration.append("authority")
        score += 4
    body = f"{title} {description}"
    life_years = {y for y in (subject.birth_year, subject.death_year) if y is not None}
    if any(re.search(rf"(?<!\d){y}(?!\d)", body) for y in life_years):
        corroboration.append("life_years")
        score += 2
    tag_words = set().union(*(_words(t) for t in text.tags)) if text.tags else set()
    if (_words(title) | tag_words) & _PORTRAIT_WORDS or _PORTRAIT_PHRASES.search(title):
        corroboration.append("portrait_term")
        score += 2
    shared_terms = subject.description_terms() & (_words(body) | tag_words)
    if shared_terms:
        corroboration.append("description_terms")
        score += min(len(shared_terms), 2)

    if not corroboration:
        return _refuse(REASON_UNCORROBORATED)

    # Ranking-only signals, never sufficient on their own.
    if any(fold_text(title).strip(" []().") == fold_text(n) for n in subject.names):
        score += 1
    if year is not None and (subject.birth_year is None or year >= subject.birth_year):
        score += 1
    return MatchDecision(True, "accepted", tuple(corroboration), score)
