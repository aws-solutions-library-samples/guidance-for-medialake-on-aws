"""Person resolution — the pure decision rules.

The Entity Service decides who an observation of a person is. This module holds the rules
as pure functions over plain dicts, so the decision table is testable without a table,
and the repository only supplies candidates and writes the outcome.

``normalise_name``, ``comparable`` and ``name_similarity`` are copies of the node layer's
``medialake_node_core.entity_identity`` (the service cannot import a node layer: different
Lambda bundles). ``test_person_resolution_matches_the_node_layer`` pins the two together,
because a name normalised differently on the two sides is a different name block.

"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Final
from urllib.parse import unquote

__all__ = [
    "AFFILIATION_THRESHOLD",
    "Candidate",
    "Decision",
    "Observation",
    "comparable",
    "decide",
    "encyclopedia_keys",
    "knowledge_base_pointer",
    "name_forms",
    "name_similarity",
    "normalise_name",
]

#: Similarity at or above which two affiliations are the same organisation. The node
#: layer's link threshold, so "Northwind News" and "Northwind" stay two.
AFFILIATION_THRESHOLD: Final[float] = 0.92

_TITLES = frozenset(
    [
        "mr",
        "mrs",
        "ms",
        "miss",
        "mx",
        "dr",
        "prof",
        "professor",
        "sir",
        "dame",
        "lord",
        "lady",
        "rev",
        "reverend",
        "fr",
        "father",
        "sen",
        "senator",
        "rep",
        "representative",
        "congressman",
        "congresswoman",
        "gov",
        "governor",
        "mayor",
        "president",
        "vice",
        "pres",
        "pm",
        "minister",
        "secretary",
        "chancellor",
        "judge",
        "justice",
        "gen",
        "general",
        "col",
        "colonel",
        "capt",
        "captain",
        "lt",
        "sgt",
        "adm",
        "admiral",
        "hon",
        "honourable",
        "honorable",
    ]
)
_LEGAL_SUFFIXES = frozenset(
    [
        "inc",
        "incorporated",
        "ltd",
        "limited",
        "llc",
        "llp",
        "plc",
        "corp",
        "corporation",
        "co",
        "company",
        "gmbh",
        "ag",
        "sa",
        "nv",
        "bv",
        "spa",
        "srl",
        "oy",
        "ab",
        "as",
        "pty",
        "pte",
        "kk",
    ]
)
_SPACE = re.compile(r"\s+")
_EDGE_PUNCT = re.compile(r"^[\W_]+|[\W_]+$")
_TOKEN = re.compile(r"[^\W_]+")


def normalise_name(
    value: Any, *, strip_titles: bool = False, strip_legal_suffixes: bool = False
) -> str:
    """The key form of a name: NFKC, case-folded, whitespace collapsed, edges trimmed.

    Conservative on purpose, because it decides identity: accents and inner
    punctuation are kept ("Müller" and "Muller" are two keys; the fuzzy score treats
    them as close). Titles and legal suffixes are removed only when asked.
    """
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).casefold()
    text = _SPACE.sub(" ", text).strip()
    text = _EDGE_PUNCT.sub("", text)
    if strip_titles or strip_legal_suffixes:
        words = text.split(" ")
        if strip_titles:
            while len(words) > 1 and words[0].rstrip(".") in _TITLES:
                words.pop(0)
        if strip_legal_suffixes:
            while len(words) > 1 and words[-1].rstrip(".,") in _LEGAL_SUFFIXES:
                words.pop()
        text = _EDGE_PUNCT.sub("", " ".join(words).rstrip(","))
    return text


def comparable(value: Any) -> str:
    """The comparison form: :func:`normalise_name` with titles, legal suffixes,
    accents and inner punctuation removed. Used for scoring, never for keys."""
    text = normalise_name(value, strip_titles=True, strip_legal_suffixes=True)
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return " ".join(_TOKEN.findall(text))


def _jaccard(a: list[str], b: list[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _person_rule(a: list[str], b: list[str]) -> float:
    """A person-name score from surname and given-name compatibility.

    Same surname, and every given name on the shorter side matches a given name on
    the longer side (an initial matches any name with that first letter). Scores
    0.9 when the given names match in full, 0.85 when an initial carried the match,
    0 when the surnames differ or a given name conflicts. A bare surname scores 0:
    "Powers" alone is never evidence of which Powers.
    """
    if len(a) < 2 or len(b) < 2 or a[-1] != b[-1]:
        return 0.0
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    pool = list(long_[:-1])
    used_initial = False
    for given in short[:-1]:
        hit = next((p for p in pool if p == given), None)
        if hit is None and len(given) == 1:
            hit = next((p for p in pool if p[0] == given), None)
            used_initial = used_initial or hit is not None
        elif hit is None:
            hit = next((p for p in pool if len(p) == 1 and given[0] == p), None)
            used_initial = used_initial or hit is not None
        if hit is None:
            return 0.0
        pool.remove(hit)
    return 0.85 if used_initial else 0.9


def name_similarity(a: Any, b: Any, *, person: bool = False) -> tuple[float, str]:
    """``(score, method)`` for two names, on their :func:`comparable` forms.

    1.0 ``name_exact`` when equal; otherwise the best of token Jaccard
    (``fuzzy_tokens``), character similarity (``fuzzy_chars``) and, for people, the
    initial/surname rule (``person_name``). Jaccard, not subset overlap, so
    "Northwind" vs "Northwind Economics" stays low.
    """
    ca, cb = comparable(a), comparable(b)
    if not ca or not cb:
        return 0.0, "none"
    if ca == cb:
        return 1.0, "name_exact"
    ta, tb = ca.split(" "), cb.split(" ")
    scores = [
        (_jaccard(ta, tb), "fuzzy_tokens"),
        (SequenceMatcher(None, ca, cb).ratio(), "fuzzy_chars"),
    ]
    if person:
        scores.append((_person_rule(ta, tb), "person_name"))
    score, method = max(scores, key=lambda s: s[0])
    return round(score, 4), method


# ---------------------------------------------------------------------------
# Encyclopedia identity
# ---------------------------------------------------------------------------

_WIKIPEDIA = re.compile(r"^https?://([a-z-]+)\.(?:m\.)?wikipedia\.org/wiki/([^?#]+)", re.I)
_WIKIDATA = re.compile(r"^https?://(?:www\.)?wikidata\.org/wiki/(Q\d+)", re.I)
_QUALIFIER = re.compile(r"\s*\([^)]*\)\s*$")
_DISAMBIGUATION = re.compile(r"disambiguation|may refer to|homonymie|begriffskl", re.I)


def encyclopedia_keys(sources: Any, names: Iterable[str]) -> set[str]:
    """Identity keys of the encyclopedia pages in *sources* that are about one of *names*.

    A Wikipedia article counts when its title, with a trailing qualifier such as
    "(economist)" removed, is one of the names; the key keeps the qualifier, so
    "John Smith (economist)" and "John Smith (footballer)" never meet. A Wikidata item
    counts as it is: its id is the person. Disambiguation pages never count.
    """
    names = [n for n in names if n]
    keys: set[str] = set()
    if not isinstance(sources, list):
        return keys
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        url = str(source.get("url") or "")
        if _DISAMBIGUATION.search(str(source.get("title") or "")):
            continue
        wd = _WIKIDATA.match(url)
        if wd:
            keys.add(f"wikidata:{wd.group(1).upper()}")
            continue
        wp = _WIKIPEDIA.match(url)
        if not wp:
            continue
        language = wp.group(1).casefold()
        title = unquote(wp.group(2)).replace("_", " ").strip()
        if _DISAMBIGUATION.search(title):
            continue
        base = _QUALIFIER.sub("", title)
        if any(name_similarity(base, n)[0] >= AFFILIATION_THRESHOLD for n in names):
            # The title's own case-folded form, not ``normalise_name``: that strips edge
            # punctuation, and the closing parenthesis of the qualifier is the identity.
            folded = _SPACE.sub(" ", unicodedata.normalize("NFKC", title)).casefold()
            keys.add(f"wikipedia:{language}:{folded}")
    return keys


def knowledge_base_pointer(key: str) -> dict[str, str] | None:
    """The ``knowledge_base`` evidence pointer of an encyclopedia key, or ``None``.

    ``wikidata:Q42`` -> ``{wikidata, Q42}``; ``wikipedia:en:jane doe`` -> ``{wikipedia,
    en:jane doe}``. A key carrying ``#`` cannot be a pointer (key injection) and is skipped.
    """
    provider, _, item = key.partition(":")
    if provider not in ("wikidata", "wikipedia") or not item or "#" in item:
        return None
    return {"provider": provider, "item_id": item}


def name_forms(name: str, aliases: Iterable[str] = ()) -> list[str]:
    """The normalised name blocks an observation belongs to, sorted, without repeats."""
    return sorted({f for f in (normalise_name(n) for n in [name, *aliases]) if f})


# ---------------------------------------------------------------------------
# The decision table
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Observation:
    """One sighting of a person in one asset, as the caller reported it."""

    asset_id: str
    handle: str
    name: str
    aliases: tuple[str, ...] = ()
    affiliation: str = ""
    identity_keys: frozenset[str] = frozenset()
    #: ``(key, value)`` pairs the caller sent, e.g. the voice handle.
    external_ids: frozenset[tuple[str, str]] = frozenset()

    @property
    def observation_id(self) -> str:
        return f"{self.asset_id}:{self.handle}"


@dataclass(frozen=True)
class Candidate:
    """A live person under one of the observation's name forms, with its profile."""

    entity_id: str
    affiliations: tuple[str, ...] = ()
    identity_keys: frozenset[str] = frozenset()
    asset_ids: frozenset[str] = frozenset()
    observation_count: int = 0
    created_at: str = ""
    external_ids: frozenset[tuple[str, str]] = frozenset()


