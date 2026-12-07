"""Pure resolver ranking: declared preference order, then constraints, then version.

The caller supplies an **ordered acceptance list** (``accepts``) rather than a single
purpose. The list is walked in order and the FIRST purpose with an eligible
representation wins; version only breaks ties *within* one purpose. So a
``proxy/viewing`` match beats a ``source/original`` match even when the source
representation is newer — preference dominates recency, because the caller said which
it prefers and recency was never the question.

The response reports which entry matched (:attr:`Match.purpose`), so a caller can
tell that it got its second choice. That is the difference between a declared
preference order and a fallback: a fallback is a silent recovery after a failure,
this is a stated order with the outcome named.

The ``source``-is-not-delivery invariant needs no code here. A request for
``proxy/viewing`` cannot match a ``source/*`` purpose because the types differ, so the
special-case guard the flat vocabulary required is deleted rather than reimplemented
(see :mod:`domain.purposes`).

Stored purposes are compared as canonical strings rather than parsed. The registry is
enforced where purposes are *written* (register / reclassify) and where ``accepts`` is
read; a stored value outside the registry simply matches nothing, which is the correct
answer and costs neither a crash nor a silent skip.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from domain.purposes import Purpose, expand_accepts
from domain.source_renditions import is_rendition


@dataclass(frozen=True, slots=True)
class Match:
    """The winning representation and the ``accepts`` entry that selected it."""

    representation: dict
    purpose: Purpose


def _satisfies_constraints(rep: dict, constraints: dict) -> bool:
    """Open-world constraint check: unknown metadata is compatible, not excluded.

    A representation registered before its technical block was populated is still
    resolvable — excluding it would make a missing field indistinguishable from a
    failed constraint, and the missing field is far more common.
    """
    technical = rep.get("technical") or {}

    max_height = constraints.get("maxHeight")
    height = _height(technical)
    if max_height is not None and height is not None and height > int(max_height):
        return False

    container = constraints.get("container")
    if container is not None:
        # Either spelling names it: the container (``video/mp2t``) or the format
        # (``mpegts``); a representation that states neither is compatible.
        named = {v for v in (technical.get("container"), technical.get("format")) if v}
        if named and container not in named:
            return False

    return True


def _height(technical: dict) -> int | None:
    """The picture height: ``technical.video.height`` (the shared shape's one video
    object), else a flat ``technical.height`` written before it."""
    video = technical.get("video")
    value = video.get("height") if isinstance(video, dict) else None
    if value is None:
        value = technical.get("height")
    try:
        return None if value is None else int(value)
    except (TypeError, ValueError):
        return None


def _rendition_rank(rep: dict) -> tuple:
    """Renditions among themselves: the playing one, then growing, then the highest
    bit rate, then the external id."""
    block = rep.get("source_rendition") or {}
    general = (rep.get("technical") or {}).get("general") or {}
    try:
        bit_rate = int(general.get("avg_bit_rate") or 0)
    except (TypeError, ValueError):
        bit_rate = 0
    return (
        not block.get("playing"),
        block.get("state") != "growing",
        -bit_rate,
        str(block.get("external_id") or ""),
    )


def rank_representations(
    candidates: list[dict],
    *,
    accepts: Sequence[str],
    constraints: dict | None = None,
    prefer_renditions: bool = False,
) -> Match | None:
    """Return the best representation for an ordered acceptance list, or ``None``.

    Args:
        candidates: Representation records for one asset.
        accepts: Ordered purposes, each an exact ``type/subtype`` or a bare ``type``
            standing for every subtype of that type. Earlier entries are preferred.
        constraints: Optional ``maxHeight`` / ``container`` filter.
        prefer_renditions: Within one purpose, a source rendition beats a managed
            representation (the store's growing media while the source is live);
            otherwise the managed file wins (once the source is complete). Between
            renditions: playing, growing, highest bit rate, external id.

    Raises:
        UnknownPurposeError: ``accepts`` is empty or names something unregistered.
            A typo is refused at the boundary rather than resolving to nothing,
            because "no representation matched" and "you asked for a purpose that
            does not exist" need different fixes.
    """
    constraints = constraints or {}
    wanted = expand_accepts(accepts)

    eligible = [
        rep
        for rep in candidates
        if rep.get("status", "active") == "active" and _satisfies_constraints(rep, constraints)
    ]
    if not eligible:
        return None

    for purpose in wanted:
        spelled = str(purpose)
        matches = [rep for rep in eligible if spelled in set(rep.get("purposes", []))]
        if not matches:
            continue
        matches.sort(
            key=lambda rep: (
                (not is_rendition(rep)) if prefer_renditions else is_rendition(rep),
                -int(rep.get("version", 1)),
                _rendition_rank(rep) if is_rendition(rep) else (),
            )
        )
        return Match(representation=matches[0], purpose=purpose)

    return None
