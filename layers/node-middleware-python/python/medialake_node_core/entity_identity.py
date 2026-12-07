"""Entity identity for pipeline nodes: one normalisation, one identity key, one fuzzy score..

Every node that turns a mention into an entity (``dedupe-items``, ``create-entity``,
``find-match-entity``, ``resolve-entities``) uses this module, so two nodes can never
build a different key or score for the same mention.

**Identity keys.** The Entity Service derives an entity's id from ``mintKey``, and a
second create with the same key converges on the first entity (including across
parallel ``map-items`` iterations and retries). :func:`identity_key` builds that key:

* ``identity:v1:{type}:ext:{key}:{value}`` from an external id;
* ``identity:v1:{type}:name:{name}`` for a ``resolve`` type with no external id;
* ``identity:v1:{type}:name+{field}:{name}|{value}`` for a ``corroborate`` type, from
  the name AND a corroborating field (for example an affiliation);
* ``None`` for a ``create`` type, and for a ``corroborate`` mention with no external id
  and no corroborating value. Those are created unkeyed, so two same-name people are
  never merged on the name alone.

**Fuzzy score.** :func:`score_candidate` is deterministic and explainable: the best of
token Jaccard and character similarity over the normalised name and aliases, a
person-name rule for initials ("J. Powers" vs "Jerold Powers"), and a cap below the
link threshold for a ``corroborate`` type unless a corroborating field or an external id
agrees. Name evidence alone can reach review for a person, never an automatic link.

Pure: no I/O, standard library only (the layer is also copied into container nodes,
which get none of its dependencies).
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

__all__ = [
    "DEFAULT_CORROBORATE_TYPES",
    "DEFAULT_LINK_THRESHOLD",
    "DEFAULT_REVIEW_THRESHOLD",
    "KEY_VERSION",
    "MAX_KEY_LENGTH",
    "OUTCOMES",
    "POLICIES",
    "Decision",
    "IdentityChoice",
    "MatchScore",
    "choose_identity",
    "comparable",
    "decide",
    "default_policy",
    "identity_key",
    "is_resolved",
    "name_similarity",
    "normalise_name",
    "score_candidate",
]

#: Bumped only when :func:`normalise_name` changes, so old and new keys never collide.
KEY_VERSION = "v1"

#: ``CreateEntityRequest.mint_key`` is at most 512 characters.
MAX_KEY_LENGTH = 512

#: Approved starting values; nodes expose both as parameters.
DEFAULT_LINK_THRESHOLD = 0.92
DEFAULT_REVIEW_THRESHOLD = 0.75

#: ``resolve``: match, else create keyed. ``corroborate``: match or key only with a
#: corroborating signal. ``create``: never match, create unkeyed.
POLICIES = ("resolve", "corroborate", "create")

#: Types that default to ``corroborate``: two people can share a name.
DEFAULT_CORROBORATE_TYPES = frozenset({"person", "people", "human", "human_person"})

#: Resolution outcomes written on every resolved mention.
OUTCOMES = (
    "matched_exact",
    "matched_fuzzy",
    "created",
    "converged",
    "merged_redirect",
    "review",
    "uncorroborated",
    "skipped",
)
_RESOLVED_OUTCOMES = frozenset({"matched_exact", "matched_fuzzy", "converged", "merged_redirect"})

_TITLES = frozenset(
    """
    mr mrs ms miss mx dr prof professor sir dame lord lady rev reverend fr father
    sen senator rep representative congressman congresswoman gov governor mayor
    president vice pres pm minister secretary chancellor judge justice gen general
    col colonel capt captain lt sgt adm admiral hon honourable honorable
    """.split()
)
_LEGAL_SUFFIXES = frozenset(
    """
    inc incorporated ltd limited llc llp plc corp corporation co company gmbh ag sa
    nv bv spa srl oy ab as pty pte kk
    """.split()
)
_SPACE = re.compile(r"\s+")
_EDGE_PUNCT = re.compile(r"^[\W_]+|[\W_]+$")
_TOKEN = re.compile(r"[^\W_]+")
# Characters with a meaning inside a key are percent-encoded in each component.
_KEY_RESERVED = re.compile(r"[%:|]")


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


def default_policy(entity_type_id: str) -> str:
    """``corroborate`` for person types, ``resolve`` for everything else."""
    return (
        "corroborate" if str(entity_type_id).casefold() in DEFAULT_CORROBORATE_TYPES else "resolve"
    )


def _component(value: str) -> str:
    return _KEY_RESERVED.sub(lambda m: f"%{ord(m.group()):02X}", value)


def _bounded(key: str) -> str:
    """Keep a key within :data:`MAX_KEY_LENGTH`; an over-long tail becomes its sha256."""
    if len(key) <= MAX_KEY_LENGTH:
        return key
    head = key[:200]
    digest = hashlib.sha256(key.encode()).hexdigest()
    return f"{head}#sha256:{digest}"


def identity_key(
    entity_type_id: str,
    *,
    external_id: tuple[str, str] | None = None,
    name: str | None = None,
    corroboration: tuple[str, str] | None = None,
) -> str:
    """Build one identity key. Exactly one of the three shapes must be given:
    ``external_id``; ``name``; or ``name`` with ``corroboration``.

    Raises ValueError on a missing type, an empty part, or an ambiguous call.
    """
    type_part = _component(normalise_name(entity_type_id))
    if not type_part:
        raise ValueError("identity_key needs an entity type")
    prefix = f"identity:{KEY_VERSION}:{type_part}"
    if external_id is not None:
        if name is not None or corroboration is not None:
            raise ValueError("identity_key: external_id excludes name and corroboration")
        key, value = (str(external_id[0]).strip(), str(external_id[1]).strip())
        if not key or not value:
            raise ValueError("identity_key: external id key and value must be non-empty")
        return _bounded(f"{prefix}:ext:{_component(key)}:{_component(value)}")
    normalised = normalise_name(name)
    if not normalised:
        raise ValueError("identity_key: name is empty after normalisation")
    if corroboration is None:
        return _bounded(f"{prefix}:name:{_component(normalised)}")
    field_name = str(corroboration[0]).strip()
    field_value = normalise_name(corroboration[1])
    if not field_name or not field_value:
        raise ValueError("identity_key: corroborating field and value must be non-empty")
    return _bounded(
        f"{prefix}:name+{_component(field_name)}:{_component(normalised)}|{_component(field_value)}"
    )


@dataclass(frozen=True)
class IdentityChoice:
    """Which key a mention is created under, and why.

    ``key`` is ``None`` when the mention must be created unkeyed. ``uncorroborated``
    marks a ``corroborate`` mention that had no signal to key on.
    """

    key: str | None
    basis: str  # "external_id" | "name" | "name+<field>" | "unkeyed"
    uncorroborated: bool = False


def choose_identity(
    entity_type_id: str,
    name: str | None,
    *,
    policy: str | None = None,
    external_ids: Mapping[str, Any] | None = None,
    external_id_key: str | None = None,
    corroborate_with: Iterable[str] = (),
    fields: Mapping[str, Any] | None = None,
    scope: tuple[str, Any] | None = None,
) -> IdentityChoice:
    """Pick the identity key for one mention under its type's *policy*.

    An external id always wins (``external_id_key`` names which one when there are
    several; otherwise the first in sorted order). For ``corroborate`` the first field
    in *corroborate_with* with a value in *fields* is the corroborating value.

    *scope* (``(field, value)``, for example ``("asset", asset_id)``) keys a
    ``corroborate`` mention that has no corroborating value to the context it came from.
    The same name in the same context is the same evidence, so a re-run converges on one
    entity; the same name in another context still gets its own. The choice stays
    ``uncorroborated``: it was never matched to anyone outside that context.
    """
    policy = policy or default_policy(entity_type_id)
    if policy not in POLICIES:
        raise ValueError(f"unknown resolution policy {policy!r}; expected one of {POLICIES}")
    if policy == "create":
        return IdentityChoice(None, "unkeyed")

    ext = {str(k): str(v) for k, v in (external_ids or {}).items() if str(v or "").strip()}
    if ext:
        chosen = external_id_key if external_id_key in ext else sorted(ext)[0]
        return IdentityChoice(
            identity_key(entity_type_id, external_id=(chosen, ext[chosen])), "external_id"
        )

    if not normalise_name(name):
        return IdentityChoice(None, "unkeyed")
    if policy == "resolve":
        return IdentityChoice(identity_key(entity_type_id, name=name), "name")

    for field_name in corroborate_with:
        value = (fields or {}).get(field_name)
        if normalise_name(value):
            return IdentityChoice(
                identity_key(entity_type_id, name=name, corroboration=(field_name, value)),
                f"name+{field_name}",
            )
    if scope is not None and normalise_name(str(scope[0] or "")) and normalise_name(scope[1]):
        return IdentityChoice(
            identity_key(entity_type_id, name=name, corroboration=(str(scope[0]), scope[1])),
            f"name+{scope[0]}",
            uncorroborated=True,
        )
    return IdentityChoice(None, "unkeyed", uncorroborated=True)


# ---------------------------------------------------------------------------
# Fuzzy scoring
# ---------------------------------------------------------------------------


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


@dataclass(frozen=True)
class MatchScore:
    """One candidate's score and the evidence behind it."""

    entity_id: str
    score: float
    method: str
    reasons: tuple[str, ...] = ()
    corroborated: bool = False
    capped: bool = False


