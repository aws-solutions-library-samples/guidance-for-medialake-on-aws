"""The pairwise keep-distinct rule shared by ``face-suggest`` and ``face-resolve`` (1.2.0).

Person-faces D-4. A human's "keep these distinct" is a statement about TWO people. Up to
``face-suggest`` 1.1.1 and ``face-resolve`` 1.1.0 every entity with any live match
exclusion was suppressed, so anyone a reviewer had once kept apart from anybody could never
be matched again and every run minted a duplicate of them. The rule now: a match of
cluster C to entity E is constrained only when a live exclusion pairs E with an identity
ANOTHER cluster of the same run resolved to (its top, unsuppressed collection match).

Nodes share no source, so this module is copied verbatim into both nodes' ``src/`` with
the same unit cases. Change both or neither.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

#: Most co-resolved ids ``POST /entities/faces/resolve`` accepts.
MAX_CO_RESOLVED = 200


def co_resolved_ids(
    candidates: Iterable[dict[str, Any]],
    cluster_id: str,
    *,
    limit: int | None = MAX_CO_RESOLVED,
) -> list[str]:
    """The entity ids the OTHER clusters of this run resolved to, deduplicated, in order.

    ``candidates`` are candidate records (``{cluster_id, collection_matches: [...]}``, best
    match first). A cluster's resolution is its top match, unless that match is marked
    ``suppressed``. At most *limit* ids are returned: :data:`MAX_CO_RESOLVED` is the
    route's request bound; a local exclusion check passes ``limit=None`` so the 201st
    co-resolved identity is still checked.
    """
    found: list[str] = []
    for row in candidates:
        other = str(row.get("cluster_id") or "")
        if not other or other == cluster_id:
            continue
        matches = row.get("collection_matches") or []
        if not matches or not isinstance(matches[0], dict):
            continue
        top = matches[0]
        if top.get("suppressed"):
            continue
        entity_id = str(top.get("entity_id") or "")
        if entity_id and entity_id not in found:
            found.append(entity_id)
            if limit is not None and len(found) >= limit:
                break
    return found


def exclusion_pairs(items: Iterable[dict[str, Any]]) -> set[frozenset[str]]:
    """The unordered ``{a, b}`` pairs of live match exclusions (route rows, camelCase)."""
    pairs: set[frozenset[str]] = set()
    for item in items:
        a = str(item.get("entityId") or item.get("entity_id") or "")
        b = str(item.get("otherEntityId") or item.get("other_entity_id") or "")
        if a and b and a != b:
            pairs.add(frozenset((a, b)))
    return pairs


def is_constrained(
    entity_id: str, co_resolved: Iterable[str], pairs: set[frozenset[str]]
) -> bool:
    """Whether a live exclusion pairs *entity_id* with one of *co_resolved*."""
    return any(frozenset((entity_id, other)) in pairs for other in co_resolved if other)
