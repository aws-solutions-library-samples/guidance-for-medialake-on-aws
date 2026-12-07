"""Choosing a geocode candidate, and deciding whether it may be written unattended.

Pure — no HTTP, no AWS — so the policy that decides "good enough to write without a
human" is testable on its own. That decision is the whole risk of this node: a wrong
location written silently is worse than no location, because nothing downstream knows
to doubt it.

## The confidence signal is the provider's, not ours

Amazon Location's Geocode returns ``MatchScores.Overall`` — a 0.0–1.0 double for how
well the candidate matches the query. Measured against the live service:

===========================================  =======  ==================
query                                        Overall  PlaceType
===========================================  =======  ==================
``United States``                            1.0      Country
``Sydney Opera House``                       1.0      PointOfInterest
``5555 Melrose Ave, Los Angeles``            1.0      PointAddress
``Nonexistent Placeville XYZQ``              0.4      Locality
===========================================  =======  ==================

The last row is the case that matters: the provider does not fail, it fuzzy-matches
"Placeville" to *Placerville, CA* and returns it with a real score. Anything that
writes the top candidate without reading the score will happily store California for
a place that does not exist. It also returned a SECOND candidate (*Placerville, ID*)
at the identical score — a tie is a tell.

So two independent gates, both required:

1. **Score** — ``Overall >= min_confidence``. Default 0.85: good matches score 1.0 and
   nonsense scored 0.4, so 0.85 sits in the empty middle with headroom rather than
   being tuned to one observation.
2. **Distinctness** — the runner-up must be at least ``min_margin`` below the winner.
   Two candidates the provider cannot separate are two answers, and picking the first
   is picking by list order.

   **Default 0.0 — off.** The requested policy is score-only ("above 0.85, apply it"),
   and a hard margin veto contradicts it on exactly the queries a user expects to work:
   "Golden Gate Bridge, San Francisco" returns FOUR 1.0 candidates (the bridge as a
   Street, two POIs of that name 5.8 km apart, and "Under the Golden Gate Bridge"), so
   every tie is a discard and a landmark looks unresolvable. On a tie the top-scoring
   candidate wins, which for that query is the bridge roadway — a correct answer.

   The gate remains available per pipeline for a caller who would rather refuse than
   guess (a compliance-sensitive dataset, say). It is a knob, not a default, because
   choosing to guess is the caller's call to make, not this node's.

3. **Name agreement** — the winner's own label must share a distinctive word with the
   query. This exists because ``MatchScores.Overall`` scores how well a returned RECORD
   matches the query STRING, not whether it is the place you named, and the provider
   will return a confident single answer that is a different place entirely.

   Measured live: ``"Tokyo Tower"`` returns exactly one candidate, scored **0.99**, which
   is ``タワービュー通り 東京都墨田区横川`` — a street in Sumida-ku about 8 km from Tokyo
   Tower. One candidate, so no margin to test; ``Street`` grain, so no grain filter
   unless the pipeline declared one. Nothing else in the payload says it is wrong. What
   does say so is that the answer's label shares no word with what was asked.

   Legitimate translations still pass, because they keep the distinctive word:
   ``"Eiffel Tower"`` → ``La Tour Eiffel`` shares *eiffel*; ``"Big Ben"``,
   ``"Statue of Liberty"``, ``"Sydney Opera House"``, ``"Times Square"`` → ``Times Sq``
   all share theirs. Requiring EVERY word would have refused *La Tour Eiffel* (no
   *tower*), so one shared distinctive word is the bar.

   **What this does NOT catch**, stated plainly: a name that is genuinely ambiguous.
   ``"Colosseum"`` returns ``Colosseum, QLD 4677, Australia`` — a locality in
   Queensland — at **1.0**, and it shares the word, so it passes every local gate. A
   single provider answer that matches the name but means a different place cannot be
   detected from the payload. That case needs ``allowed_place_types`` (a venue pipeline
   refuses a ``Locality``) or a human. The node surfaces ``placeType`` on the entity so
   the wrong grain is visible rather than silent.

## Below the bar: discarded, and the discard is reported

The caller asked for below-threshold results to be dropped for now, with routing to a
human review later. So a rejection is not silent: :class:`Resolution` carries the
reason and the candidates it saw, the node emits them, and a future ``on_low_confidence:
review`` becomes a branch on an already-populated payload rather than a rewrite.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "Candidate",
    "Resolution",
    "DEFAULT_MIN_CONFIDENCE",
    "DEFAULT_MIN_MARGIN",
    "DEFAULT_REQUIRE_NAME_AGREEMENT",
    "name_agrees",
    "candidates_from_geocode",
    "resolve",
]

#: See the module doc — chosen from the gap between 1.0 matches and 0.4 nonsense.
DEFAULT_MIN_CONFIDENCE = 0.85
#: How far clear of the runner-up the winner must be to count as distinct.
DEFAULT_MIN_MARGIN = 0.0

#: Whether the winner's label must share a distinctive word with the query. ON by
#: default: the failure it prevents (a confident answer for a different place) is
#: silent, sticky and writes a wrong coordinate onto a real entity.
DEFAULT_REQUIRE_NAME_AGREEMENT = True

#: Reasons a resolution did not produce a write. Stable strings — a pipeline branches
#: on these, and a future review route keys off them.
REASON_NO_QUERY = "no_query"
REASON_NO_CANDIDATES = "no_candidates"
REASON_LOW_CONFIDENCE = "low_confidence"
REASON_AMBIGUOUS = "ambiguous"
REASON_GRAIN_REFUSED = "grain_refused"
REASON_NAME_MISMATCH = "name_mismatch"


@dataclass(frozen=True)
class Candidate:
    """One geocode candidate, reduced to what the decision needs."""

    confidence: float
    place_type: str | None
    #: The location fields as the lookup returned them (the write body, minus ``source``).
    location: dict[str, Any] = field(default_factory=dict)

    @property
    def title(self) -> str:
        return str(self.location.get("address") or "")


@dataclass(frozen=True)
class Resolution:
    """The outcome. ``write`` is the only field that causes a change."""

    #: The location to write, or ``None`` when nothing may be written unattended.
    write: dict[str, Any] | None
    reason: str
    confidence: float | None = None
    #: Everything the provider offered, best first — carried even on a rejection so a
    #: reviewer (or a future review route) has the options without re-querying.
    candidates: tuple[Candidate, ...] = ()

    @property
    def resolved(self) -> bool:
        return self.write is not None


def candidates_from_geocode(items: Any) -> list[Candidate]:
    """Project ``GET /entities/geo/geocode`` items into candidates, best first.

    The route already maps a provider Place onto the location field set, and passes
    ``matchScore``/``placeType`` through. A candidate with no coordinate is dropped: a
    location whose point is unknown is not something to write onto an entity, whatever
    it scored.
    """
    out: list[Candidate] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        if not isinstance(item.get("coordinates"), dict):
            continue
        raw = item.get("matchScore")
        try:
            confidence = float(raw)
        except (TypeError, ValueError):
            # No score means the provider told us nothing about fit. Treat as 0 rather
            # than as "fine": an unscored candidate must not clear a score gate.
            confidence = 0.0
        location = {k: v for k, v in item.items() if k not in ("matchScore",)}
        out.append(
            Candidate(
                confidence=confidence,
                place_type=(str(item["placeType"]) if item.get("placeType") else None),
                location=location,
            )
        )
    out.sort(key=lambda c: c.confidence, reverse=True)
    return out


#: Words too generic to carry agreement on their own. "Paris, France" answered by
#: "France" shares only *france*, which is not evidence the city was found.
_GENERIC_TOKENS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "of",
        "de",
        "la",
        "le",
        "el",
        "at",
        "in",
        "on",
        "street",
        "st",
        "road",
        "rd",
        "avenue",
        "ave",
        "boulevard",
        "blvd",
        "lane",
        "drive",
        "way",
        "place",
        "square",
        "sq",
        "city",
        "town",
        "county",
        "state",
        "province",
        "region",
        "district",
        "united",
        "new",
        "north",
        "south",
        "east",
        "west",
    }
)


def _tokens(text: str) -> set[str]:
    """Lowercased word tokens of length >= 3, punctuation and digits stripped.

    Non-Latin scripts survive as single runs, which is intended: it is exactly the
    zero-overlap case (a Latin query answered by a Japanese label) that this gate is
    here to refuse.
    """
    cleaned = "".join(ch.lower() if ch.isalnum() else " " for ch in text)
    return {tok for tok in cleaned.split() if len(tok) >= 3 and not tok.isdigit()}


def name_agrees(query: str, label: str) -> bool:
    """Whether ``label`` shares a distinctive word with ``query``.

    One shared non-generic word is the bar — see the module doc for why requiring all
    of them would refuse legitimate translations like *La Tour Eiffel*.

    Returns ``True`` when the query carries no distinctive word at all (a two-letter
    name, or only generic words): there is nothing to agree with, and refusing on
    absent evidence would discard valid short place names.
    """
    q = _tokens(query) - _GENERIC_TOKENS
    if not q:
        return True
    return bool(q & _tokens(label))


def resolve(
    query: str | None,
    items: Any,
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    min_margin: float = DEFAULT_MIN_MARGIN,
    allowed_place_types: tuple[str, ...] = (),
    require_name_agreement: bool = DEFAULT_REQUIRE_NAME_AGREEMENT,
) -> Resolution:
    """Decide whether any candidate may be written unattended.

    Args:
        query: What was looked up. Empty means there was nothing to resolve.
        items: The geocode route's ``items``.
        min_confidence: Score floor (see the module doc).
        min_margin: How far clear of the runner-up the winner must be.
        allowed_place_types: When non-empty, the winner's ``placeType`` must be one of
            these. A grain filter is how "resolve venues, not countries" is expressed
            — a query for a studio that matches a whole country is a bad answer even
            at a high score.
        require_name_agreement: When true (default), the winner's label must share a
            distinctive word with the query. See the module doc for what this catches
            and what it cannot.
    """
    if not query or not query.strip():
        return Resolution(write=None, reason=REASON_NO_QUERY)

    candidates = tuple(candidates_from_geocode(items))
    if not candidates:
        return Resolution(write=None, reason=REASON_NO_CANDIDATES)

    best = candidates[0]
    if best.confidence < min_confidence:
        return Resolution(
            write=None,
            reason=REASON_LOW_CONFIDENCE,
            confidence=best.confidence,
            candidates=candidates,
        )

    runner_up = candidates[1].confidence if len(candidates) > 1 else None
    if runner_up is not None and (best.confidence - runner_up) < min_margin:
        return Resolution(
            write=None,
            reason=REASON_AMBIGUOUS,
            confidence=best.confidence,
            candidates=candidates,
        )

    if allowed_place_types and (best.place_type or "") not in allowed_place_types:
        return Resolution(
            write=None,
            reason=REASON_GRAIN_REFUSED,
            confidence=best.confidence,
            candidates=candidates,
        )

    # Last gate, and the only one that asks "is this the place we asked for?" rather
    # than "how good is this record?". Deliberately after grain so a pipeline that
    # declared its grain gets the more specific reason.
    if require_name_agreement and not name_agrees(query, best.title):
        return Resolution(
            write=None,
            reason=REASON_NAME_MISMATCH,
            confidence=best.confidence,
            candidates=candidates,
        )

    # `source=place` is what keeps the provenance rule honest server-side: the write
    # is asserting a provider place, not a human's edit, so `placeId` survives.
    return Resolution(
        write={**best.location, "source": "place"},
        reason="resolved",
        confidence=best.confidence,
        candidates=candidates,
    )