@dataclass(frozen=True)
class Decision:
    """What to do with one observation.

    ``entity_id`` is empty when a person must be created. ``outcome`` is ``matched``,
    ``created``, ``review`` or ``uncorroborated``; ``rule`` names the rule that decided.
    ``review_with`` are the candidates a reviewer should compare it with, and
    ``duplicates`` other candidates the same rule also linked (one person split earlier).
    """

    outcome: str
    rule: str
    entity_id: str = ""
    review_with: tuple[str, ...] = ()
    duplicates: tuple[str, ...] = ()
    reasons: tuple[str, ...] = field(default_factory=tuple)


def _best(found: list[Candidate]) -> tuple[Candidate, tuple[str, ...]]:
    ordered = sorted(found, key=lambda c: (-c.observation_count, c.created_at, c.entity_id))
    return ordered[0], tuple(c.entity_id for c in ordered[1:])


def _agrees(value: str, others: Iterable[str]) -> bool:
    return bool(comparable(value)) and any(
        name_similarity(value, other)[0] >= AFFILIATION_THRESHOLD for other in others
    )


def decide(
    observation: Observation,
    candidates: Iterable[Candidate],
    *,
    excluded_pairs: Iterable[str] = (),
) -> Decision:
    """Rules 4 to 7 of the decision table (rules 1 to 3 are lookups the caller does).

    Before rule 4: a candidate holding the same external id pair the caller sent (a voice
    handle written by a run from before the observation rows) is that person.

    *excluded_pairs*: candidate ids a reviewer already kept distinct from a person this
    asset resolved to the same name; they are never proposed for review again and never
    linked by the same-asset rule.
    """
    pool = [c for c in candidates if c.entity_id]
    excluded = set(excluded_pairs)

    same_id = [c for c in pool if observation.external_ids & c.external_ids]
    if same_id:
        best, others = _best(same_id)
        return Decision("matched", "external_id", best.entity_id, duplicates=others)

    shared = [c for c in pool if observation.identity_keys & c.identity_keys]
    if shared:
        best, others = _best(shared)
        return Decision("matched", "web_identity", best.entity_id, duplicates=others)

    if observation.affiliation:
        agreeing = [c for c in pool if _agrees(observation.affiliation, c.affiliations)]
        if agreeing:
            best, others = _best(agreeing)
            return Decision("matched", "affiliation", best.entity_id, duplicates=others)

    same_asset = [
        c for c in pool if observation.asset_id in c.asset_ids and c.entity_id not in excluded
    ]
    if same_asset:
        best, others = _best(same_asset)
        return Decision("matched", "same_asset", best.entity_id, duplicates=others)

    conflicting = tuple(
        c.entity_id
        for c in sorted(pool, key=lambda c: (-c.observation_count, c.created_at, c.entity_id))
        if c.affiliations and observation.affiliation and c.entity_id not in excluded
    )
    if conflicting:
        return Decision("review", "new", review_with=conflicting[:5])
    if not observation.affiliation and not observation.identity_keys:
        return Decision("uncorroborated", "new")
    return Decision("created", "new")
