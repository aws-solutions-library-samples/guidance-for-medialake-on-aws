"""The one rule for following an entity's ``merged_into`` redirect chain.

A merged entity points at its survivor, and a survivor can itself be merged later, so the
redirect is a chain. Every reader that resolves an id to its survivor (asset links, the
entity repository, identification, face minting) uses :func:`follow_redirects`, so they
cannot disagree on the depth cap or on how a cycle ends.

Pure: no I/O. The caller supplies the lookup.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

#: Most redirect hops followed from one entity.
MAX_REDIRECT_DEPTH: Final[int] = 8


def follow_redirects(
    entity_id: str,
    merged_into: Callable[[str], str],
    *,
    cache: dict[str, str] | None = None,
    max_depth: int = MAX_REDIRECT_DEPTH,
) -> str:
    """Follow ``merged_into`` from *entity_id* to its survivor.

    *merged_into* returns the target an entity was merged into, or ``""`` when it is not
    merged (or unreadable). *cache* is per request and maps an id to its resolved survivor;
    every entity on a completed chain is cached, so a hub survivor is resolved once.

    Stops, without raising, at the last entity reached when the chain ends, when it would
    revisit an entity (a cycle), or after *max_depth* hops. Only a chain that ended
    naturally or by cycle is cached beyond its start: one cut short by the cap may continue
    further from a different entry point, so caching its middle would pin a wrong answer.
    """
    cache = cache if cache is not None else {}
    if entity_id in cache:
        return cache[entity_id]
    path = [entity_id]
    seen = {entity_id}
    current = entity_id
    truncated = False
    for hop in range(max_depth + 1):
        if current in cache:
            current = cache[current]
            break
        target = merged_into(current)
        if not target or target in seen:
            break
        if hop == max_depth:
            truncated = True
            break
        path.append(target)
        seen.add(target)
        current = target
    for visited in path[:1] if truncated else path:
        cache[visited] = current
    return current


__all__ = ["MAX_REDIRECT_DEPTH", "follow_redirects"]