def _names(entity: Mapping[str, Any]) -> list[str]:
    names = [entity.get("name") or ""]
    names.extend(entity.get("aliases") or [])
    return [str(n) for n in names if str(n or "").strip()]


def _field(entity: Mapping[str, Any], name: str) -> Any:
    """A field from the top level, then ``metadata`` (one level of namespaces)."""
    if name in entity:
        return entity[name]
    metadata = entity.get("metadata") or {}
    if name in metadata:
        return metadata[name]
    for value in metadata.values():
        if isinstance(value, Mapping) and name in value:
            return value[name]
    return None


def score_candidate(
    mention: Mapping[str, Any],
    candidate: Mapping[str, Any],
    *,
    entity_type_id: str,
    policy: str | None = None,
    corroborate_with: Iterable[str] = (),
    link_threshold: float = DEFAULT_LINK_THRESHOLD,
) -> MatchScore:
    """Score how likely *candidate* (an Entity Service entity) is *mention*.

    *mention* has ``name``, optional ``aliases``, ``externalIds`` and any
    corroborating fields. A candidate of another type scores 0. A shared external id
    scores 1.0. Otherwise the best name/alias pair scores, and for a ``corroborate``
    policy the score is capped just below *link_threshold* unless a corroborating
    field agrees.
    """
    policy = policy or default_policy(entity_type_id)
    entity_id = str(candidate.get("entityId") or candidate.get("entity_id") or "")
    candidate_type = str(candidate.get("entityTypeId") or candidate.get("entity_type_id") or "")
    if candidate_type and candidate_type != entity_type_id:
        return MatchScore(entity_id, 0.0, "type_differs", ("type_differs",))

    mine = {str(k): str(v) for k, v in (mention.get("externalIds") or {}).items() if v}
    theirs = candidate.get("externalIds") or candidate.get("external_ids") or {}
    for key, value in mine.items():
        if str(theirs.get(key, "")) == value:
            return MatchScore(entity_id, 1.0, "external_id", (f"external_id:{key}",), True)

    # The initial/surname rule is about how person names are written, so it follows the
    # type as well as the policy: a person resolved under "resolve" still has initials.
    person = policy == "corroborate" or entity_type_id.casefold() in DEFAULT_CORROBORATE_TYPES
    best, method, pair = 0.0, "none", ("", "")
    for a in _names(mention):
        for b in _names(candidate):
            score, how = name_similarity(a, b, person=person)
            if score > best:
                best, method, pair = score, how, (a, b)
    if best == 1.0 and pair[1] != (candidate.get("name") or ""):
        method = "alias_exact"
    reasons = [method] if method != "none" else []

    corroborated = False
    for field_name in corroborate_with:
        ours, other = mention.get(field_name), _field(candidate, field_name)
        if not normalise_name(ours) or not normalise_name(other):
            continue
        agreement, _ = name_similarity(ours, other)
        if agreement >= DEFAULT_LINK_THRESHOLD:
            corroborated = True
            reasons.append(f"corroborated:{field_name}")
        else:
            reasons.append(f"conflicts:{field_name}")

    capped = False
    if policy == "corroborate" and not corroborated and best >= link_threshold:
        best, capped = round(link_threshold - 0.01, 4), True
        reasons.append("capped:uncorroborated")
    return MatchScore(entity_id, best, method, tuple(reasons), corroborated, capped)


