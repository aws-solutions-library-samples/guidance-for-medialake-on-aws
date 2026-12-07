"""The one-off name-variant scan (requirement).

``POST /entities/identity/name-variant-scan`` publishes ``IdentityNameScanRequested``; this
module pages every person of the tenant through the entity search index the worker already
reads, compares the pairs that share a normalized token or a 4-character token prefix
("jensenwan" and "jensen" share ``jens``), and sends every pair scoring at least
``NAME_SIMILARITY_REVIEW_THRESHOLD`` (0.60) to the review queue.

**It never merges.** Only :func:`resolver._send_to_review_queue` is called, whatever the
score: a name-only score is the evidence a reviewer is meant to judge (U9a).

Caps: at most :data:`MAX_BLOCK` persons per block (a larger block is split by a second
4-character prefix of its members' other tokens; a sub-block still above the cap is skipped
and counted) and at most :data:`MAX_PAIRS` compared pairs per scan. ``plan_pairs`` is pure.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

try:
    from . import name_match
except ImportError:  # pragma: no cover - outside the package
    import name_match  # type: ignore[no-redef]

#: Most persons compared within one block.
MAX_BLOCK = 200
#: Most pairs compared in one scan.
MAX_PAIRS = 5000
#: Prefix length a block is keyed on.
PREFIX_LENGTH = 4
#: Persons read per search page.
PAGE_SIZE = 500


@dataclass(frozen=True)
class Person:
    entity_id: str
    names: tuple[str, ...]

    @property
    def token_set(self) -> frozenset[str]:
        found: set[str] = set()
        for name in self.names:
            found.update(name_match.tokens(name))
        return frozenset(found)


@dataclass
class ScanPlan:
    pairs: list[tuple[str, str]] = field(default_factory=list)
    blocks: int = 0
    blocks_split: int = 0
    blocks_skipped: int = 0
    pairs_remaining: int = 0


def _keys(token_set: Iterable[str]) -> set[str]:
    keys: set[str] = set()
    for token in token_set:
        keys.add(f"t:{token}")
        if len(token) >= PREFIX_LENGTH:
            keys.add(f"p:{token[:PREFIX_LENGTH]}")
    return keys


def _generating_tokens(key: str, token_set: Iterable[str]) -> set[str]:
    kind, value = key.split(":", 1)
    if kind == "t":
        return {value}
    return {t for t in token_set if t[:PREFIX_LENGTH] == value}


def plan_pairs(persons: list[Person]) -> ScanPlan:
    """The pairs to compare, deduplicated, in a deterministic order."""
    plan = ScanPlan()
    tokens = {p.entity_id: p.token_set for p in persons}
    blocks: dict[str, list[str]] = {}
    for person in persons:
        for key in _keys(tokens[person.entity_id]):
            blocks.setdefault(key, []).append(person.entity_id)

    candidate_blocks: list[list[str]] = []
    for key in sorted(blocks):
        members = sorted(set(blocks[key]))
        if len(members) < 2:
            continue
        plan.blocks += 1
        if len(members) <= MAX_BLOCK:
            candidate_blocks.append(members)
            continue
        # A very common first name: split by a 4-character prefix of the OTHER tokens.
        plan.blocks_split += 1
        sub: dict[str, list[str]] = {}
        for member in members:
            others = tokens[member] - _generating_tokens(key, tokens[member])
            for other in others:
                sub.setdefault(other[:PREFIX_LENGTH], []).append(member)
        for sub_key in sorted(sub):
            sub_members = sorted(set(sub[sub_key]))
            if len(sub_members) < 2:
                continue
            if len(sub_members) > MAX_BLOCK:
                plan.blocks_skipped += 1
                continue
            candidate_blocks.append(sub_members)

    seen: set[tuple[str, str]] = set()
    for members in candidate_blocks:
        for i, a in enumerate(members):
            for b in members[i + 1 :]:
                pair = (a, b)
                if pair in seen:
                    continue
                seen.add(pair)
                if len(plan.pairs) >= MAX_PAIRS:
                    plan.pairs_remaining += 1
                    continue
                plan.pairs.append(pair)
    return plan


def propose_pairs(
    persons: list[Person],
    *,
    tenant_id: str,
    threshold: float,
    send: Callable[..., Any],
) -> dict[str, int]:
    """Score the planned pairs and send each one at or above *threshold* to review."""
    plan = plan_pairs(persons)
    names = {p.entity_id: list(p.names) for p in persons}
    proposed = 0
    for a, b in plan.pairs:
        similarity = name_match.best_name_similarity(names[a], names[b])
        if similarity < threshold:
            continue
        send(
            candidate_id=a,
            new_entity_id=b,
            score=0.0,
            tenant_id=tenant_id,
            name_similarity=similarity,
            proposed_action="review",
        )
        proposed += 1
    return {
        "persons": len(persons),
        "blocks": plan.blocks,
        "blocks_split": plan.blocks_split,
        "blocks_skipped": plan.blocks_skipped,
        "pairs_compared": len(plan.pairs),
        "pairs_remaining": plan.pairs_remaining,
        "proposed": proposed,
    }


def page_persons(
    search: Callable[[dict[str, Any]], dict[str, Any]], *, tenant_id: str, entity_type_id: str
) -> list[Person]:
    """Every live person of the tenant from the entity search index, all pages.

    Deleted, purging and merged entities are left out: a merged-away loser is not a
    variant of anyone any more.
    """
    persons: list[Person] = []
    cursor: list[Any] | None = None
    while True:
        body: dict[str, Any] = {
            "size": PAGE_SIZE,
            "_source": ["entity_id", "name", "aliases"],
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"tenant_id": tenant_id}},
                        {"term": {"entity_type_id": entity_type_id}},
                    ],
                    "must_not": [
                        {"terms": {"status": ["deleted", "purging", "trashed"]}},
                        {"term": {"lifecycle_state": "merged"}},
                    ],
                }
            },
            "sort": [{"entity_id": {"order": "asc"}}],
            "track_total_hits": False,
        }
        if cursor:
            body["search_after"] = cursor
        hits = (search(body).get("hits") or {}).get("hits") or []
        for hit in hits:
            source = hit.get("_source") or {}
            entity_id = str(source.get("entity_id") or "")
            if not entity_id:
                continue
            names = tuple(str(n) for n in [source.get("name"), *(source.get("aliases") or [])] if n)
            if names:
                persons.append(Person(entity_id=entity_id, names=names))
        if len(hits) < PAGE_SIZE:
            return persons
        cursor = list(hits[-1].get("sort") or [])
        if not cursor:
            return persons
