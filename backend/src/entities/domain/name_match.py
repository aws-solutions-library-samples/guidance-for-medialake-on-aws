"""Name similarity for identity resolution — pure Python, no AWS imports.

**Why this exists.** The structural match (Pass 2) scores identity from graph
shape alone: shared external ids, shared edges, graph proximity. That is the
right signal *within* one asset, where the same person is reached through the
same interview and topic vertices. It is useless *across* assets: the same
journalist recorded in two separate videos produces two disjoint subgraphs, so
the two vertices share no external id (the voice handle is asset-scoped by
construction — ``{assetId}:{speaker_id}``), no edge, and sit at infinite
distance. Every structural term is zero and the duplicate is invisible.

Name is the only signal that crosses that gap, and it is exactly the signal the
structural score throws away. This module supplies it — and *only* to route a
doubtful pair to **human review**, never to auto-merge. That distinction is what
makes a deliberately fuzzy measure safe here: a wrong merge attributes one
person's words to another and is expensive, but a wrong *review suggestion*
costs a reviewer one glance. So this is intentionally fuzzier than
``collect-entities`` ``_same_person`` (which is token-subset only, tuned for the
auto-accept path): it must also surface spelling variants like
"Anne-Katrine Pedersen" vs "Katrin Pedersen" that token containment misses.

The measure is stdlib-only (``difflib``) so it is deterministic and carries no
dependency into the worker's layer.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from shared_utilities.name_normalization import normalize_initials

#: Split on anything but letters, digits and apostrophes, so a transcription's
#: stray spacing ("Anne -Katrine") tokenises the same as the tidy form. Mirrors
#: ``collect-entities`` ``_name_tokens`` on purpose — the two should agree on
#: what a "token" is even though they weigh them differently.
_TOKEN_SPLIT = re.compile(r"[^\w']+")


def _tokens(name: str) -> list[str]:
    """Case-folded alphanumeric tokens of a name, order preserved.

    Initials are normalized first (``J.D.`` → ``JD``, the rule search uses too), so
    "R.T. Kessler" and "RT Kessler" tokenise identically instead of as ``r t kessler`` vs
    ``rt kessler``.
    """
    return [t for t in _TOKEN_SPLIT.split(normalize_initials(name or "").casefold()) if t]


def tokens(name: str) -> list[str]:
    """Public:func:`_tokens` (person-faces): the name-variant scan blocks on these."""
    return _tokens(name)


def name_similarity(a: str, b: str) -> float:
    """Similarity of two names in ``[0.0, 1.0]``.

    Tokens of the shorter name are matched **one-to-one** to distinct tokens of
    the longer name — strongest pairs first — and the matched ratios are then
    averaged over the shorter name's length. The one-to-one rule is what stops a
    single shared common token from carrying the whole score: "Mario Rossi" vs
    "Mario Bianchi" pairs "mario"↔"mario" (perfect) and is then forced to pair
    "rossi"↔"bianchi" (poor), landing just below the review bar — so two
    different people who merely share a first name are not flagged. A shared
    surname plus a near-spelled first name ("Katrin Pedersen" vs
    "Anne-Katrine Pedersen") still clears it comfortably.

    A one-token name that is a subset of a longer one ("Calloway" vs "Edmund Calloway")
    scores 1.0: that is a genuine doubt worth a reviewer's glance, not a silent
    accept — the caller only ever turns this into a review suggestion.
    """
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0

    small, large = (ta, tb) if len(ta) <= len(tb) else (tb, ta)

    # Greedy maximum matching: consider all token pairs by descending ratio and
    # commit the strongest that leaves both endpoints unused. For the handful of
    # tokens a personal name carries this is both cheap and order-independent.
    pairs = sorted(
        (
            (SequenceMatcher(None, small_token, large_token).ratio(), i, j)
            for i, small_token in enumerate(small)
            for j, large_token in enumerate(large)
        ),
        key=lambda p: p[0],
        reverse=True,
    )
    used_small: set[int] = set()
    used_large: set[int] = set()
    total = 0.0
    for ratio, i, j in pairs:
        if i in used_small or j in used_large:
            continue
        used_small.add(i)
        used_large.add(j)
        total += ratio
    return total / len(small)


def best_name_similarity(ours: list[str], theirs: list[str]) -> float:
    """Best :func:`name_similarity` across two sets of surface forms.

    Each side carries its display name plus any aliases; a second asset may hold
    the tidy spelling as its name and the transcription's rendering as an alias,
    so comparing only name-to-name would miss a pair that agrees on an alias.
    Taking the maximum over all pairs mirrors the exact-match symmetry
    ``collect-entities`` already applies, one rung fuzzier.
    """
    best = 0.0
    for our in ours:
        if not our:
            continue
        for their in theirs:
            if not their:
                continue
            score = name_similarity(our, their)
            if score > best:
                best = score
    return best