@dataclass(frozen=True)
class Decision:
    """What to do with a mention given its best candidate."""

    action: str  # "link" | "review" | "create"
    best: MatchScore | None = None
    candidates: tuple[MatchScore, ...] = field(default_factory=tuple)


def decide(
    scores: Iterable[MatchScore],
    *,
    link_threshold: float = DEFAULT_LINK_THRESHOLD,
    review_threshold: float = DEFAULT_REVIEW_THRESHOLD,
) -> Decision:
    """``link`` at or above *link_threshold*, ``review`` at or above
    *review_threshold*, else ``create``. Ties keep the first candidate given."""
    if not 0.0 <= review_threshold <= link_threshold <= 1.0:
        raise ValueError("thresholds must satisfy 0 <= review <= link <= 1")
    ranked = tuple(sorted(scores, key=lambda s: -s.score))
    best = ranked[0] if ranked else None
    if best is None or best.score < review_threshold:
        return Decision("create", best, ranked)
    if best.score >= link_threshold:
        return Decision("link", best, ranked)
    return Decision("review", best, ranked)


def is_resolved(outcome: str) -> bool:
    """Whether an outcome means the mention resolved to an entity that already existed."""
    if outcome not in OUTCOMES:
        raise ValueError(f"unknown resolution outcome {outcome!r}")
    return outcome in _RESOLVED_OUTCOMES
